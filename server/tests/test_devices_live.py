"""Live mode (devices/live.py, devices/instant.py): the voice of a call sees a device and acts on it."""
from __future__ import annotations

import pytest

from maxxing.devices import instant, live
from maxxing.sessions import store as sstore
from test_devices import CAPS_PC, FakeDevice, T, _online, _pair, _ws, dv  # noqa: F401 - the fixture


# ---- instant phrases ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize("text,calls", [
    ("descends", [("scroll", {"dy": 5})]),
    ("Monte un peu", [("scroll", {"dy": -2})]),
    ("scroll down 3", [("scroll", {"dy": 3})]),
    ("onglet suivant", [("key", {"keys": "ctrl+tab"})]),
    ("appuie sur contrôle shift t", [("key", {"keys": "ctrl+shift+t"})]),
    ("cherche dans la page", [("key", {"keys": "ctrl+f"})]),
    ("page suivante", [("key", {"keys": "pagedown"})]),
    ("Ouvre Paramètres", [("open_app", {"name": "Paramètres"})]),
    ("Tape Bonjour Anna.", [("type", {"text": "Bonjour Anna"})]),
    ("please open Google Chrome", [("open_app", {"name": "Google Chrome"})]),
])
def test_instant_phrases(text, calls):
    assert instant.match(text, "linux")[0] == calls


@pytest.mark.parametrize("text", [
    "ouvre les réglages et active le mode sombre", "tape une réponse à Anna", "what is on my screen?",
    "open the settings then dark mode", "press ctrl and s", "", "x" * 300,
])
def test_tasks_go_to_the_session(text):
    assert instant.match(text, "linux") is None


def test_command_key_on_a_mac_and_again_after_a_scroll():
    assert instant.match("zoom in", "darwin")[0] == [("key", {"keys": "cmd+plus"})]
    assert instant.match("encore", "linux", ("d", "s"), now=10) is None          # nothing to repeat
    instant.match("descends beaucoup", "linux", ("d", "s"), now=10)
    assert instant.match("encore", "linux", ("d", "s"), now=12)[0] == [("scroll", {"dy": 15})]
    assert instant.match("encore un peu", "linux", ("d", "s"), now=13)[0] == [("scroll", {"dy": 7})]
    assert instant.match("encore", "linux", ("d", "s"), now=13 + instant.REPEAT_S + 1) is None
    assert instant.match("encore", "linux", ("d", "other"), now=12) is None     # per device and session


# ---- command lines ------------------------------------------------------------------------------------------------
def test_parse_commands():
    assert live.parse('click 10 20\ndouble 5 6\nclick 1 2 right\ntype "a \\"b\\"\\n"\nkey ctrl+s\nwait 9999\n'
                      'scroll 0 3\nscroll 4 5 0 -2\nopen "Notes"\ndrag 1 2 3 4\n# note') == [
        ("click", {"x": 10, "y": 20, "button": "left", "double": False}),
        ("click", {"x": 5, "y": 6, "button": "left", "double": True}),
        ("click", {"x": 1, "y": 2, "button": "right", "double": False}),
        ("type", {"text": 'a "b"\n'}),
        ("key", {"keys": "ctrl+s"}),
        ("wait", {"ms": live.MAX_WAIT_MS}),
        ("scroll", {"dx": 0, "dy": 3}),
        ("scroll", {"x": 4, "y": 5, "dx": 0, "dy": -2}),
        ("open_app", {"name": "Notes"}),
        ("drag", {"x1": 1, "y1": 2, "x2": 3, "y2": 4}),
    ]
    for bad in ("", "click 10", "click a b", "rm -rf /", "scroll 1", 'type "open', "click 1 2 sideways",
                "\n".join(["key a"] * (live.MAX_LINES + 1))):
        with pytest.raises(ValueError):
            live.parse(bad)


# ---- the API ------------------------------------------------------------------------------------------------------
def _session() -> str:
    m = sstore.new_meta(T, "call")
    sstore.create(m)
    return m["id"]


def test_look_act_and_instant_through_claudes_tool_path(dv):
    p = _pair(dv, "linux", "laptop", CAPS_PC)
    did = p["device_id"]
    sid = _session()
    with _ws(dv, p["token"]) as ws:
        dev = FakeDevice(ws, "linux", CAPS_PC, (2048, 1152)).start()
        _online(dv, did)
        listed = dv.get(f"/api/devices/live/{sid}").json()["devices"]
        assert [(d["id"], d["mode"], d["online"]) for d in listed] == [(did, "control", True)]
        r = dv.post(f"/api/devices/live/{sid}/look", json={"device": did}).json()
        assert (r["w"], r["h"]) == (live.LOOK_MAX_W, 576) and r["jpeg"] and r["hash"]
        assert dev.of("shot")[-1]["live"] is True
        # a click in the picture's pixels, typed text, no picture taken after the actions
        shots = len(dev.of("shot"))
        r = dv.post(f"/api/devices/live/{sid}/act", json={"device": did, "commands": 'click 512 288\ntype "hi"'}).json()
        assert r == {"ok": True, "done": 2, "said": "Done."}
        inp = dev.of("input")
        assert inp[0]["a"] == "click" and (inp[0]["x"], inp[0]["y"], inp[0]["sw"], inp[0]["sh"]) == (512, 288, 1024, 576)
        assert inp[1]["a"] == "type" and inp[1]["text"] == "hi" and len(dev.of("shot")) == shots
        # Gemini points on a 0-1000 grid over the picture
        r = dv.post(f"/api/devices/live/{sid}/act", json={"device": did, "commands": "click 500 1000", "grid": 1000}).json()
        assert r["ok"] and (dev.of("input")[-1]["x"], dev.of("input")[-1]["y"]) == (512, 576)
        # a refusal stops the rest
        r = dv.post(f"/api/devices/live/{sid}/act", json={"device": did, "commands": "click 5000 5\nkey enter"}).json()
        assert not r["ok"] and r["done"] == 0 and "outside" in r["said"] and len(dev.of("input")) == 3
        bad = dv.post(f"/api/devices/live/{sid}/act", json={"device": did, "commands": "format c:"}).json()
        assert not bad["ok"] and "unknown command" in bad["said"]
        # an instant phrase: a scroll at the middle of the picture; a task: not matched, nothing sent
        r = dv.post(f"/api/devices/live/{sid}/instant", json={"device": did, "text": "descends"}).json()
        last = dev.of("input")[-1]
        assert r["matched"] and r["ok"] and (last["a"], last["dy"], last["x"], last["y"]) == ("scroll", 5, 512, 288)
        n = len(dev.of("input"))
        assert dv.post(f"/api/devices/live/{sid}/instant",
                       json={"device": did, "text": "réponds à Anna"}).json() == {"matched": False}
        assert len(dev.of("input")) == n
        # view only: looks, never acts
        assert dv.put(f"/api/devices/{did}", json={"mode": "view"}).status_code == 200
        assert dv.post(f"/api/devices/live/{sid}/instant", json={"device": did, "text": "descends"}).json() == \
            {"matched": False}
        r = dv.post(f"/api/devices/live/{sid}/act", json={"device": did, "commands": "key enter"}).json()
        assert not r["ok"] and "view" in r["said"].lower() and len(dev.of("input")) == n
        assert dv.post(f"/api/devices/live/{sid}/look", json={"device": did}).status_code == 200


def test_look_answers_same_when_the_screen_did_not_change(dv):
    p = _pair(dv, "linux", "laptop", CAPS_PC)
    did = p["device_id"]
    sid = _session()
    with _ws(dv, p["token"]) as ws:
        dev = FakeDevice(ws, "linux", CAPS_PC, (1280, 720)).start()
        _online(dv, did)
        dev.got = []                                              # the fake's picture depends on len(got)
        a = dv.post(f"/api/devices/live/{sid}/look", json={"device": did}).json()
        dev.got = []
        b = dv.post(f"/api/devices/live/{sid}/look", json={"device": did, "last": a["hash"]}).json()
        assert b == {"same": True, "hash": a["hash"], "w": 1024, "h": 576}


def test_live_needs_a_session_and_a_device_of_its_access(dv):
    assert dv.get("/api/devices/live/nope").status_code == 404
    sid = _session()
    assert dv.get(f"/api/devices/live/{sid}").json() == {"devices": []}
    assert dv.post(f"/api/devices/live/{sid}/look", json={"device": "d_unknown"}).status_code == 404
