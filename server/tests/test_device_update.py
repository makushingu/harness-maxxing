"""A paired computer updates Harness Link from its own server: the offer (button in Settings -> Devices) and the
download with its token (`harness-link update`)."""
from __future__ import annotations

import hashlib

from tests.test_devices import CAPS_PC, FakeDevice, _online, _pair, _ws, dv  # noqa: F401 (fixture)
from tests.conftest import wait_for


def test_a_paired_computer_downloads_the_app_with_its_token(dv, tmp_path, monkeypatch):
    p = _pair(dv, os_name="darwin", name="mac", caps=CAPS_PC)
    (tmp_path / "bins" / "VERSION").write_text("9.9.9\n")
    r = dv.get("/api/devices/update/darwin-arm64", headers={"Authorization": f"Bearer {p['token']}"})
    assert r.status_code == 200
    assert r.content == b"APP-harness-link-darwin-arm64"                          # generic: no pairing trailer
    assert r.headers["x-link-version"] == "9.9.9"
    assert r.headers["x-link-sha256"] == hashlib.sha256(r.content).hexdigest()
    assert dv.get("/api/devices").json()["latest"] == "9.9.9"
    assert dv.get("/api/devices/update/darwin-arm64", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert dv.get("/api/devices/update/darwin-arm64").status_code == 401
    assert dv.get("/api/devices/update/android",
                  headers={"Authorization": f"Bearer {p['token']}"}).status_code == 404


def test_the_offer_reaches_an_app_that_can_update_only(dv, tmp_path):
    (tmp_path / "bins" / "VERSION").write_text("9.9.9")
    old = _pair(dv, os_name="darwin", name="old mac", caps=CAPS_PC)
    assert dv.post(f"/api/devices/{old['device_id']}/update").json()["status"] == "offline"
    with _ws(dv, old["token"]) as ws:
        FakeDevice(ws, os_name="darwin", caps=CAPS_PC).start()
        _online(dv, old["device_id"])
        assert dv.post(f"/api/devices/{old['device_id']}/update").json()["status"] == "unsupported"
    new = _pair(dv, os_name="darwin", name="new mac", caps=CAPS_PC + ["update"])
    with _ws(dv, new["token"]) as ws:
        fd = FakeDevice(ws, os_name="darwin", caps=CAPS_PC + ["update"]).start()
        _online(dv, new["device_id"])
        assert dv.post(f"/api/devices/{new['device_id']}/update").json() == {"status": "sent", "version": "9.9.9"}
        wait_for(lambda: fd.of("update"), 5)
        assert fd.of("update")[0] == {"t": "update", "version": "9.9.9"}
    phone = _pair(dv, name="Pixel")
    assert dv.post(f"/api/devices/{phone['device_id']}/update").json()["status"] == "unsupported"
    assert dv.post("/api/devices/dev_nope/update").status_code == 404
