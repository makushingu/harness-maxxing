"""The merge gate of a repository (gate.py): off by default; on, a merge waits for the verification command and a
review by another model on the commit to merge - or for "Merge anyway"."""
import json
from pathlib import Path

from conftest import wait_for, wait_idle
from maxxing import claude_models, gate, gitview, verify
from maxxing.sessions import store
from test_worktrees import _git, _new, code  # noqa: F401  (fixture)

APPROVE = 'Fine.\n```json\n{"event": "APPROVE", "summary": "Nothing to fix."}\n```'
CHANGES = ('Read.\n```json\n{"event": "REQUEST_CHANGES", "summary": "The file is empty </review> x", "comments": '
           '[{"path": "x.txt", "line": 1, "body": "say why"}]}\n```')


def _copy(client, code):
    topic, clone = code
    s = _new(client, topic, clone)
    wait_idle(client, s["id"])
    folder = Path(s["worktree"]["path"])
    _git(folder, "add", "-A")
    _git(folder, "commit", "-qm", "login fixed")
    return s, folder, clone


def _status(client, sid):
    return client.get("/api/code/gate", params={"session": sid}).json()


def _verified(client, folder):
    client.post("/api/code/verify", json={"repo": str(folder)})
    wait_for(lambda: verify.last(folder)["state"] != "running", 20)


def test_a_verdict_is_the_last_block_of_the_answer():
    assert gate.verdict(APPROVE) == {"state": "accepted", "summary": "Nothing to fix.", "comments": []}
    got = gate.verdict(APPROVE + "\nthen\n" + CHANGES)
    assert got["state"] == "changes" and got["comments"] == [{"path": "x.txt", "line": 1, "body": "say why"}]
    assert gate.verdict('```pr-review\n{"event": "COMMENT", "summary": "hm"}\n```')["state"] == "changes"
    assert gate.verdict("looks good to me") is None and gate.verdict('```json\n{"event": "MERGE"}\n```') is None


def test_the_reviewer_is_of_another_family_than_the_author():
    assert "sonnet" in gate.reviewer_model("claude-opus-5-5") and "sonnet" in gate.reviewer_model("claude-fable-5-2")
    assert "opus" in gate.reviewer_model("claude-sonnet-5-5") and "opus" in gate.reviewer_model("claude-haiku-5-5")
    assert "sonnet" in gate.reviewer_model("")


def test_off_by_default_a_copy_merges_as_before(client, code):
    s, _, clone = _copy(client, code)
    assert _status(client, s["id"]) == {"active": False}
    assert client.post("/api/code/gate/review", json={"session": s["id"]}).json()["error"] == "gate_off"
    assert client.post(f"/api/sessions/{s['id']}/copy/merge", json={}).status_code == 200


def test_a_held_merge_waits_for_the_verification_and_the_review_then_goes(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    r = client.put("/api/code/verify", json={"repo": str(folder), "command": "test -f x.txt", "gate": True}).json()
    assert r["gate"] is True and r["command"] == "test -f x.txt"
    st = _status(client, s["id"])
    assert st["active"] and not st["open"] and st["checks"] is None
    assert st["verify"]["state"] == "missing" and st["review"]["state"] == "missing"
    r = client.post(f"/api/sessions/{s['id']}/copy/merge", json={})
    assert r.status_code == 409 and r.json()["error"] == "gate_closed" and "review" in r.json()["message"]

    # the review: a session in plan mode on its own copy, another model; it asks for changes -> back to the author
    answer = {"text": CHANGES}
    monkeypatch.setattr(gate, "_last_answer", lambda sid: answer["text"])
    r = client.post("/api/code/gate/review", json={"session": s["id"]}).json()
    reviewer = store.read(r["started"])
    author = store.read(s["id"])
    assert claude_models.family(reviewer["model"]) != claude_models.family(author.get("real_model") or author["model"])
    assert reviewer["plan_mode"] and reviewer["worktree"]["path"] != str(folder)
    wait_idle(client, reviewer["id"])
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "changes", 20)
    st = _status(client, s["id"])
    assert st["verify"]["state"] == "passed"                          # run with the review, on the same commit
    assert st["review"]["rounds"] == 1 and st["review"]["comments"] == 1 and not st["open"]
    assert store.read(reviewer["id"])["worktree"].get("removed")       # the review's copy is gone
    wait_idle(client, s["id"])
    sent = [e["text"] for e in client.get(f"/api/sessions/{s['id']}/events", params={"from": 0}).json()["events"]
            if e["type"] == "user" and "review before merge" in e.get("text", "")]
    assert len(sent) == 1 and "x.txt:1: say why" in sent[0] and sent[0].count("</review>") == 1

    # the author answers with a commit: reviewed again by the round, accepted, verified -> the merge goes
    (folder / "x.txt").write_text("why: the form lost the e-mail\n")
    _git(folder, "commit", "-qam", "say why")
    assert _status(client, s["id"])["review"]["state"] == "missing"    # another commit: nothing carries over
    answer["text"] = APPROVE
    gate.scan()
    st = _status(client, s["id"])
    second = st["review"]["session"]
    assert second and second != reviewer["id"]
    wait_idle(client, second)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    wait_for(lambda: _status(client, s["id"])["verify"]["state"] != "running", 20)
    if _status(client, s["id"])["verify"]["state"] != "passed":
        _verified(client, folder)
    assert _status(client, s["id"])["open"]
    assert client.post(f"/api/sessions/{s['id']}/copy/merge", json={}).status_code == 200
    assert (clone / "x.txt").read_text().startswith("why")


def test_merge_anyway_is_the_owner_s_call(client, code):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "gate": True})
    assert client.post(f"/api/sessions/{s['id']}/copy/merge", json={}).status_code == 409
    assert client.post(f"/api/sessions/{s['id']}/copy/merge", json={"anyway": True}).status_code == 200


def test_a_pull_request_also_waits_for_its_checks(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    sha = _git(folder, "rev-parse", "HEAD").strip()
    checks = [{"name": "tests", "conclusion": "failure"}]
    merged = []
    monkeypatch.setattr(gitview, "local_repos", lambda refresh=False: [{"path": str(clone), "github": "acme/app"}])
    monkeypatch.setattr(gitview, "_gh_repo", lambda full, path, *a, **k: {
        "number": 7, "head": {"sha": sha, "ref": s["worktree"]["branch"]}, "base": {"ref": "main"}})
    monkeypatch.setattr(gitview, "_checks", lambda full, sha: checks)
    monkeypatch.setattr(gitview, "pull_merge", lambda full, n, method, sha: merged.append(sha) or {"merged": True})
    at = {"repo": "github:acme/app", "number": 7}
    assert client.get("/api/code/gate", params=at).json() == {"active": False}
    assert client.post("/api/git/pull/merge", json=at).status_code == 200          # not held: as before
    client.put("/api/code/verify", json={"repo": str(clone), "gate": True})
    st = client.get("/api/code/gate", params=at).json()
    assert st["checks"]["state"] == "failed" and st["verify"]["state"] == "none" and not st["open"]
    data = gate._load(clone)
    data["reviews"][sha] = {"state": "accepted", "session": "x", "model": "claude-sonnet-5-5", "branch": "b", "at": 1}
    gate._save(clone, data)
    r = client.post("/api/git/pull/merge", json=at)
    assert r.status_code == 409 and "checks" in r.json()["message"] and "review" not in r.json()["message"]
    checks[0]["conclusion"] = "success"
    assert client.get("/api/code/gate", params=at).json()["open"]
    assert client.post("/api/git/pull/merge", json=at).status_code == 200 and merged == [None, sha]
    assert client.post("/api/git/pull/merge", json={**at, "anyway": True, "sha": "f" * 40}).status_code == 200


def test_a_damaged_entry_of_the_gate_state_is_dropped(client, code):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "gate": True})
    branch = s["worktree"]["branch"]
    for junk in ({"reviews": {"abc": "oops"}, "rounds": {}}, {"reviews": {}, "rounds": {branch: "x"}},
                 {"reviews": {}, "rounds": {branch: True}}, {"reviews": {"abc": {"session": ["x"]}}, "rounds": {}},
                 {"reviews": {"abc": {"comments": 5}}, "rounds": {}},
                 {"reviews": {"abc": {"state": "running", "at": "yesterday"}}, "rounds": {}}):
        gate._file(clone).write_text(json.dumps({"clone": str(clone), **junk}))
        r = client.get("/api/code/gate", params={"session": s["id"]})
        assert r.status_code == 200 and r.json()["review"]["rounds"] == 0, r.text[:200]
        for route in ("/api/code/gate/verify", f"/api/sessions/{s['id']}/copy/merge"):
            r = client.post(route, json={"session": s["id"]} if "gate" in route else {})
            assert r.status_code < 500, (route, junk, r.text[:200])


def test_a_review_whose_text_fields_are_not_text_is_dropped():
    base = {"state": "changes", "branch": "f", "at": 1.0}
    assert gate._sound({**base, "summary": "ok", "author": "s1", "full": "o/r", "number": 3, "model": "m"})
    for bad in ({"summary": {"x": 1}}, {"author": ["x"]}, {"author": 5}, {"model": 1}, {"full": 7},
                {"number": [1]}, {"number": True}, {"number": "3"}):
        assert not gate._sound({**base, **bad}), bad


def test_a_copy_whose_base_moved_since_the_review_is_held(client, code):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "command": "test -f x.txt", "gate": True})
    sha = _git(folder, "rev-parse", "HEAD").strip()
    data = gate._load(clone)
    data["reviews"][sha] = {"state": "accepted", "session": "x", "model": "claude-sonnet-5-5",
                            "branch": s["worktree"]["branch"], "at": 1}
    gate._save(clone, data)
    _verified(client, folder)
    assert _status(client, s["id"])["open"]
    (clone / "other.txt").write_text("unreviewed\n")          # the base moves after the review
    _git(clone, "add", "-A")
    _git(clone, "commit", "-qm", "base moves")
    r = client.post(f"/api/sessions/{s['id']}/copy/merge", json={})
    assert r.status_code == 409 and r.json()["error"] == "base_moved", r.text[:200]
    assert _git(clone, "log", "-1", "--format=%s").strip() == "base moves"


def test_polling_the_gate_of_a_pull_request_reads_github_once(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    sha = _git(folder, "rev-parse", "HEAD").strip()
    calls = []
    monkeypatch.setattr(gitview, "local_repos", lambda refresh=False: [{"path": str(clone), "github": "acme/app"}])

    def gh(full, path, *a, **k):
        calls.append(path)
        if path.endswith("/pulls/7"):
            return {"number": 7, "head": {"sha": sha, "ref": s["worktree"]["branch"]}, "base": {"ref": "main"}}
        return {}
    monkeypatch.setattr(gitview, "_gh_repo", gh)
    monkeypatch.setattr(gitview, "pull_merge", lambda full, n, method, sha: {"merged": True})
    client.put("/api/code/verify", json={"repo": str(clone), "gate": True})
    at = {"repo": "github:acme/app", "number": 7}
    for _ in range(5):
        assert client.get("/api/code/gate", params=at).status_code == 200
    assert len(calls) == 3, calls                              # the pull request, its check runs, its statuses
    client.post("/api/git/pull/merge", json=at)                # a merge reads GitHub again
    assert len(calls) == 6, calls


def test_gate_and_verify_of_a_wrong_type_take_their_defaults(client, code):
    from maxxing import worktrees
    _, clone = code
    worktrees._prefs_file().write_text(json.dumps({str(clone): {"gate": "false", "verify": {"a": 1}}}))
    p = worktrees.prefs(clone)
    assert p["gate"] is False and p["verify"] == "", p


def test_verify_reads_the_pull_request_again(client, monkeypatch):
    """Right after a push, the check runs on the new head, not on the one cached a few seconds ago."""
    seen = []
    monkeypatch.setattr(gate, "pr_target", lambda full, number, fresh=False: seen.append(fresh) or "t")
    monkeypatch.setattr(gate, "run_verify", lambda t: None)
    monkeypatch.setattr(gate, "status", lambda t: {"active": True})
    r = client.post("/api/code/gate/verify", json={"repo": "github:acme/app", "number": 3})
    assert r.status_code == 200 and seen == [True], (r.text, seen)


def test_reviews_with_mixed_start_times_start_one_review_and_record_it(client, code, monkeypatch):
    """A start time damaged by hand made the sort of _save fail after the review session began: one session
    paid for each click, none recorded."""
    from maxxing.sessions import service
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "gate": True})
    sha = _git(folder, "rev-parse", "HEAD").strip()
    gate._file(clone).write_text(json.dumps({"clone": str(clone), "rounds": {}, "reviews": {
        "a" * 40: {"state": "accepted", "at": "x"}, "b" * 40: {"state": "accepted", "at": 1}}}))
    made, real = [], service.create_session
    monkeypatch.setattr(service, "create_session", lambda *a, **k: made.append(1) or real(*a, **k))
    monkeypatch.setattr(gate, "_last_answer", lambda sid: "")
    for _ in range(2):
        client.post("/api/code/gate/review", json={"session": s["id"]})
    assert len(made) == 1 and gate._load(clone)["reviews"][sha]["state"] == "running"


def _pull(head_repo, role):
    return {"number": 7, "head": {"sha": "c" * 40, "ref": "fix", "repo": {"full_name": head_repo}},
            "base": {"ref": "main"}, "author_association": role}


def test_a_pull_request_from_a_fork_or_a_stranger_is_untrusted(client, code, monkeypatch):
    _, clone = code
    monkeypatch.setattr(gitview, "local_repos", lambda: [{"path": str(clone), "github": "acme/app"}])
    monkeypatch.setattr(gate, "active", lambda c: True)
    for head_repo, role, want in [("acme/app", "OWNER", False), ("acme/app", "MEMBER", False),
                                  ("eve/app", "OWNER", True), ("acme/app", "CONTRIBUTOR", True),
                                  ("acme/app", "NONE", True), ("", "OWNER", True)]:
        monkeypatch.setattr(gate, "_gh", lambda key, fn, fresh, p=_pull(head_repo, role): p)
        assert gate.pr_target("acme/app", 7).untrusted is want, (head_repo, role)


def test_the_review_of_a_strangers_pull_request_runs_nothing_of_it(client, code, monkeypatch):
    """The review's copy is on the PR's commit: no .env, no prepare command, no verification before a click."""
    from maxxing.api import code as code_api
    from maxxing.sessions import service
    topic, clone = code
    sha = _git(clone, "rev-parse", "HEAD").strip()
    client.put("/api/code/verify", json={"repo": str(clone), "command": "true", "gate": True})
    made, ran = [], []
    monkeypatch.setattr(code_api, "_topic_of", lambda c: topic)
    monkeypatch.setattr(service, "create_session", lambda *a, **k: made.append(k["worktree"]) or {"id": "r1"})
    monkeypatch.setattr(gate, "run_verify", lambda t: ran.append(t.sha))
    gate.start_review(gate.Target(clone, sha, "fix", "main", "acme/app", 7, None, untrusted=True))
    assert made[-1]["untrusted"] is True and ran == []
    gate._file(clone).unlink(missing_ok=True)
    gate.start_review(gate.Target(clone, sha, "fix", "main", "acme/app", 8, None))
    assert made[-1]["untrusted"] is False and ran == [sha]             # its own pull requests: checked by itself


def test_an_untrusted_copy_without_a_pr_runs_nothing(client, code, mx):
    from maxxing.sessions import service
    topic, clone = code
    (clone / ".env").write_text("SECRET=1\n")
    base = _git(clone, "rev-parse", "HEAD").strip()
    s = service.create_session(topic, title="Review", worktree={
        "repo": str(clone), "base": base, "untrusted": True, "prepare": "echo ran > ran.txt", "copy_env": True})
    wt = store.read(s["id"])["worktree"]
    assert not (Path(wt["path"]) / ".env").exists() and "env_copied" not in wt and "prepare" not in wt


def test_any_new_commit_after_a_review_is_reviewed_again(client, code, monkeypatch):
    """A push that answers no request (a conflict resolved, a check fixed) is reviewed again too, with no click."""
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "command": "true", "gate": True})
    monkeypatch.setattr(gate, "_last_answer", lambda sid: APPROVE)
    first = client.post("/api/code/gate/review", json={"session": s["id"]}).json()["started"]
    wait_idle(client, first)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    gate.scan()
    assert _status(client, s["id"])["review"]["session"] == first       # nothing new: no second review
    (folder / "x.txt").write_text("base merged\n")
    _git(folder, "commit", "-qam", "merge main")
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "x.cpython-313.pyc").write_bytes(b"\0")   # a cache left by the tests: not a change
    gate.scan()
    second = _status(client, s["id"])["review"]["session"]
    assert second and second != first
    wait_idle(client, second)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    assert _status(client, s["id"])["review"]["rounds"] == 0                # not a round: nothing was sent back


def test_the_review_session_is_archived_and_its_copy_removed_even_with_leftovers(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "gate": True})
    monkeypatch.setattr(gate, "_last_answer", lambda sid: APPROVE)
    rid = client.post("/api/code/gate/review", json={"session": s["id"]}).json()["started"]
    wait_idle(client, rid)
    (Path(store.read(rid)["worktree"]["path"]) / "notes.tmp").write_text("left by the reviewer\n")
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    meta = store.read(rid)
    assert meta["worktree"].get("removed") and meta["archived"]


def test_a_conflicting_pull_request_holds_the_gate(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    sha = _git(folder, "rev-parse", "HEAD").strip()
    pull = {"number": 7, "head": {"sha": sha, "ref": s["worktree"]["branch"]}, "base": {"ref": "main"},
            "mergeable": False}
    monkeypatch.setattr(gitview, "local_repos", lambda refresh=False: [{"path": str(clone), "github": "acme/app"}])
    monkeypatch.setattr(gitview, "_gh_repo", lambda full, path, *a, **k: pull)
    monkeypatch.setattr(gitview, "_checks", lambda full, sha: [])
    monkeypatch.setattr(gitview, "pull_merge", lambda full, n, method, sha: {"merged": True})
    client.put("/api/code/verify", json={"repo": str(clone), "gate": True})
    data = gate._load(clone)
    data["reviews"][sha] = {"state": "accepted", "session": "x", "model": "claude-sonnet-5-5", "branch": "b", "at": 1}
    gate._save(clone, data)
    at = {"repo": "github:acme/app", "number": 7}
    st = client.get("/api/code/gate", params=at).json()
    assert st["conflict"] and not st["open"]
    r = client.post("/api/git/pull/merge", json=at)
    assert r.status_code == 409 and "conflicts with main" in r.json()["message"]
    pull["mergeable"] = None                                              # GitHub still computing: not held for it
    gate.invalidate()
    assert client.get("/api/code/gate", params=at).json()["open"]


def test_verify_says_a_folder_on_the_commit_is_not_clean(client, code):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "command": "true", "gate": True})
    (folder / "draft.txt").write_text("not committed\n")
    (clone / "other.txt").write_text("x\n")            # the clone is on another commit: only the copy is there
    r = client.post("/api/code/gate/verify", json={"session": s["id"]})
    assert r.status_code == 409 and r.json()["error"] == "not_clean" and "draft" not in r.json()["message"]
    (folder / "draft.txt").unlink()
    (folder / ".pytest_cache").mkdir()
    (folder / ".pytest_cache" / "v").write_text("{}")
    assert verify.clean(folder)
    assert client.post("/api/code/gate/verify", json={"session": s["id"]}).status_code == 200


def test_merge_by_itself_is_an_option_and_merges_a_verified_reviewed_copy_once(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    r = client.put("/api/code/verify", json={"repo": str(folder), "command": "test -f x.txt", "gate": True}).json()
    assert r["automerge"] is False                                       # off by default
    monkeypatch.setattr(gate, "_last_answer", lambda sid: APPROVE)
    rid = client.post("/api/code/gate/review", json={"session": s["id"]}).json()["started"]
    wait_idle(client, rid)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    wait_for(lambda: _status(client, s["id"])["verify"]["state"] != "running", 20)
    if _status(client, s["id"])["verify"]["state"] != "passed":
        _verified(client, folder)
    gate.scan()
    assert not (clone / "x.txt").exists()                                # option off: nothing merged
    assert client.put("/api/code/verify", json={"repo": str(folder), "automerge": True}).json()["automerge"]
    gate.scan()
    assert (clone / "x.txt").exists()
    data = gate._load(clone)
    assert [r.get("merge") for r in data["reviews"].values()] == ["merged"]
    assert gate.auto_merge(clone) == []                                  # once per commit


def test_with_merge_by_itself_the_copy_of_a_task_is_reviewed_and_merged_without_a_click(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "command": "test -f x.txt", "gate": True,
                                         "automerge": True})
    monkeypatch.setattr(gate, "_last_answer", lambda sid: APPROVE)
    gate.scan()
    assert not gate._load(clone)["reviews"]                             # a copy of no task: nothing started
    topic, _ = code
    t = client.post("/api/tasks", json={"title": "Login", "topic_path": topic}).json()
    client.post(f"/api/tasks/{t['id']}/session", json={"session": s["id"]})
    gate.scan()
    rid = _status(client, s["id"])["review"]["session"]
    assert rid
    wait_idle(client, rid)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    wait_for(lambda: _status(client, s["id"])["verify"]["state"] != "running", 20)
    if _status(client, s["id"])["verify"]["state"] != "passed":
        _verified(client, folder)
    gate.scan()
    assert (clone / "x.txt").exists()
    assert next(x for x in client.get("/api/tasks").json()["tasks"] if x["id"] == t["id"])["status"] == "done"


def test_merge_by_itself_asks_the_author_to_merge_a_base_that_moved(client, code, monkeypatch):
    s, folder, clone = _copy(client, code)
    client.put("/api/code/verify", json={"repo": str(folder), "gate": True, "automerge": True})
    monkeypatch.setattr(gate, "_last_answer", lambda sid: APPROVE)
    rid = client.post("/api/code/gate/review", json={"session": s["id"]}).json()["started"]
    wait_idle(client, rid)
    wait_for(lambda: _status(client, s["id"])["review"]["state"] == "accepted", 20)
    base = s["worktree"]["base"]
    (clone / "other.txt").write_text("merged first\n")                  # another task merged meanwhile
    _git(clone, "add", "other.txt")
    _git(clone, "commit", "-qm", "another task")
    assert gate.auto_merge(clone) == []
    assert [r.get("merge") for r in gate._load(clone)["reviews"].values()] == ["base_moved"]
    wait_idle(client, s["id"])
    sent = [e["text"] for e in client.get(f"/api/sessions/{s['id']}/events", params={"from": 0}).json()["events"]
            if e["type"] == "user" and "merge by itself" in e.get("text", "")]
    assert len(sent) == 1 and f"git merge {base}" in sent[0]
