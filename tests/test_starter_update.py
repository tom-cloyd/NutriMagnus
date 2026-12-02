"""Tests for starter sets published on their own: numa_app/services/starter_update.py
(signed download), demo_data's content check, stamp-keeping writer and active-set
choice, the home-page banner and install route, and scripts/publish_starter_data.py."""
import base64
import copy
import hashlib
import importlib.util
import json
import pathlib

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from numa_app.services import demo_data
from numa_app.services import manual_update as mu
from numa_app.services import starter_update as su

NEWER = "2099-01-01:0000"
_EXTRA = {"fdc_id": 99999901, "name": "* Test Extra Food", "data_type": "SR Legacy",
          "nutrients": {"calories": 10.0, "protein_g": 1.0}, "portions": []}


def _set(stamp=NEWER, extra=True, **over):
    """A copy of the bundled starter set, dated `stamp`, by default with one
    food the bundled set lacks."""
    data = copy.deepcopy(demo_data.BUNDLED)
    data["stamp"] = stamp
    if extra:
        data["foods"].append(copy.deepcopy(_EXTRA))
    data.update(over)
    return data


@pytest.fixture
def signer(monkeypatch):
    key = Ed25519PrivateKey.generate()
    pub = base64.b64encode(key.public_key().public_bytes(serialization.Encoding.Raw,
                                                         serialization.PublicFormat.Raw)).decode()
    monkeypatch.setattr(mu, "_PUBLIC_KEY_B64", pub)
    su._installed_cache = None
    su.clear_cache()

    def make(data=None, **over):
        data = _set() if data is None else data
        data_bytes = json.dumps(data, indent=2).encode()
        m = {"format": 1, "stamp": data.get("stamp"), "starter_format": data.get("format", 1),
             "sha256": hashlib.sha256(data_bytes).hexdigest(), "size": len(data_bytes),
             "items": demo_data.starter_manifest(data["foods"], data["recipes"])}
        m.update(over)
        mb = json.dumps(m).encode()
        return mb, base64.b64encode(key.sign(mb)), data_bytes
    make.key = key
    return make


@pytest.fixture
def restore_active(monkeypatch):
    """Put the active starter set back after a test switches it."""
    for name in ("DEMO_FOODS", "DEMO_PANTRY", "DEMO_RECIPES", "ACTIVE"):
        monkeypatch.setattr(demo_data, name, getattr(demo_data, name))


def _serve(monkeypatch, bundle):
    mb, sig, data_bytes = bundle
    files = {su.MANIFEST_ASSET: mb, su.SIGNATURE_ASSET: sig, su.DATA_ASSET: data_bytes}
    monkeypatch.setattr(su, "_fetch", lambda name, *a, **kw: files.get(name))


def _install_files(bundle):
    d = su.installed_dir()
    d.mkdir(parents=True, exist_ok=True)
    mb, sig, data_bytes = bundle
    (d / su.DATA_ASSET).write_bytes(data_bytes)
    (d / su.MANIFEST_ASSET).write_bytes(mb)
    (d / su.SIGNATURE_ASSET).write_bytes(sig)


# ── Signature and manifest ────────────────────────────────────────────────

def test_valid_bundle_verifies(signer):
    mb, sig, data = signer()
    assert su.verify_bundle(mb, sig, data)["stamp"] == NEWER


def test_tampered_data_rejected(signer):
    mb, sig, data = signer()
    assert su.verify_bundle(mb, sig, data.replace(b"Test Extra Food", b"Test Extra Fool")) is None


def test_wrong_key_rejected(signer):
    mb, _, data = signer()
    assert su.verify_bundle(mb, base64.b64encode(Ed25519PrivateKey.generate().sign(mb)), data) is None


def test_data_stamp_must_match_the_manifest(signer):
    mb, sig, data = signer(stamp="2098-01-01:0000")
    assert su.verify_bundle(mb, sig) is not None
    assert su.verify_bundle(mb, sig, data) is None


# ── Content check ─────────────────────────────────────────────────────────

def test_the_shipped_set_passes_the_content_check():
    assert demo_data.validate_starter_set(demo_data.BUNDLED) is None


@pytest.mark.parametrize("change, code", [
    (lambda d: d.update(format=demo_data.STARTER_FORMAT + 1), "newer"),
    (lambda d: d["foods"][-1]["nutrients"].update(new_nutrient_mg=1.0), "newer"),
    (lambda d: d.pop("stamp"), "invalid"),
    (lambda d: d.update(pantry=["* Test Extra Food"]), "invalid"),
    (lambda d: d["foods"][-1].update(gi={"estimate": 50, "source": "Atkinson 2021 tables"}), "invalid"),
    (lambda d: d["foods"].append(dict(d["foods"][-1])), "invalid"),
    (lambda d: d["recipes"][0]["ingredients"].append(["* Not A Food", 10, "g", "food"]), "invalid"),
    (lambda d: d["recipes"][0]["ingredients"].append([d["recipes"][-1]["name"], 10, "g", "recipe"]), "invalid"),
])
def test_content_check_refuses_what_this_program_cant_load(change, code):
    data = _set()
    change(data)
    assert demo_data.validate_starter_set(data)[0] == code


def test_a_shareable_gi_value_is_accepted():
    data = _set()
    data["foods"][-1]["gi"] = {"estimate": 50, "source": None}
    assert demo_data.validate_starter_set(data) is None


# ── The stamp-keeping writer ──────────────────────────────────────────────

def test_writer_keeps_the_stamp_when_nothing_changed(tmp_path, monkeypatch):
    path = tmp_path / "starter_data.json"
    monkeypatch.setattr(demo_data, "_now_stamp", lambda: "2026-01-01:0000")
    demo_data.write_starter_file(path, {"foods": [], "pantry": [], "recipes": []})
    first = path.read_bytes()
    assert json.loads(first)["format"] == demo_data.STARTER_FORMAT
    monkeypatch.setattr(demo_data, "_now_stamp", lambda: "2026-02-02:0000")
    demo_data.write_starter_file(path, {"foods": [], "pantry": [], "recipes": []})
    assert path.read_bytes() == first
    demo_data.write_starter_file(path, {"foods": [_EXTRA], "pantry": [], "recipes": []})
    assert json.loads(path.read_text())["stamp"] == "2026-02-02:0000"


# ── Which set is active ───────────────────────────────────────────────────

def test_from_source_a_downloaded_set_is_never_used(signer, restore_active):
    _install_files(signer())
    assert demo_data.activate_best_set()["source"] == "built-in"


def test_a_newer_downloaded_set_becomes_active(signer, restore_active, monkeypatch):
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    _install_files(signer())
    assert demo_data.activate_best_set() == {"source": "downloaded", "stamp": NEWER}
    assert any(f["name"] == _EXTRA["name"] for f in demo_data.DEMO_FOODS)


def test_an_older_downloaded_set_gives_way_to_the_built_in_one(signer, restore_active, monkeypatch):
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    _install_files(signer(_set(stamp="2000-01-01:0000")))
    assert demo_data.activate_best_set()["source"] == "built-in"
    assert not any(f["name"] == _EXTRA["name"] for f in demo_data.DEMO_FOODS)


def test_a_downloaded_set_failing_the_content_check_is_not_used(signer, restore_active, monkeypatch):
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    data = _set()
    data["foods"][-1]["nutrients"]["new_nutrient_mg"] = 1.0
    _install_files(signer(data))
    assert demo_data.activate_best_set()["source"] == "built-in"


def test_a_tampered_downloaded_set_is_not_used(signer, restore_active, monkeypatch):
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    mb, sig, data = signer()
    _install_files((mb, sig, data.replace(b"Test Extra Food", b"Test Extra Fool")))
    assert demo_data.activate_best_set()["source"] == "built-in"


# ── Checking and installing ───────────────────────────────────────────────

def test_check_reports_a_newer_set(signer, monkeypatch):
    _serve(monkeypatch, signer())
    found = su.check_for_update(demo_data.BUNDLED["stamp"], demo_data.STARTER_FORMAT)
    assert found["stamp"] == NEWER and str(_EXTRA["fdc_id"]) in found["items"]["foods"]


def test_check_ignores_a_set_that_isnt_newer_or_needs_a_newer_program(signer, monkeypatch):
    _serve(monkeypatch, signer())
    assert su.check_for_update(NEWER, demo_data.STARTER_FORMAT) is None
    su.clear_cache()
    _serve(monkeypatch, signer(starter_format=demo_data.STARTER_FORMAT + 1))
    assert su.check_for_update(demo_data.BUNDLED["stamp"], demo_data.STARTER_FORMAT) is None


def test_install_keeps_a_good_set(signer, monkeypatch):
    _serve(monkeypatch, signer())
    result = su.install_update(demo_data.BUNDLED["stamp"], demo_data.validate_starter_set)
    assert result == {"ok": True, "stamp": NEWER}
    assert su.load_installed()[1]["stamp"] == NEWER


def test_install_refuses_a_set_needing_a_newer_program_and_writes_nothing(signer, monkeypatch):
    data = _set()
    data["foods"][-1]["nutrients"]["new_nutrient_mg"] = 1.0
    _serve(monkeypatch, signer(data))
    result = su.install_update(demo_data.BUNDLED["stamp"], demo_data.validate_starter_set)
    assert not result["ok"] and "newer version of NutriMagnus" in result["error"]
    assert not su.installed_dir().exists()


def test_install_refuses_when_already_newest_or_offline(signer, monkeypatch):
    _serve(monkeypatch, signer())
    assert "already have" in su.install_update(NEWER, demo_data.validate_starter_set)["error"]
    monkeypatch.setattr(su, "_fetch", lambda *a, **kw: None)
    assert "Couldn't reach GitHub" in su.install_update(None, demo_data.validate_starter_set)["error"]


# ── Home page and route ───────────────────────────────────────────────────

def test_home_offers_the_new_set_and_installing_it_lists_its_new_items(signer, restore_active, monkeypatch):
    from web import backend
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    monkeypatch.setattr(backend, "_is_curator", lambda: False)
    _serve(monkeypatch, signer())
    client = TestClient(backend.app)
    page = client.get("/").text
    assert "NEW STARTER FOODS AVAILABLE" in page and "adds 1 new starter food" in page
    assert "NEW STARTER ITEMS" not in page

    page = client.post("/starter-update-now").text
    assert "Starter foods updated" in page
    assert demo_data.ACTIVE == {"source": "downloaded", "stamp": NEWER}
    assert "NEW STARTER ITEMS" in page and "NEW STARTER FOODS AVAILABLE" not in page
    assert "Starter set in use: <strong>downloaded</strong>" in client.get("/settings").text


def test_home_banner_can_be_dismissed_for_that_set(signer, monkeypatch):
    from web import backend
    monkeypatch.setattr(demo_data, "_downloads_allowed", lambda: True)
    _serve(monkeypatch, signer())
    client = TestClient(backend.app)
    page = client.post("/starter-update/ack-banner", data={"stamp": NEWER}).text
    assert "NEW STARTER FOODS AVAILABLE" not in page


def test_home_shows_no_banner_from_source(signer, monkeypatch):
    from web import backend
    _serve(monkeypatch, signer())
    assert "NEW STARTER FOODS AVAILABLE" not in TestClient(backend.app).get("/").text


def test_a_failed_install_says_so(signer, monkeypatch):
    from web import backend
    monkeypatch.setattr(su, "_fetch", lambda *a, **kw: None)
    page = TestClient(backend.app).post("/starter-update-now").text
    assert "STARTER FOODS UPDATE FAILED" in page


# ── Publishing ────────────────────────────────────────────────────────────

def test_publish_signs_the_shipped_file_so_the_program_accepts_it(signer, tmp_path):
    spec = importlib.util.spec_from_file_location(
        "publish_starter_data", pathlib.Path(__file__).resolve().parent.parent / "scripts" / "publish_starter_data.py")
    pub = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pub)
    key_path = tmp_path / "key.pem"
    key_path.write_bytes(signer.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                  serialization.NoEncryption()))
    out = tmp_path / "out"
    out.mkdir()
    manifest = pub.build_bundle(out, pub.DATA_FILE.read_bytes(), key_path)
    assert manifest["stamp"] == demo_data.BUNDLED["stamp"]
    assert manifest["items"] == demo_data.starter_manifest(demo_data.BUNDLED["foods"], demo_data.BUNDLED["recipes"])
    assert su.verify_bundle((out / su.MANIFEST_ASSET).read_bytes(), (out / su.SIGNATURE_ASSET).read_bytes(),
                            (out / su.DATA_ASSET).read_bytes())
