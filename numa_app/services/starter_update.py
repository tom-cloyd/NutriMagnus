"""
starter_update.py — check for, download, and keep a newer set of starter
foods and recipes than the one built into the running program, independent of
program updates. The same pattern as manual_update.py, and the same key.

The starter set is published as a rolling GitHub release (tag
"starter-latest", marked prerelease so it never becomes the program's
"latest" release) holding three assets: starter_data.json,
starter-manifest.json and starter-manifest.sig. The manifest carries the
set's stamp, the data file's SHA-256 and size, the starter_data.json layout
it uses (starter_format), and a per-item summary (demo_data.starter_manifest())
so the home page can say what the set would add before anything is
downloaded. The .sig is a base64 Ed25519 signature over the manifest's exact
bytes, made by scripts/publish_starter_data.py with the manual's signing key;
only the public key is in the program (manual_update._PUBLIC_KEY_B64).

Anything that fails verification is refused, never used. A downloaded set is
re-verified every time it is read. Which set is active (built-in or
downloaded) is demo_data's decision (demo_data.activate_best_set()): a
downloaded set wins only while it verifies, passes
demo_data.validate_starter_set(), and is newer than the built-in one, so a
program update that brings a newer set takes over from an older download.

This module never imports demo_data (demo_data imports it while loading);
install_update() takes the content check as an argument instead.

Like update_check.py, nothing here raises or blocks on a bad network.

Docs: README-numa-documentation.md (Maintenance — Publishing the starter set on its own).
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable

import platform_utils as _platform_utils
from numa_app.services import manual_update as _manual_update

TAG = "starter-latest"
_ASSET_BASE = (f"https://github.com/{_manual_update._GITHUB_OWNER}/{_manual_update._GITHUB_REPO}"
               f"/releases/download/{TAG}")
RELEASE_PAGE_URL = (f"https://github.com/{_manual_update._GITHUB_OWNER}/{_manual_update._GITHUB_REPO}"
                    f"/releases/tag/{TAG}")
DATA_ASSET = "starter_data.json"
MANIFEST_ASSET = "starter-manifest.json"
SIGNATURE_ASSET = "starter-manifest.sig"

_TIMEOUT_SECONDS = 3.0
_DOWNLOAD_TIMEOUT_SECONDS = 30.0
_CACHE_TTL_SECONDS = 6 * 60 * 60
_MAX_DATA_BYTES = 10 * 1024 * 1024
_MAX_MANIFEST_BYTES = 512 * 1024

_STAMP_RE = re.compile(r"^\d{4}-\d{2}-\d{2}:\d{4}$")

# validate(data) -> None if the set is usable, else (code, plain-language
# detail), code "newer" (needs a newer NuMa) or "invalid".
Validator = Callable[[dict], "tuple[str, str] | None"]


def installed_dir() -> Path:
    return _platform_utils.get_data_dir() / "starter"


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------

def verify_bundle(manifest_bytes: bytes, signature_b64: bytes | str,
                  data_bytes: bytes | None = None) -> dict | None:
    """Return the parsed manifest if its signature is valid (and, when
    data_bytes is given, the data file matches the manifest's hash, size and
    stamp); otherwise None. Never raises."""
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
        key = Ed25519PublicKey.from_public_bytes(base64.b64decode(_manual_update._PUBLIC_KEY_B64))
        sig = base64.b64decode(signature_b64.strip() if isinstance(signature_b64, (bytes, str)) else b"",
                               validate=True)
        try:
            key.verify(sig, manifest_bytes)
        except InvalidSignature:
            return None
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        if manifest.get("format") != 1 or not _STAMP_RE.match(str(manifest.get("stamp", ""))):
            return None
        if not isinstance(manifest.get("starter_format"), int) or not isinstance(manifest.get("items"), dict):
            return None
        if data_bytes is not None:
            if len(data_bytes) != manifest.get("size"):
                return None
            if hashlib.sha256(data_bytes).hexdigest() != manifest.get("sha256"):
                return None
            if json.loads(data_bytes.decode("utf-8")).get("stamp") != manifest["stamp"]:
                return None
        return manifest
    except Exception:
        return None


# ---------------------------------------------------------------------------
# The downloaded set
# ---------------------------------------------------------------------------

_installed_cache: tuple[tuple, tuple[dict, dict] | None] | None = None


def load_installed() -> tuple[dict, dict] | None:
    """(starter data, verified manifest) of the downloaded set, or None if
    there is none or it fails verification. Re-verified whenever the files
    change. The content check (demo_data.validate_starter_set) is the
    caller's."""
    global _installed_cache
    d = installed_dir()
    paths = (d / DATA_ASSET, d / MANIFEST_ASSET, d / SIGNATURE_ASSET)
    try:
        key = (str(d),) + tuple((p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    except OSError:
        return None
    if _installed_cache and _installed_cache[0] == key:
        return _installed_cache[1]
    result = None
    try:
        data_bytes = paths[0].read_bytes()
        manifest = verify_bundle(paths[1].read_bytes(), paths[2].read_bytes(), data_bytes)
        if manifest:
            result = (json.loads(data_bytes.decode("utf-8")), manifest)
    except (OSError, ValueError):
        result = None
    _installed_cache = (key, result)
    return result


# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------

def _fetch(name: str, max_bytes: int, timeout: float) -> bytes | None:
    req = urllib.request.Request(f"{_ASSET_BASE}/{name}", headers={"User-Agent": "NutriMagnus-starter-update"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = resp.read(max_bytes + 1)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, ValueError, OSError):
        return None
    return data if len(data) <= max_bytes else None


_cache: dict | None = None
_cache_checked_at: float = 0.0
_cache_for: tuple | None = None


def clear_cache() -> None:
    global _cache, _cache_checked_at, _cache_for
    _cache = None
    _cache_checked_at = 0.0
    _cache_for = None


def check_for_update(current_stamp: str | None, supported_format: int) -> dict | None:
    """Return {'stamp', 'items', 'url'} if a newer, correctly signed starter
    set this program can read is published, else None. 'items' is the set's
    per-item summary (demo_data.starter_manifest() shape). Only the small
    signed manifest is fetched here; install_update() fetches the set."""
    global _cache, _cache_checked_at, _cache_for
    now = time.monotonic()
    key = (current_stamp, supported_format)
    if _cache_for == key and now - _cache_checked_at < _CACHE_TTL_SECONDS:
        return _cache
    result = None
    man = _fetch(MANIFEST_ASSET, _MAX_MANIFEST_BYTES, _TIMEOUT_SECONDS)
    sig = _fetch(SIGNATURE_ASSET, _MAX_MANIFEST_BYTES, _TIMEOUT_SECONDS) if man else None
    manifest = verify_bundle(man, sig) if man and sig else None
    if (manifest and manifest["starter_format"] <= supported_format
            and (current_stamp is None or manifest["stamp"] > current_stamp)):
        result = {"stamp": manifest["stamp"], "items": manifest["items"], "url": RELEASE_PAGE_URL}
    _cache, _cache_checked_at, _cache_for = result, now, key
    return result


_HELP = "text Tom (see Getting more help)"


def install_update(current_stamp: str | None, validate: Validator) -> dict:
    """Download, verify, check, and keep the published starter set. Returns
    {'ok': True, 'stamp': ...} or {'ok': False, 'error': plain-language
    reason}. Nothing is written unless everything passes, and nothing in the
    user's foods or recipes is touched: the caller makes the new set active,
    and the user then chooses what to add in Settings."""
    man = _fetch(MANIFEST_ASSET, _MAX_MANIFEST_BYTES, _DOWNLOAD_TIMEOUT_SECONDS)
    sig = _fetch(SIGNATURE_ASSET, _MAX_MANIFEST_BYTES, _DOWNLOAD_TIMEOUT_SECONDS)
    if not man or not sig:
        return {"ok": False, "error": "Couldn't reach GitHub — this is usually just your internet connection. "
                                      "Check that you're online and try again."}
    manifest = verify_bundle(man, sig)
    if not manifest:
        return {"ok": False, "error": "The new starter foods failed NutriMagnus's safety check, so they were NOT "
                                      f"installed. Trying again won't help — please {_HELP} so this can be fixed."}
    if current_stamp is not None and manifest["stamp"] <= current_stamp:
        return {"ok": False, "error": "You already have the newest starter foods, so there was nothing to install."}
    data_bytes = _fetch(DATA_ASSET, _MAX_DATA_BYTES, _DOWNLOAD_TIMEOUT_SECONDS)
    if not data_bytes:
        return {"ok": False, "error": "The starter foods didn't finish downloading — this is usually a brief "
                                      f"connection problem. Try again in a minute; if it keeps failing, {_HELP}."}
    if not verify_bundle(man, sig, data_bytes):
        return {"ok": False, "error": "The downloaded starter foods failed NutriMagnus's safety check, so they were "
                                      "NOT installed. Trying once more is fine (a bad download can cause this); "
                                      f"if it fails again, please {_HELP}."}
    try:
        problem = validate(json.loads(data_bytes.decode("utf-8")))
    except Exception:  # a malformed set must never break the page
        problem = ("invalid", "it couldn't be read")
    if problem:
        code, detail = problem
        if code == "newer":
            return {"ok": False, "error": "These starter foods need a newer version of NutriMagnus than the one "
                                          "you're running, so they were NOT installed. Update NutriMagnus first; "
                                          "the update brings them with it."}
        return {"ok": False, "error": f"The new starter foods have a problem ({detail}), so they were NOT "
                                      f"installed. Trying again won't help — please {_HELP} so this can be fixed."}
    try:
        d = installed_dir()
        d.mkdir(parents=True, exist_ok=True)
        # Data first, manifest/sig last: a half-finished install fails
        # verification (mismatched hash) and is ignored, never used.
        for name, blob in ((DATA_ASSET, data_bytes), (MANIFEST_ASSET, man), (SIGNATURE_ASSET, sig)):
            tmp = d / (name + ".tmp")
            tmp.write_bytes(blob)
            tmp.replace(d / name)
    except OSError as exc:
        return {"ok": False, "error": f"Couldn't save the starter foods on this computer ({exc}). Try again; "
                                      f"if it keeps failing, {_HELP}."}
    clear_cache()
    return {"ok": True, "stamp": manifest["stamp"]}
