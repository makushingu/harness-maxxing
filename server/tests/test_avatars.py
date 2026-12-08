"""Special characters made on this server (<workspace>/avatars, maxxing/avatars.py) and the avatar field `special`."""
import json
import os
import threading

import pytest

from maxxing import agents, avatars, cli

ROBOT = {"schema": 1, "name": "Robot", "colors": {"p": "#a9b3c6", "P": "#6b7489", "l": "#ff5a4f"},
         "body": {"y": 1, "rows": ["......PP", "...ppppp", "...pkkkk", "...ppppp", "...ppPPP", "....pppp"]},
         "eyes": {"y": 3, "rows": ["......l."]}, "blink": {"y": 3, "rows": [".....ll."]}}


def _put(mx, sid, data):
    d = mx["ws"] / "avatars"
    d.mkdir(exist_ok=True)
    (d / f"{sid}.json").write_text(json.dumps(data) if not isinstance(data, str) else data, encoding="utf-8")


@pytest.mark.parametrize("change, why", [
    ({"colors": {"m": "#ffffff"}}, "built-in role"),                       # a letter of the built-in palette
    ({"colors": {"\U0001D400": "#ffffff"}}, "ASCII letter"),                # outside the BMP: 2 UTF-16 units in pixels.ts
    ({"body": {"y": 6, "rows": ["...ppppp"] * 7}}, "above the neck"),       # the head must nod as one
    ({"body": {"y": 1, "rows": ["...pppp"]}}, "8 \\(left half"),             # a row of 7
    ({"eyes": {"y": 3, "rows": ["......z."]}}, "not in colors"),            # an unknown letter
    ({"bust": {"y": 10, "rows": ["..cccppp"]}}, "row 12"),
    ({"name": ""}, "name"),
    ({"eyes": None}, "eyes: missing"),
])
def test_a_wrong_character_is_refused_with_why(mx, change, why):
    with pytest.raises(avatars.SpecialError, match=why):
        avatars.clean({**ROBOT, **change}, "robot")


def test_the_list_keeps_good_files_and_says_why_the_others_are_left_out(mx):
    _put(mx, "robot", ROBOT)
    _put(mx, "broken", "{not json")
    _put(mx, "frog", ROBOT)                                                   # a built-in name
    items, warnings = avatars.list_specials()
    assert [i["id"] for i in items] == ["robot"] and items[0]["body"]["rows"][0] == "......PP"
    assert len(warnings) == 2 and any(w.startswith("broken.json") for w in warnings)


def test_api_lists_and_deletes_and_avatars_wear_them(client, mx):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    _put(mx, "robot", ROBOT)
    assert [s["id"] for s in client.get("/api/agents/specials").json()["specials"]] == ["robot"]
    # an avatar keeps the id of a character of this server, even once its file is gone
    assert agents._clean_avatar({"special": "robot"}, "w")["special"] == "robot"
    assert client.delete("/api/agents/specials/robot").json() == {"ok": True}
    assert client.get("/api/agents/specials").json()["specials"] == []
    assert client.delete("/api/agents/specials/robot").status_code == 404
    assert agents._clean_avatar({"special": "robot"}, "w")["special"] == "robot"
    assert agents._clean_avatar({"special": "../x"}, "w")["special"] == "none"


def test_special_hair_saved_before_becomes_special():
    a = agents._clean_avatar({"hair": "frog", "face": "smile"}, "Writer")
    assert a["special"] == "frog" and a["hair"] in agents.AVATAR["hair"]
    assert agents.random_avatar("acme")["special"] == "none"


def test_cli_check_shows_the_character(mx, capsys):
    _put(mx, "robot", ROBOT)
    assert cli.main(["agents", "special", "check", "robot", "--show"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("OK: Robot") and " 1 ......PPPP......" in out and "12 ...cccCssCccc..." in out
    _put(mx, "bad", {**ROBOT, "colors": {"k": "#000000"}})
    assert cli.main(["agents", "special", "check", "bad"]) == 2


def test_a_fifo_is_left_out_without_blocking_the_list(mx):
    _put(mx, "robot", ROBOT)
    os.mkfifo(mx["ws"] / "avatars" / "pipe.json")
    res = []
    th = threading.Thread(target=lambda: res.append(avatars.list_specials()), daemon=True)
    th.start()
    th.join(3)
    assert not th.is_alive(), "list_specials() blocked on a FIFO"
    items, warnings = res[0]
    assert [i["id"] for i in items] == ["robot"]
    assert len(warnings) == 1 and warnings[0].startswith("pipe.json")


def test_remove_of_a_file_deleted_meanwhile_is_unknown_not_a_crash(mx, monkeypatch):
    _put(mx, "robot", ROBOT)
    f = mx["ws"] / "avatars" / "robot.json"
    real_is_file = type(f).is_file

    def is_file_then_gone(self):
        ok = real_is_file(self)
        if self == f:
            f.unlink()                                                      # another request deletes it now
        return ok

    monkeypatch.setattr(type(f), "is_file", is_file_then_gone)
    with pytest.raises(avatars.SpecialError, match="unknown special character"):
        avatars.remove("robot")


def test_files_beyond_the_maximum_are_left_out_with_a_warning(mx):
    for i in range(avatars.MAX_SPECIALS + 1):
        _put(mx, f"robot-{i:03}", ROBOT)
    items, warnings = avatars.list_specials()
    assert len(items) == avatars.MAX_SPECIALS
    assert warnings == [f"robot-{avatars.MAX_SPECIALS:03}.json: too many characters (max {avatars.MAX_SPECIALS})"]


def test_a_name_of_object_prototype_is_not_a_character(mx):
    # pixels.ts finds the built-in characters in an object literal: SPECIALS['constructor'] is a function there
    with pytest.raises(avatars.SpecialError, match="file name"):
        avatars.clean(ROBOT, "constructor")
    _put(mx, "constructor", ROBOT)
    items, warnings = avatars.list_specials()
    assert items == [] and warnings[0].startswith("constructor.json")
    assert agents._clean_avatar({"special": "constructor"}, "w")["special"] != "constructor"


def test_a_json_nested_too_deep_is_a_warning_not_a_crash(client, mx):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    _put(mx, "robot", ROBOT)
    _put(mx, "deep", "[" * 15000)                              # under MAX_BYTES, deeper than the JSON decoder recurses
    items, warnings = avatars.list_specials()
    assert [i["id"] for i in items] == ["robot"] and any(w.startswith("deep.json") for w in warnings)
    r = client.get("/api/agents/specials")
    assert r.status_code == 200 and r.json()["warnings"]


def test_an_id_ending_with_a_newline_is_not_a_character():
    assert avatars.is_id("robot") and not avatars.is_id("robot\n")
    assert agents._clean_avatar({"special": "robot\n"}, "w")["special"] == "none"
