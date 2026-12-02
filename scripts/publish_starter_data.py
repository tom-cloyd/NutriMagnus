#!/usr/bin/env python3
"""
publish_starter_data.py — publish the current starter foods and recipes on
their own, without a program release: checks numa_app/services/starter_data.json,
writes a signed manifest, and uploads both to the rolling "starter-latest"
GitHub release, which running copies of NuMa check separately from program
updates (see numa_app/services/starter_update.py).

Usage (repo root):
    python scripts/publish_starter_data.py --dry-run   # check + sign into a temp dir, upload nothing
    python scripts/publish_starter_data.py             # check + sign + upload

It publishes the committed starter_data.json as it is; it doesn't export. Run
`make starter-data` (scripts/export_starter_data.py) and commit the result
first. Refuses to publish when:
  - starter_data.json has uncommitted changes (what's published must be in git);
  - the file fails demo_data.validate_starter_set() (format, structure, an
    empty pantry, only GI values NuMa may share);
  - the shipped-starter-data tests fail (tests/test_demo_data.py, which also
    load the set and run the data checks on it).

Requires: `cryptography`; and for a real upload, GITHUB_TOKEN with repo write
scope. Signs with the manual's Ed25519 key ($NUMA_MANUAL_SIGNING_KEY or
~/.config/numa-signing/manual_signing_key.pem, see scripts/publish_manual.py):
one key, one public key in the program.

The rolling release is a PRERELEASE on purpose: GitHub's "releases/latest"
(which the program-update check and install-linux.sh use) skips prereleases,
so this never displaces the real latest program release.

Docs: README-numa-documentation.md (Maintenance — Publishing the starter set on its own).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import urllib.error

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from numa_app.services import demo_data as _demo  # noqa: E402
from numa_app.services import starter_update as su  # noqa: E402

_publish_manual_spec = None


def _publish_manual():
    """scripts/publish_manual.py, for its signing-key path and GitHub API helper."""
    global _publish_manual_spec
    if _publish_manual_spec is None:
        import importlib.util
        spec = importlib.util.spec_from_file_location("publish_manual", REPO_ROOT / "scripts" / "publish_manual.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _publish_manual_spec = mod
    return _publish_manual_spec


DATA_FILE = REPO_ROOT / "numa_app" / "services" / "starter_data.json"
SHIPPED_TESTS = ["tests/test_demo_data.py"]


def _uncommitted() -> bool:
    out = subprocess.run(["git", "status", "--porcelain", "--", str(DATA_FILE)],
                         cwd=REPO_ROOT, capture_output=True, text=True, check=True).stdout
    return bool(out.strip())


def _run_shipped_tests() -> bool:
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *SHIPPED_TESTS],
                          cwd=REPO_ROOT).returncode == 0


def build_bundle(out_dir: pathlib.Path, data_bytes: bytes, key_path: pathlib.Path) -> dict:
    """Check the set, then write it and its signed manifest into out_dir.
    Returns the manifest. Exits with a message on any problem."""
    from cryptography.hazmat.primitives import serialization

    data = json.loads(data_bytes.decode("utf-8"))
    problem = _demo.validate_starter_set(data)
    if problem:
        sys.exit(f"ERROR: starter_data.json can't be published: {problem[1]}.")
    manifest = {
        "format": 1,
        "stamp": data["stamp"],
        "starter_format": data["format"],
        "sha256": hashlib.sha256(data_bytes).hexdigest(),
        "size": len(data_bytes),
        "items": _demo.starter_manifest(data["foods"], data["recipes"]),
    }
    manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    if not key_path.exists():
        sys.exit(f"ERROR: signing key not found at {key_path}")
    key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
    sig = base64.b64encode(key.sign(manifest_bytes))

    (out_dir / su.DATA_ASSET).write_bytes(data_bytes)
    (out_dir / su.MANIFEST_ASSET).write_bytes(manifest_bytes)
    (out_dir / su.SIGNATURE_ASSET).write_bytes(sig)
    if not su.verify_bundle(manifest_bytes, sig, data_bytes):
        sys.exit("ERROR: freshly signed bundle does not verify against the public key in "
                 "manual_update.py — the signing key and _PUBLIC_KEY_B64 don't match.")
    return manifest


def upload(out_dir: pathlib.Path, manifest: dict, token: str) -> None:
    pm = _publish_manual()
    api, uploads = pm.API_BASE, pm.UPLOADS_BASE
    try:
        release = pm._api(f"{api}/releases/tags/{su.TAG}", token)
    except urllib.error.HTTPError as e:
        if e.code != 404:
            raise
        target = os.environ.get("NUMA_MANUAL_TARGET_BRANCH", "main")
        release = pm._api(f"{api}/releases", token, method="POST", body=json.dumps({
            "tag_name": su.TAG, "target_commitish": target, "name": "Starter foods and recipes (rolling)",
            "body": "Rolling release holding the newest published starter foods and recipes. Checked by "
                    "NutriMagnus separately from program releases; not a program release.",
            "prerelease": True,
        }).encode())
    existing = {a["name"]: a["id"] for a in release.get("assets", [])}
    for name in (su.DATA_ASSET, su.MANIFEST_ASSET, su.SIGNATURE_ASSET):
        if name in existing:
            pm._api(f"{api}/releases/assets/{existing[name]}", token, method="DELETE")
        ctype = "text/plain" if name == su.SIGNATURE_ASSET else "application/json"
        pm._api(f"{uploads}/releases/{release['id']}/assets?name={name}", token, method="POST",
                body=(out_dir / name).read_bytes(), content_type=ctype)
        print(f"  uploaded {name}")
    pm._api(f"{api}/releases/{release['id']}", token, method="PATCH", body=json.dumps({
        "prerelease": True, "name": f"Starter foods and recipes (rolling) — {manifest['stamp']}"}).encode())


def main() -> int:
    dry = "--dry-run" in sys.argv
    token = None
    if not dry:
        token = os.environ.get("GITHUB_TOKEN")
        if not token:
            sys.exit("ERROR: GITHUB_TOKEN not set.")
    if _uncommitted():
        msg = ("starter_data.json has uncommitted changes. Review and commit it first "
               "(git diff numa_app/services/starter_data.json), so what's published is in git.")
        if not dry:
            sys.exit("ERROR: " + msg)
        print("NOTE (dry run): " + msg)
    print("Running the shipped-starter-data tests...")
    if not _run_shipped_tests():
        sys.exit("ERROR: the starter-data tests failed; nothing was published.")
    out = pathlib.Path(tempfile.mkdtemp(prefix="numa-starter-publish-"))
    manifest = build_bundle(out, DATA_FILE.read_bytes(), _publish_manual().KEY_PATH)
    print(f"Starter set {manifest['stamp']} ({len(manifest['items']['foods'])} foods, "
          f"{len(manifest['items']['recipes'])} recipes, file format {manifest['starter_format']}) "
          f"checked and signed in {out}")
    if dry:
        print("Dry run: nothing uploaded.")
        return 0
    upload(out, manifest, token)
    print(f"Published to {su.RELEASE_PAGE_URL}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
