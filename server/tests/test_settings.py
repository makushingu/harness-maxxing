import json
from pathlib import Path

import pytest

from _org_helpers import client, org  # noqa: F401
from maxxing import config


def test_get_defaults(client, org):
    s = client.get("/api/settings").json()
    assert s == {"timezone": "UTC", "language": "en", "public_url": "", "files_root": str(org.tmp),
                 "presentation_default": False, "daily_budget_usd": 0.0, "daily_budget_hard": False, "limit_retry": True, "account_auto_switch": False, "limit_retry_delay_s": 60, "session_limit_retry": False, "alert_spend_factor": 3.0, "alert_turn_usd": 0.0, "alert_tool_errors": True, "plan_alert_pct": 80, "usage_widget": False, "tasks_page": False, "git_page": False, "code_mode": False, "infra_page": False, "team_page": False, "agents_page": False, "mail_page": False, "browser_feature": False, "devices_feature": False, "local_models_feature": False, "jarvis_feature": False, "screenshot_button": False,
                 "maxxing_mode": False,
                 "memory_max_lines": 100, "archive_keep_days": 90, "cpu_priorities": True, "result_line_hidden": [], "donation_hidden": False, "sidebar_order": [],
                 "sidebar_hidden": [], "sidebar_added": [], "apps_layout": [], "app_icons": {}, "nav_badges_hidden": [],
                 "accounts_feature": False, "managed": None}


def test_screenshot_button_is_off_by_default(client, org):
    assert config.load_config().get("screenshot_button") is False
    r = client.put("/api/settings", json={"screenshot_button": True})
    assert r.status_code == 200 and r.json()["screenshot_button"] is True
    assert config.load_config()["screenshot_button"] is True


def test_maxxing_mode_is_an_opt_in_feature(client, org):
    assert config.load_config().get("maxxing_mode") is False             # beta: off by default
    r = client.put("/api/settings", json={"maxxing_mode": True})
    assert r.status_code == 200 and r.json()["maxxing_mode"] is True
    assert config.load_config()["maxxing_mode"] is True
    assert client.put("/api/settings", json={"timezone": "UTC"}).json()["maxxing_mode"] is True
    assert client.put("/api/settings", json={"maxxing_mode": "maybe"}).status_code == 422
    assert client.put("/api/settings", json={"maxxing_mode": False}).json()["maxxing_mode"] is False


def test_donation_hidden(client, org):
    assert config.load_config().get("donation_hidden") is False          # default: the donation links show
    r = client.put("/api/settings", json={"donation_hidden": True})
    assert r.status_code == 200 and r.json()["donation_hidden"] is True
    assert config.load_config()["donation_hidden"] is True               # persisted in config.json
    assert client.get("/api/settings").json()["donation_hidden"] is True
    r = client.put("/api/settings", json={"timezone": "UTC"})            # another change keeps it
    assert r.json()["donation_hidden"] is True
    assert client.put("/api/settings", json={"donation_hidden": "maybe"}).status_code == 422
    assert client.put("/api/settings", json={"donation_hidden": False}).json()["donation_hidden"] is False
    assert config.load_config()["donation_hidden"] is False


def test_result_line_hidden(client, org):
    r = client.put("/api/settings", json={"result_line_hidden": ["tokens", "cost", "cost"]})
    assert r.json()["result_line_hidden"] == ["cost", "tokens"]
    assert config.load_config()["result_line_hidden"] == ["cost", "tokens"]
    assert client.put("/api/settings", json={"result_line_hidden": ["price"]}).status_code == 422
    assert client.put("/api/settings", json={"result_line_hidden": []}).json()["result_line_hidden"] == []


def test_nav_badges_hidden(client, org):
    r = client.put("/api/settings", json={"nav_badges_hidden": ["/team", "/", "/"]})
    assert r.json()["nav_badges_hidden"] == ["/", "/team"]                  # canonical order, no duplicate
    assert config.load_config()["nav_badges_hidden"] == ["/", "/team"]
    assert client.put("/api/settings", json={"nav_badges_hidden": ["/tasks"]}).status_code == 422
    config.update_config(nav_badges_hidden="/")                              # hand-edited: nothing hidden
    assert client.get("/api/settings").json()["nav_badges_hidden"] == []


def test_put_and_validate(client, org):
    r = client.put("/api/settings", json={"timezone": "Europe/Paris", "language": "fr",
                                          "public_url": "https://ui.example.com/", "usage_widget": True,
                                          "presentation_default": True})
    assert r.status_code == 200, r.text
    s = r.json()
    assert s["timezone"] == "Europe/Paris" and s["language"] == "fr" and s["public_url"] == "https://ui.example.com"
    assert s["usage_widget"] is True and s["presentation_default"] is True
    cfg = config.load_config()
    assert cfg["timezone"] == "Europe/Paris" and cfg["port"] == 8787          # other keys untouched

    assert client.put("/api/settings", json={"timezone": "Mars/Base"}).json()["error"] == "invalid_timezone"
    # `localtime` is a link to /etc/localtime, not a zone: handed to timedatectl it breaks the server's clock
    assert client.put("/api/settings", json={"timezone": "localtime"}).json()["error"] == "invalid_timezone"
    # `Factory` is a zone for Python but not for browsers (Intl.DateTimeFormat throws: the Crons page broke)
    assert client.put("/api/settings", json={"timezone": "Factory"}).json()["error"] == "invalid_timezone"
    # Chrome reports India as Asia/Calcutta, a name a system without tzdata-legacy does not ship: stored under its IANA name
    assert client.put("/api/settings", json={"timezone": "Asia/Calcutta"}).json()["timezone"] == "Asia/Kolkata"
    assert config.load_config()["timezone"] == "Asia/Kolkata"
    assert client.put("/api/settings", json={"language": "xx"}).status_code == 422
    assert client.put("/api/settings", json={"public_url": "ftp://x"}).json()["error"] == "invalid_url"
    assert client.put("/api/settings", json={"files_root": "/does/not/exist"}).json()["error"] == "invalid_files_root"
    assert client.put("/api/settings", json={"files_root": "relative"}).status_code == 400
    assert client.put("/api/settings", json={"files_root": str(org.ws)}).json()["files_root"] == str(org.ws)
    assert client.put("/api/settings", json={"public_url": ""}).json()["public_url"] == ""
    assert client.get("/api/settings").json()["language"] == "fr"


def test_timezone_change_aligns_the_system_zone(client, monkeypatch):
    from maxxing import crons
    seen = []
    monkeypatch.setattr(crons, "align_system_timezone", lambda tz: seen.append(tz) or True)
    client.put("/api/settings", json={"language": "fr"})
    client.put("/api/settings", json={"timezone": "Europe/Paris"})
    assert seen == ["Europe/Paris"]


def test_kept_server_clock_is_never_switched(client, monkeypatch):
    from maxxing import config, crons
    config.update_config(system_clock="keep")
    seen, synced = [], []
    monkeypatch.setattr(crons, "align_system_timezone", lambda tz: seen.append(tz) or True)
    monkeypatch.setattr(crons, "sync_crontab", lambda *a: synced.append(1) or "")
    client.put("/api/settings", json={"timezone": "Europe/Paris"})
    assert seen == [] and synced == [1]


def test_unchanged_settings_sent_back_are_not_checked_again(client, org, monkeypatch, tmp_path):
    """The UI sends the whole Settings on each toggle: a files_root gone since must not refuse an unrelated switch."""
    from maxxing import crons
    root = tmp_path / "root"
    root.mkdir()
    client.put("/api/settings", json={"files_root": str(root), "timezone": "Europe/Paris"})
    synced = []
    monkeypatch.setattr(crons, "align_system_timezone", lambda tz: synced.append(tz) or True)
    monkeypatch.setattr(crons, "sync_crontab", lambda *a: synced.append(1) or "")
    root.rmdir()
    r = client.put("/api/settings", json={**client.get("/api/settings").json(), "git_page": True})
    assert r.status_code == 200 and r.json()["git_page"] is True and synced == []


def test_align_system_timezone_is_skipped_in_isolation(monkeypatch):
    from maxxing import crons
    monkeypatch.setattr(crons.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(AssertionError("ran")))
    assert crons.align_system_timezone("Europe/Paris") is True          # MAXXING_SYSTEM_TZ=0 in conftest: not a failure


def test_a_system_zone_that_cannot_be_switched_keeps_the_server_clock(client, monkeypatch):
    """timedatectl failed (container without timedated): jobs would fire in the old zone while the UI shows the new."""
    from maxxing import config, crons
    synced = []
    monkeypatch.setattr(crons, "align_system_timezone", lambda tz: False)
    monkeypatch.setattr(crons, "sync_crontab", lambda *a: synced.append(1) or "")
    client.put("/api/settings", json={"timezone": "Europe/Paris"})
    assert config.load_config()["system_clock"] == "keep" and synced == [1]


def test_profile_pseudo(client):
    assert client.get("/api/settings/profile").json() == {"name": "", "color": "", "emoji": "", "photo": "", "photo_url": ""}
    r = client.put("/api/settings/profile", json={"name": "  Léa   <b>Martin</b> ", "color": "teal", "emoji": "🔥"})
    assert r.status_code == 200
    assert r.json() == {"name": "Léa bMartin/b", "color": "teal", "emoji": "🔥", "photo": "", "photo_url": ""}
    assert client.get("/api/settings/profile").json()["name"] == "Léa bMartin/b"
    assert client.put("/api/settings/profile", json={"name": "x", "color": "pink"}).status_code == 400
    assert client.put("/api/settings/profile", json={"name": "x", "emoji": "a b"}).status_code == 400
    assert client.put("/api/settings/profile", json={"name": "x" * 50}).json()["name"] == "x" * 32
    client.cookies.clear()
    assert client.get("/api/settings/profile").status_code == 401


def test_sidebar_order(client, org):
    r = client.put("/api/settings", json={"sidebar_order": ["/files", "/sessions", "/files", "/"]})
    assert r.status_code == 200 and r.json()["sidebar_order"] == ["/files", "/sessions", "/"]
    assert client.put("/api/settings", json={"sidebar_order": ["javascript:alert(1)"]}).status_code == 400
    assert client.put("/api/settings", json={"sidebar_order": ["/x"] * 41}).status_code == 400
    assert config.load_config()["sidebar_order"] == ["/files", "/sessions", "/"]
    # pinned extension pages take a place among the pages
    r = client.put("/api/settings", json={"sidebar_order": ["/x/radar", "/files", "/"]})
    assert r.status_code == 200 and r.json()["sidebar_order"] == ["/x/radar", "/files", "/"]
    assert client.put("/api/settings", json={"sidebar_order": ["/x/../etc"]}).status_code == 400


def test_a_broken_saved_sidebar_order_never_breaks_the_settings(client, org):
    # hand-edited or restored config: not a list, too long, duplicated, foreign values
    config.update_config(sidebar_order=1)
    assert client.get("/api/settings").json()["sidebar_order"] == []
    config.update_config(sidebar_order=[f"/p{i}" for i in range(60)] + ["/p1", "http://evil", 3])
    got = client.get("/api/settings").json()["sidebar_order"]
    assert got == [f"/p{i}" for i in range(40)]
    assert client.put("/api/settings", json={"sidebar_order": got}).status_code == 200


def test_apps_panel_layout(client, org):
    # groups in order; an app keeps to its section and appears once; ids and titles are checked
    layout = [{"id": "features", "title": "", "kind": "features", "items": ["/files", "/git"]},
              {"id": "g1", "title": "  Work  ", "kind": "features", "items": ["/files", "/tasks", "/x/radar"]},
              {"id": "extensions", "kind": "extensions", "items": ["/x/radar", "/x/notes"]}]
    r = client.put("/api/settings", json={"apps_layout": layout})
    assert r.status_code == 200
    assert r.json()["apps_layout"] == [
        {"id": "features", "title": "", "kind": "features", "items": ["/files", "/git"]},
        {"id": "g1", "title": "Work", "kind": "features", "items": ["/tasks"]},
        {"id": "extensions", "title": "", "kind": "extensions", "items": ["/x/radar", "/x/notes"]}]
    assert config.load_config()["apps_layout"][1]["items"] == ["/tasks"]
    bad = lambda **g: client.put("/api/settings", json={"apps_layout": [{"id": "g1", "items": [], **g}]}).status_code
    assert bad(items=["javascript:alert(1)"]) == 400
    assert bad(id="Bad Id") == 422 and bad(title="x" * 61) == 422 and bad(kind="other") == 422
    assert client.put("/api/settings", json={"apps_layout": [{"id": f"g{i}"} for i in range(31)]}).status_code == 422

    # a base group keeps to its own section whatever kind it is sent with
    r = client.put("/api/settings", json={"apps_layout": [{"id": "features", "kind": "extensions", "items": ["/x/a", "/git"]}]})
    assert r.json()["apps_layout"] == [{"id": "features", "title": "", "kind": "features", "items": ["/git"]}]


def test_a_broken_saved_apps_layout_never_breaks_the_settings(client, org):
    config.update_config(apps_layout={"no": "list"}, app_icons=["no"], sidebar_hidden="no")
    s = client.get("/api/settings").json()
    assert s["apps_layout"] == [] and s["app_icons"] == {} and s["sidebar_hidden"] == []
    config.replace_config(apps_layout=[3, {"id": "g1", "items": ["/a", "http://x"]}, {"id": "g1", "items": ["/b"]}])
    assert client.get("/api/settings").json()["apps_layout"] == [{"id": "g1", "title": "", "kind": "features", "items": ["/a"]}]


def test_sidebar_hidden(client, org):
    r = client.put("/api/settings", json={"sidebar_hidden": ["/git", "/git", "/x/radar"]})
    assert r.status_code == 200 and r.json()["sidebar_hidden"] == ["/git", "/x/radar"]
    assert client.put("/api/settings", json={"sidebar_hidden": ["/settings"]}).status_code == 400   # always reachable
    assert client.put("/api/settings", json={"sidebar_hidden": ["../x"]}).status_code == 400


def test_sidebar_added(client, org):
    r = client.put("/api/settings", json={"sidebar_added": ["/settings", "/settings"]})
    assert r.status_code == 200 and r.json()["sidebar_added"] == ["/settings"]
    assert client.put("/api/settings", json={"sidebar_added": ["/files"]}).status_code == 400   # only pages out by default
    assert client.put("/api/settings", json={"sidebar_added": []}).json()["sidebar_added"] == []


def test_app_icons(client, org):
    png = "data:image/png;base64," + "A" * 100
    r = client.put("/api/settings", json={"app_icons": {"/git": "🌿", "/files": "folder", "/x/radar": png}})
    assert r.status_code == 200 and r.json()["app_icons"] == {"/git": "🌿", "/files": "folder", "/x/radar": png}
    put = lambda v: client.put("/api/settings", json={"app_icons": {"/git": v}}).status_code
    assert put("data:image/svg+xml;base64,PHN2Zz4=") == 400        # an SVG could carry a script: never kept
    assert put("data:text/html,<script>") == 400 and put("x" * 41) == 400 and put("") == 400
    assert client.put("/api/settings", json={"app_icons": {"javascript:": "star"}}).status_code == 400
    big = {f"/p{i}": "data:image/webp;base64," + "A" * 59_000 for i in range(14)}   # over 800 kB in all
    assert client.put("/api/settings", json={"app_icons": big}).status_code == 400
    assert client.put("/api/settings", json={"app_icons": {}}).json()["app_icons"] == {}


def test_unknown_tilde_user_is_an_invalid_files_root(client, org):
    # Path.expanduser raises RuntimeError for a ~user that does not exist: a refused value, not a 500
    r = client.put("/api/settings", json={"files_root": "~nosuchuser-mx-test/files"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_files_root"


@pytest.mark.parametrize("root", ["/tmp/" + "a" * 300, "/" + "a" * 5000], ids=["long-name", "long-path"])
def test_a_files_root_too_long_is_invalid_not_a_500(client, org, root):
    # is_dir() lets ENAMETOOLONG through on Python 3.12
    r = client.put("/api/settings", json={"files_root": root})
    assert r.status_code == 400 and r.json()["error"] == "invalid_files_root"


def test_a_hand_edited_result_line_hidden_of_the_wrong_type_never_breaks_the_settings(client, org):
    for bad in (5, "cost", {"cost": 1}):
        config.update_config(result_line_hidden=bad)
        r = client.get("/api/settings")
        assert r.status_code == 200 and r.json()["result_line_hidden"] == []


def test_a_lone_surrogate_in_the_public_url_is_refused(client, org):
    """Valid JSON that config.json cannot store: invalid_url, not a 500."""
    r = client.put("/api/settings", content=b'{"public_url": "https://ui.example.com/\\ud800"}',
                   headers={"content-type": "application/json"})
    assert r.status_code == 400 and r.json()["error"] == "invalid_url", r.text


def test_a_damaged_value_shown_cleaned_does_not_block_every_other_setting(client):
    path = config.config_path()
    cfg = json.loads(path.read_text()) if path.exists() else {}
    path.write_text(json.dumps({**cfg, "memory_max_lines": 30.5, "language": "xx"}))
    shown = client.get("/api/settings").json()
    assert shown["language"] == "en" and shown["memory_max_lines"] == 30
    r = client.put("/api/settings", json={**shown, "cpu_priorities": not shown["cpu_priorities"]})
    assert r.status_code == 200, r.text
    assert config.load_config()["cpu_priorities"] is (not shown["cpu_priorities"])


def test_archive_keep_days_is_checked(client, org):
    assert client.put("/api/settings", json={"archive_keep_days": 4000}).status_code == 400
    assert client.put("/api/settings", json={"archive_keep_days": -1}).status_code == 400
    assert client.put("/api/settings", json={"archive_keep_days": 0}).json()["archive_keep_days"] == 0
    assert client.put("/api/settings", json={"archive_keep_days": 30}).json()["archive_keep_days"] == 30


def test_the_files_root_never_shows_the_state_folder(client, org):
    """The state folder holds the password hash, the cookie key and the vault: never the files root, nor a folder
    inside it."""
    state = config.STATE.resolve()
    (state / "sub").mkdir(exist_ok=True)
    for root in (str(state), str(state / "sub"), "/root/x\x00y"):
        r = client.put("/api/settings", json={"files_root": root})
        assert r.status_code == 400 and r.json()["error"] == "invalid_files_root", root
    assert Path(config.files_root()).resolve() != state
