"""Schedules of an agent changed by another session or by hand: reported on the feed with Undo (crons._note_changes);
`maxxing cron show|edit|delete`; `agents check` sees a role and schedules that disagree, and ignores known items."""
from __future__ import annotations

import json

import pytest

from test_agents import A, _create, _on
from maxxing import agent_check, agents, cli, config, crons, feed


def _job(client, schedule="30 8 * * *", prompt="NOTOOL daily"):
    r = client.post("/api/agents/acme/blog/writer/crons", json={"schedule": schedule, "prompt": prompt})
    assert r.status_code == 200, r.text
    return r.json()


def _all() -> list[dict]:
    with feed._conn() as c:           # noqa: SLF001
        rows = c.execute("SELECT * FROM events WHERE ref LIKE 'cronchange:%' ORDER BY id").fetchall()
    return [feed._row(r) for r in rows]   # noqa: SLF001


def _session(sid: str, path: str, title: str) -> None:
    config.write_json(config.state_dir("sessions") / f"{sid}.json", {"id": sid, "path": path, "title": title})


def test_the_owner_s_own_edit_is_not_reported(client, topic):
    _on(client)
    _create(client)
    j = _job(client)
    crons.update_job(j["id"], {"schedule": "30 20 * * *"})      # the server (web UI): no session
    assert _all() == []


def test_another_session_s_change_is_reported_and_undone(client, topic, monkeypatch):
    _on(client)
    _create(client)
    j = _job(client)
    sid = "11111111-2222-3333-4444-555555555555"
    _session(sid, "projects/general/topics/general", "Cleanup")
    monkeypatch.setenv(crons.SESSION_ENV, sid)
    crons.update_job(j["id"], {"schedule": "30 20 * * *", "prompt": "NOTOOL evening"})
    [ev] = _all()
    assert ev["agent"] == A and "writer" in ev["title"] and "Cleanup" in ev["body"]
    assert "schedule 30 8 * * * -> 30 20 * * *" in ev["body"] and "prompt rewritten" in ev["body"]
    monkeypatch.delenv(crons.SESSION_ENV)
    feed.act(ev["id"], "undo")
    back = crons.get_job(j["id"])
    assert back["schedule"] == "30 8 * * *" and back["prompt"] == "NOTOOL daily"
    assert feed.get(ev["id"])["resolved"] and "Undone" in feed.get(ev["id"])["resolution"]
    assert len(_all()) == 1                                         # the undo (the owner's click) is not reported


def test_undo_leaves_a_job_changed_again_since(client, topic, monkeypatch):
    _on(client)
    _create(client)
    j = _job(client)
    monkeypatch.setenv(crons.SESSION_ENV, "a1")
    crons.delete_job(j["id"])
    [ev] = _all()
    assert "removed" in ev["body"]
    monkeypatch.delenv(crons.SESSION_ENV)
    feed.act(ev["id"], "undo")
    assert crons.get_job(j["id"])["schedule"] == "30 8 * * *"      # a removed job comes back with its id
    monkeypatch.setenv(crons.SESSION_ENV, "a2")
    crons.update_job(j["id"], {"enabled": False})
    ev2 = _all()[-1]
    assert "switched off" in ev2["body"]
    monkeypatch.delenv(crons.SESSION_ENV)
    crons.update_job(j["id"], {"enabled": True, "name": "again"})  # changed again since
    feed.act(ev2["id"], "undo")
    assert crons.get_job(j["id"])["enabled"] is True
    assert "changed again since" in feed.get(ev2["id"])["resolution"]


def test_undo_keeps_the_owner_s_later_edits_of_other_settings(client, topic, monkeypatch):
    """Undo puts back only what was reported: settings the owner changed since (timeout, notify, retries...) stay."""
    _on(client)
    _create(client)
    j = _job(client)
    monkeypatch.setenv(crons.SESSION_ENV, "a1")
    crons.update_job(j["id"], {"schedule": "30 20 * * *"})
    [ev] = _all()
    monkeypatch.delenv(crons.SESSION_ENV)
    crons.update_job(j["id"], {"timeout_s": 3600, "notify": "always", "retries": 3})   # the owner, later
    feed.act(ev["id"], "undo")
    back = crons.get_job(j["id"])
    assert back["schedule"] == "30 8 * * *"
    assert (back["timeout_s"], back["notify"], back["retries"]) == (3600, "always", 3)


def test_the_agent_s_own_run_is_not_reported(client, topic, monkeypatch):
    _on(client)
    _create(client)
    j = _job(client)
    _session("own", A, "Writer run")
    monkeypatch.setenv(crons.SESSION_ENV, "own")
    crons.update_job(j["id"], {"prompt": "NOTOOL shorter"})
    assert _all() == []


def test_a_hand_edit_of_jobs_json_is_reported(client, topic):
    _on(client)
    _create(client)
    j = _job(client)
    p = crons.jobs_path()
    d = json.loads(p.read_text())
    d["jobs"] = [x for x in d["jobs"] if x["id"] != j["id"]]
    p.write_text(json.dumps(d))
    crons.tick()                                                     # the server notices it
    [ev] = _all()
    assert "hand edit" in ev["body"] and "removed" in ev["body"]
    feed.act(ev["id"], "undo")
    assert crons.get_job(j["id"]) is not None


def test_other_topics_jobs_are_not_reported(client, topic, monkeypatch):
    monkeypatch.setenv(crons.SESSION_ENV, "x")
    j = crons.create_job({"name": "T", "schedule": "@hourly", "kind": "claude", "topic_path": "projects/acme/topics/blog",
                          "prompt": "NOTOOL x"})
    crons.update_job(j["id"], {"schedule": "@daily"})
    assert _all() == []


# ---- maxxing cron show | edit | delete -----------------------------------------------------------------
def test_cron_edit_changes_only_the_given_fields(client, topic, capsys):
    j = crons.create_job({"name": "T", "schedule": "@hourly", "command": "true"})
    assert cli.main(["cron", "show", j["id"]]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["command"] == "true"
    crons.update_job(j["id"], {"name": "Renamed elsewhere"})        # another edit in between
    assert cli.main(["cron", "edit", j["id"], "--schedule", "5 * * * *", "--off"]) == 0
    now = crons.get_job(j["id"])
    assert now["name"] == "Renamed elsewhere" and now["schedule"] == "5 * * * *" and now["enabled"] is False
    assert cli.main(["cron", "edit", j["id"], "--name", "x", "--if-updated", str(shown["updated"])]) == 3
    assert crons.get_job(j["id"])["name"] == "Renamed elsewhere"
    assert cli.main(["cron", "edit", j["id"], "--schedule", "nope"]) == 2
    assert cli.main(["cron", "edit", j["id"]]) == 2
    k = crons.create_job({"name": "K", "schedule": "@daily", "command": "true"})
    assert cli.main(["cron", "delete", j["id"], k["id"]]) == 0
    assert crons.get_job(j["id"]) is None and crons.get_job(k["id"]) is None
    assert {d["job"]["id"] for d in crons.deleted_jobs()} >= {j["id"], k["id"]}
    assert cli.main(["cron", "delete", "c_nope00"]) == 2


# ---- agents check: role vs schedules, ignored items ----------------------------------------------------
def _role(text: str) -> None:
    (agents.folder(A) / "CLAUDE.md").write_text(text)


def _codes(r: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for x in r["items"]:
        out.setdefault(x["code"], []).append(x)
    return out


def test_check_sees_a_role_and_schedules_that_disagree(client, topic):
    _on(client)
    _create(client)
    _job(client, "30 8 * * *")
    _job(client, "30 20 * * *")
    _role("Passage du matin à 8 h 30, passage du soir (20 h 30).\nRelecture 1 h 30 après la pose.\n"
          "Le compteur démarre le 03/12 à 15 h 30.\n")
    assert "schedule_mismatch" not in _codes(agent_check.check(A))
    _role("Passage horaire : étapes 1 et 4.\nThe evening run at 21:00 checks the ads.\n")
    got = {x["subject"] for x in _codes(agent_check.check(A))["schedule_mismatch"]}
    assert got == {"hourly", "21:00"}


def test_check_ignores_known_items(client, topic, capsys):
    _on(client)
    _create(client)
    _job(client, "0 9 * * *")
    _role("Read /srv/mx-gone-for-good/data.csv and /srv/mx-other-gone/x then run at 21:00.\n" + "x" * 12_500)
    c = _codes(agent_check.check(A))
    assert {x["subject"] for x in c["path_missing"]} == {"/srv/mx-gone-for-good/data.csv", "/srv/mx-other-gone/x"} \
        or "path_missing" in c
    assert cli.main(["agents", "check", A, "--ignore", "role_long", "--ignore", "schedule_mismatch:21:00"]) == 1
    r = agent_check.check(A)
    c = _codes(r)
    assert "role_long" not in c and "schedule_mismatch" not in c
    assert "2 items ignored" in c["ignored"][0]["text"]
    assert cli.main(["agents", "check", A, "--unignore", "role_long"]) == 1
    assert "role_long" in _codes(agent_check.check(A))
    assert agent_check.ignored(A) == ["schedule_mismatch:21:00"]


def _racing_get(monkeypatch):
    real = crons.get_job

    def racing(cid):                     # another session removes it between the check and the write
        j = real(cid)
        crons.delete_job(cid)
        return j
    monkeypatch.setattr(crons, "get_job", racing)


def test_cron_edit_of_a_job_removed_meanwhile_fails(client, topic, capsys, monkeypatch):
    _on(client)
    _create(client)
    j = _job(client)
    _racing_get(monkeypatch)
    assert cli.main(["agents", "cron", "writer", "--job", j["id"], "--schedule", "0 10 * * *"]) != 0
    assert "no longer exists" in capsys.readouterr().err


def test_cron_remove_of_a_job_removed_meanwhile_fails(client, topic, capsys, monkeypatch):
    _on(client)
    _create(client)
    j = _job(client)
    _racing_get(monkeypatch)
    assert cli.main(["agents", "cron", "writer", "--job", j["id"], "--remove"]) != 0
    assert "no longer exists" in capsys.readouterr().err


@pytest.mark.parametrize("role,schedule", [
    ("Runs at 6:30 PM every day.", "30 18 * * *"),
    ("The daily run at 7:00pm sends the digest.", "0 19 * * *"),
    ("The run at 12:15 a.m. cleans up.", "15 0 * * *"),
    ("Passage à 9 h 15 chaque matin.", "15 9 * * *"),
])
def test_check_reads_am_pm_times(role, schedule):
    assert agent_check._mismatch(role, [{"id": "c1", "schedule": schedule, "enabled": True}]) == []


def test_check_sees_an_am_pm_time_no_schedule_has():
    [x] = agent_check._mismatch("Runs at 6:30 PM every day.", [{"id": "c1", "schedule": "30 6 * * *"}])
    assert x["subject"] == "18:30"


def test_ignore_list_shows_what_is_kept_and_unignore_trims(client, topic):
    _on(client)
    _create(client)
    now = agent_check.set_ignored(A, [f"code{i}" for i in range(120)])
    assert now == agent_check.ignored(A) and len(now) == 100
    agent_check.set_ignored(A, [], [f"code{i}" for i in range(100)])
    agent_check.set_ignored(A, ["schedule_mismatch:09:00"])
    assert agent_check.set_ignored(A, [], [" schedule_mismatch:09:00 "]) == []
