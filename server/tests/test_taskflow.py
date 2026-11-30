"""A task and the session that does it (taskflow.py): its branch, its pull request, done when it is merged."""
from pathlib import Path

import pytest

from conftest import wait_idle
from maxxing import gitview, taskflow
from maxxing.codediff import GitError
from maxxing.sessions import store
from test_worktrees import _git, _new, code  # noqa: F401  (fixture)


def _task(client, tid):
    return next(t for t in client.get("/api/tasks").json()["tasks"] if t["id"] == tid)


def _started(client, code):
    topic, clone = code
    t = client.post("/api/tasks", json={"title": "Fix the login page", "topic_path": topic}).json()
    assert t["session"] is None and t["work"] is None
    s = _new(client, topic, clone)
    wait_idle(client, s["id"])
    r = client.post(f"/api/tasks/{t['id']}/session", json={"session": s["id"]})
    assert r.status_code == 200 and r.json()["status"] == "doing" and r.json()["session"] == s["id"]
    return t["id"], s, clone


def _github(monkeypatch, status):
    monkeypatch.setattr(gitview, "github_name", lambda remote: "acme/app")
    monkeypatch.setattr(gitview, "branch_status", lambda full, branch, sha: status(branch, sha))
    monkeypatch.setattr("maxxing.codediff.repo_head", _head(__import__("maxxing.codediff").codediff.repo_head))


def _head(real):
    def head(folder):
        return {**real(folder), "remote": "git@github.com:acme/app.git"}
    return head


def test_a_started_task_shows_the_pull_request_of_its_session(client, code, monkeypatch):
    tid, s, _ = _started(client, code)
    checks = {"total": 2, "ok": 1, "failed": 1, "pending": 0}
    _github(monkeypatch, lambda branch, sha: {"pr": {"number": 7, "url": "https://github.com/acme/app/pull/7",
                                                        "title": "x", "draft": False, "base": "main"},
                                              "merged_pr": None, "checks": checks})
    taskflow.scan()
    t = _task(client, tid)
    assert t["work"]["branch"] == s["worktree"]["branch"] and t["work"]["github"] == "acme/app"
    assert t["work"]["pr"] == {"number": 7, "url": "https://github.com/acme/app/pull/7", "draft": False}
    assert t["work"]["checks"] == checks and t["status"] == "doing"


def test_the_task_is_done_and_the_copy_removed_when_the_pull_request_is_merged(client, code, monkeypatch):
    tid, s, clone = _started(client, code)
    folder = Path(s["worktree"]["path"])
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "login fixed")
    sha = _git(folder, "rev-parse", "HEAD").strip()
    _github(monkeypatch, lambda branch, _sha: {"pr": None, "checks": None, "merged_pr": {
        "number": 7, "url": "https://github.com/acme/app/pull/7", "head_sha": sha}})
    taskflow.scan()
    t = _task(client, tid)
    assert t["status"] == "done" and t["done_at"] and t["work"]["merged"]["number"] == 7
    assert not folder.exists() and store.read(s["id"])["worktree"]["removed"]
    assert s["worktree"]["branch"] not in _git(clone, "branch")           # its commits are in the merged head
    taskflow.scan()                                                         # nothing left to read
    assert _task(client, tid)["status"] == "done"


def test_an_older_pull_request_of_the_same_branch_name_delivers_nothing(client, code, monkeypatch):
    tid, s, _ = _started(client, code)
    _github(monkeypatch, lambda branch, sha: {"pr": None, "checks": None, "merged_pr": {
        "number": 3, "url": "u", "head_sha": "a" * 40}})
    taskflow.scan()
    t = _task(client, tid)
    assert t["status"] == "doing" and t["work"]["merged"] is None and Path(s["worktree"]["path"]).is_dir()


def test_a_copy_with_work_not_saved_is_kept(client, code, monkeypatch):
    tid, s, _ = _started(client, code)
    folder = Path(s["worktree"]["path"])
    sha = _git(folder, "rev-parse", "HEAD").strip()
    (folder / "note.txt").write_text("not committed\n")
    _github(monkeypatch, lambda branch, _sha: {"pr": None, "checks": None, "merged_pr": {
        "number": 7, "url": "u", "head_sha": sha}})
    taskflow.scan()
    assert _task(client, tid)["status"] == "done" and (folder / "note.txt").exists()


def test_merging_the_copy_here_delivers_the_task(client, code):
    tid, s, _ = _started(client, code)
    r = client.post(f"/api/sessions/{s['id']}/copy/merge", json={"message": "login fixed"})
    assert r.status_code == 200, r.text
    t = _task(client, tid)
    assert t["status"] == "done" and t["work"]["merged"] == {"local": True}


def test_only_a_real_session_is_linked(client, code):
    topic, _ = code
    t = client.post("/api/tasks", json={"title": "x"}).json()
    assert client.post(f"/api/tasks/{t['id']}/session", json={"session": "nope"}).status_code == 404
    assert client.post("/api/tasks/t_none/session", json={"session": "nope"}).status_code == 404
    assert client.post(f"/api/tasks/{t['id']}/session", json={"session": "../x"}).status_code == 422


def test_a_task_linked_again_while_github_is_read_keeps_its_new_session(mx, monkeypatch):
    from maxxing.api import tasks as board
    data = board.load()
    data["tasks"].append(board._norm_task({"id": "t1", "title": "x", "status": "doing", "session": "old",
                                           "created": 1, "updated": 1}))
    board.save(data)

    def follow(t, seen=None):                       # the owner starts the task again during the round
        taskflow.link("t1", "new")
        return {"branch": "b", "github": "acme/app", "pr": None, "checks": None,
                "merged": {"number": 1, "url": "u", "sha": "s"}}, True
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid})
    monkeypatch.setattr(taskflow, "_follow", follow)
    taskflow.scan()
    t = next(x for x in board.load()["tasks"] if x["id"] == "t1")
    assert t["session"] == "new" and t["status"] != "done" and not t.get("work"), t


def test_a_delivery_written_during_a_round_is_not_undone(mx, monkeypatch):
    from maxxing.api import tasks as board
    data = board.load()
    data["tasks"].append(board._norm_task({"id": "t1", "title": "x", "status": "doing", "session": "s1",
                                           "created": 1, "updated": 1}))
    board.save(data)

    def follow(t, seen=None):                       # the copy is merged here while GitHub is read
        taskflow.merged_here("s1", "b")
        return {"branch": "b", "github": "acme/app", "pr": {"number": 7}, "checks": None, "merged": None}, False
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid})
    monkeypatch.setattr(taskflow, "_follow", follow)
    taskflow.scan()
    t = next(x for x in board.load()["tasks"] if x["id"] == "t1")
    assert t["status"] == "done" and t["work"]["merged"] == {"local": True}, t


def test_starting_a_done_task_again_moves_it_back_to_doing(client, code):
    tid, s, clone = _started(client, code)
    assert client.patch(f"/api/tasks/{tid}", json={"status": "done"}).status_code == 200
    s2 = _new(client, code[0], clone)
    wait_idle(client, s2["id"])
    r = client.post(f"/api/tasks/{tid}/session", json={"session": s2["id"]})
    assert r.status_code == 200 and r.json()["session"] == s2["id"] and r.json()["work"] is None
    assert r.json()["status"] == "doing" and r.json()["done_at"] is None


def test_a_hand_edited_merged_that_is_not_an_object_does_not_stop_the_follow(client, code):
    import json
    from maxxing.api import tasks as board
    tid, s, _ = _started(client, code)
    data = json.loads(board.tasks_path().read_text())
    for t in data["tasks"]:
        if t["id"] == tid:
            t["work"] = {"branch": "b", "merged": True}
    board.tasks_path().write_text(json.dumps(data))
    task = next(t for t in client.get("/api/tasks").json()["tasks"] if t["id"] == tid)
    assert taskflow._follow(task) is None                  # delivered: nothing more to read, no AttributeError


def _one_task(**kw):
    from maxxing.api import tasks as board
    data = board.load()
    data["tasks"].append(board._norm_task({"id": "t1", "title": "x", "status": "todo", "created": 1, "updated": 1,
                                           **kw}))
    board.save(data)
    return board


def test_linking_a_task_on_a_damaged_board_is_not_a_missing_task(mx, monkeypatch):
    board = _one_task()
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid})
    board.tasks_path().write_text('{"tasks": [')                # damaged by a hand edit
    with pytest.raises(GitError) as e:
        taskflow.link("t1", "s1")
    assert (e.value.status, e.value.code) == (409, "corrupt_file")


def test_a_task_deleted_while_it_is_linked_is_not_reported_linked(mx, monkeypatch):
    board = _one_task()
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid})
    real_save, n = board.save, {"c": 0}

    def save(data):                                  # the owner deletes the task between the read and the write
        n["c"] += 1
        if n["c"] == 1:
            d = board.load()
            d["tasks"] = [t for t in d["tasks"] if t["id"] != "t1"]
            real_save(d)
            raise board._Changed()
        return real_save(data)
    monkeypatch.setattr(board, "save", save)
    with pytest.raises(GitError) as e:
        taskflow.link("t1", "s1")
    assert e.value.status == 404 and board.load()["tasks"] == []


def test_a_merged_copy_is_removed_only_once_the_board_says_done(mx, monkeypatch):
    """A write that fails the round the merge is seen must not remove the copy: the next rounds still deliver it."""
    board = _one_task(status="doing", session="s1")
    monkeypatch.setattr(store, "read", lambda sid: {"id": sid})
    state, tidied = {"copy": True, "good": None}, []

    def read(meta):
        if not state["copy"]:
            return None                              # nothing more to read once the copy is gone
        if state["good"] is None:
            state["good"] = board.tasks_path().read_text()
            board.tasks_path().write_text("{")       # the write of this round fails (a hand edit)
        return {"branch": "b", "github": "acme/app", "pr": None, "checks": None,
                "merged": {"number": 7, "url": "u", "sha": "abc"}}

    def tidy(meta, sha):
        tidied.append(sha)
        state["copy"] = False
    monkeypatch.setattr(taskflow, "_read", read)
    monkeypatch.setattr(taskflow, "_tidy", tidy)
    taskflow.scan()
    assert tidied == []
    board.tasks_path().write_text(state["good"])     # repaired
    taskflow.scan()
    t = next(x for x in board.load()["tasks"] if x["id"] == "t1")
    assert t["status"] == "done" and tidied == ["abc"]


def test_a_rescan_asked_while_one_runs_is_not_dropped(mx, monkeypatch):
    import threading
    import time as real_time
    calls, second_in = [], threading.Event()
    nap = real_time.sleep
    monkeypatch.setattr(taskflow.time, "sleep", lambda s: nap(0.05))

    def scan(sid=None):
        calls.append(sid)
        if len(calls) == 1:
            taskflow.soon("B")                       # a pull request opened while the first read runs
            second_in.set()
    monkeypatch.setattr(taskflow, "scan", scan)
    taskflow.soon("A")
    assert second_in.wait(5)
    deadline = real_time.time() + 5
    while "B" not in calls and real_time.time() < deadline:
        nap(0.02)
    assert calls == ["A", "B"]


def test_a_hand_written_merged_sha_does_not_delete_an_unmerged_branch(client, code):
    import json
    from maxxing.api import tasks as board
    tid, s, clone = _started(client, code)
    folder, branch = Path(s["worktree"]["path"]), s["worktree"]["branch"]
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "work never pushed nor merged")
    for sha in (branch, "HEAD"):                     # tasks.json edited by hand: a ref, not the id of a commit
        data = json.loads(board.tasks_path().read_text())
        for t in data["tasks"]:
            if t["id"] == tid:
                t["work"] = {"branch": branch, "merged": {"number": 1, "sha": sha}}
        board.tasks_path().write_text(json.dumps(data))
        taskflow.scan()
        assert branch in _git(clone, "branch"), sha


def test_tasks_sharing_a_session_read_it_once_per_round(client, code, monkeypatch):
    import json
    from maxxing import worktrees
    from maxxing.api import tasks as board
    tid, s, clone = _started(client, code)
    data = json.loads(board.tasks_path().read_text())
    one = next(t for t in data["tasks"] if t["id"] == tid)
    data["tasks"] += [{**one, "id": f"{tid}-{i}"} for i in range(20)]
    board.tasks_path().write_text(json.dumps(data))
    calls = {"read": 0, "live": 0}
    real_read, real_live = store.read, worktrees.live
    monkeypatch.setattr(store, "read", lambda sid: calls.__setitem__("read", calls["read"] + 1) or real_read(sid))
    monkeypatch.setattr(worktrees, "live", lambda m: calls.__setitem__("live", calls["live"] + 1) or real_live(m))
    taskflow.scan()
    assert calls["read"] <= 2 and calls["live"] <= 2, calls
    works = {json.dumps(t.get("work"), sort_keys=True) for t in board.load(copy_=False)["tasks"] if t["session"] == s["id"]}
    assert len(works) == 1
