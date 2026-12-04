"""Review requests (`maxxing agents ask`, maxxing/agent_reviews.py): the agent shows the owner a deliverable; the
owner's answer starts a new run."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from conftest import wait_for, wait_idle
from maxxing import agent_guard, agent_reviews, agents, bus, cli, config, feed

A = "projects/acme/topics/blog/agents/writer"
B = "projects/acme/topics/blog/agents/editor"
URL = "/api/agents/acme/blog/writer"


def _calls() -> list[dict]:
    f = Path(os.environ["FAKE_CLAUDE_DIR"]) / "calls.jsonl"
    return [json.loads(ln) for ln in f.read_text().splitlines()] if f.exists() else []


@pytest.fixture
def two(client, topic, monkeypatch):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    for name in ("writer", "editor"):
        r = client.post("/api/agents", json={"topic_path": topic, "name": name})
        assert r.status_code == 200, r.text
    monkeypatch.setattr(bus, "_loop", None)
    return topic


def _deliverable(mx, name="cut.mp4", body=b"\0\0video") -> str:
    f = mx["ws"] / "projects/acme/topics/blog/out" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(body)
    return str(f)


def test_ask_list_cancel_and_the_waiting_count(client, two, mx, capsys):
    video = _deliverable(mx)
    note = _deliverable(mx, "post.md", b"# Launch\nHello world")
    assert cli.main(["agents", "ask", "writer", "NOTOOL Is this cut ok?", "--file", video, "--file", note,
                     "--json"]) == 0
    rid = json.loads(capsys.readouterr().out)["review"]
    r = client.get(f"{URL}/reviews").json()["reviews"]
    assert [x["id"] for x in r] == [rid] and r[0]["options"] == ["Approve", "Redo"]
    assert r[0]["files"] == [video, note] and r[0]["excerpts"] == {note: "# Launch\nHello world"}
    msg = [m for m in agents.thread(A) if m["kind"] == "review"][-1]
    assert msg["review"] == rid and msg["status"] == "pending" and msg["files"] == [video, note]
    ev = feed.find(f"review:{rid}")
    assert ev and ev["agent"] == A and [a["label"] for a in ev["actions"]] == ["Approve", "Redo"]
    assert agents.status(A)["waiting"] == 1
    assert cli.main(["agents", "ask", "writer", "--list"]) == 0 and rid in capsys.readouterr().out
    assert cli.main(["agents", "ask", "writer", "--cancel", rid]) == 0
    assert agents.status(A)["waiting"] == 0 and feed.find(f"review:{rid}") is None
    assert cli.main(["agents", "ask", "writer", "--cancel", rid]) == 2       # already cancelled
    assert agents.thread(A)[-1]["text"].startswith("Review cancelled")


def test_at_most_ten_waiting_and_they_expire(client, two, mx, monkeypatch):
    for i in range(agent_reviews.MAX_PENDING):
        agent_reviews.ask(A, f"NOTOOL draft {i}", options=["Go", "Stop"])
    with pytest.raises(agents.AgentError) as e:
        agent_reviews.ask(A, "NOTOOL one more")
    assert e.value.code == "too_many_reviews"
    rid = agent_reviews.list_reviews(A)[0]["id"]
    later = time.time() + agent_reviews.TTL_S + 60
    monkeypatch.setattr(agent_reviews.time, "time", lambda: later)
    assert agent_reviews.sweep() == agent_reviews.MAX_PENDING
    assert all(r["status"] == "expired" for r in agent_reviews.list_reviews(A))
    assert any(m["kind"] == "note" and m["text"].startswith("Review expired") for m in agents.thread(A))
    assert feed.find(f"review:{rid}") is None and agents.status(A)["waiting"] == 0
    with pytest.raises(agents.AgentError) as e:
        agent_reviews.answer(A, rid, "Go")
    assert e.value.code == "already_done"
    agent_reviews.ask(A, "NOTOOL room again")                  # expired ones no longer count


def test_files_outside_the_topic_and_files_root_are_refused(client, two, mx):
    outside = mx["tmp"] / "elsewhere.txt"
    outside.write_text("secret")
    inside_root = mx["files"] / "shared.png"
    inside_root.write_bytes(b"png")
    ok = agent_reviews.ask(A, "NOTOOL look", files=[str(inside_root), _deliverable(mx)])
    assert len(ok["files"]) == 2
    link = Path(_deliverable(mx)).parent / "link.txt"
    link.symlink_to(outside)                                   # a link in the topic leading out
    for bad in (str(outside), str(link), "out/cut.mp4", str(mx["ws"] / "projects/acme/topics/blog/../../x"),
                str(mx["ws"] / "projects/acme/topics/blog/out"), str(mx["ws"] / "projects/acme/topics/blog/none")):
        with pytest.raises(agents.AgentError) as e:
            agent_reviews.ask(A, "NOTOOL look", files=[bad])
        assert e.value.code == "bad_file", bad
    secret = config.STATE / "x.txt"                             # the server state, even under an allowed root
    secret.write_text("k")
    (mx["files"] / "state").symlink_to(config.STATE)
    with pytest.raises(agents.AgentError):
        agent_reviews.ask(A, "NOTOOL look", files=[str(mx["files"] / "state" / "x.txt")])


def test_the_answer_starts_a_run_with_the_question_choice_and_comment_once(client, two, mx):
    video = _deliverable(mx)
    rid = agent_reviews.ask(A, "NOTOOL Publish this video?", files=[video], options=["Publish", "Redo"])["id"]
    r = client.post(f"{URL}/reviews/{rid}", json={"option": "redo", "comment": "Shorter intro please"})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["review"]["status"] == "answered" and out["review"]["choice"] == "Redo"
    assert out["run"]["started"]
    wait_idle(client, out["run"]["session"]["id"])
    prompt = _calls()[-1]["prompt"]
    for s in ("Publish this video?", "Owner's choice: Redo", "Shorter intro please", video):
        assert s in prompt
    run = [m for m in agents.thread(A) if m["kind"] == "run"][-1]
    assert run["trigger"] == "review"
    msg = next(m for m in agents.thread(A) if m.get("review") == rid and m["kind"] == "review")
    assert msg["status"] == "answered" and msg["choice"] == "Redo"
    ev = feed.find(f"review:{rid}", open_only=False)
    assert ev["resolved"] and ev["resolution"] == "Redo"
    again = client.post(f"{URL}/reviews/{rid}", json={"option": "Publish"})
    assert again.status_code == 409 and again.json()["error"] == "already_done"
    assert client.post(f"{URL}/reviews/{rid[::-1]}", json={"option": "Publish"}).status_code == 404
    rid2 = agent_reviews.ask(A, "NOTOOL other")["id"]
    assert client.post(f"{URL}/reviews/{rid2}", json={"option": "Maybe"}).status_code == 400


def test_a_feed_button_answers_without_comment(client, two, mx):
    rid = agent_reviews.ask(A, "NOTOOL Send the mail?", options=["Send", "Hold"])["id"]
    ev = feed.find(f"review:{rid}")
    feed.act(ev["id"], "o0", by="telegram")
    r = agent_reviews.list_reviews(A)[0]
    assert r["status"] == "answered" and r["choice"] == "Send" and r["by"] == "telegram"
    wait_for(lambda: any(m["kind"] == "run" and m.get("trigger") == "review" for m in agents.thread(A)))
    feed.act(ev["id"], "o1")                                   # a second tap: nothing more
    assert agent_reviews.list_reviews(A)[0]["choice"] == "Send"


def test_an_agent_asks_for_itself_only(client, two, mx, monkeypatch, capsys):
    assert "ask" in agent_guard.CLI_ALLOWED["agents"]
    monkeypatch.setenv("MAXXING_AGENT", A)
    monkeypatch.setenv("MAXXING_AGENT_DEPTH", "0")
    assert cli.main(["agents", "ask", "editor", "NOTOOL check mine"]) == 2
    assert "own work only" in capsys.readouterr().err
    assert agent_reviews.list_reviews(B) == []
    assert cli.main(["agents", "ask", "writer", "NOTOOL check mine"]) == 0
    assert len(agent_reviews.list_reviews(A)) == 1
    assert "maxxing agents ask" in agents.OWNER_NOTE


def test_an_agent_turn_cannot_attach_what_its_sandbox_hides(client, two, mx, monkeypatch, capsys):
    """`maxxing agents ask` runs outside the agent's sandbox: a file of another project or of a sibling agent is
    refused (its excerpt would show the agent what it may not read); the owner's own scripts are not limited."""
    monkeypatch.setattr(config, "files_root", lambda: mx["ws"].parent)
    other = mx["ws"] / "projects/other/topics/t/memory.md"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("OTHER-PROJECT-PRIVATE")
    sibling = mx["ws"] / B / "memory.md"
    sibling.write_text("SIBLING-AGENT-PRIVATE")
    monkeypatch.setenv("MAXXING_AGENT", A)
    monkeypatch.setenv("MAXXING_AGENT_DEPTH", "0")
    for f in (other, sibling):
        assert cli.main(["agents", "ask", "writer", "NOTOOL look", "--file", str(f)]) == 2
        assert "private folder" in capsys.readouterr().err
    assert cli.main(["agents", "ask", "writer", "--list", "--json"]) == 0
    out = capsys.readouterr().out
    assert "OTHER-PROJECT-PRIVATE" not in out and "SIBLING-AGENT-PRIVATE" not in out
    monkeypatch.delenv("MAXXING_AGENT")
    assert len(agent_reviews.ask(A, "NOTOOL look", files=[str(other)])["files"]) == 1     # the owner's script


def test_a_damaged_reviews_file_does_not_break_the_reads(client, two, mx):
    """A request whose dates are not numbers (a damaged or hand-edited file) is dropped, not a 500 for every read."""
    rid = agent_reviews.ask(A, "NOTOOL look")["id"]
    f = agent_reviews._file(A)
    d = json.loads(Path(f).read_text())
    d["reviews"].append(dict(d["reviews"][0], id="0123456789ab", expires="soon"))
    Path(f).write_text(json.dumps(d))
    r = client.get(f"{URL}/reviews")
    assert r.status_code == 200 and [x["id"] for x in r.json()["reviews"]] == [rid]
    assert agents.status(A)["waiting"] == 1
    agent_reviews.ask(A, "NOTOOL again")


def test_an_agent_turn_cannot_attach_a_home_file_its_sandbox_hides(client, two, mx, monkeypatch, capsys):
    """agent_guard.home_wall hides the rest of the home folder from a sandboxed turn: `ask --file` must refuse it too,
    or the stored excerpt shows the agent a file it may not read."""
    home = mx["ws"].parent
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(config, "files_root", lambda: home)
    notes = home / "dev" / "notes.txt"
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text("HOME-PRIVATE-NOTE")
    assert str(notes.parent) in agent_guard.home_wall()
    monkeypatch.setenv("MAXXING_AGENT", A)
    monkeypatch.setenv("MAXXING_AGENT_DEPTH", "0")
    assert cli.main(["agents", "ask", "writer", "NOTOOL look", "--file", str(notes)]) == 2
    assert "private folder" in capsys.readouterr().err
    own = mx["ws"] / A / "draft.txt"
    own.write_text("mine")
    assert cli.main(["agents", "ask", "writer", "NOTOOL look", "--file", str(own)]) == 0


def test_a_date_too_large_for_a_float_does_not_break_the_reads(client, two, mx):
    """math.isfinite on an int of 400 digits raised OverflowError: every read of the requests failed."""
    rid = agent_reviews.ask(A, "NOTOOL look")["id"]
    f = agent_reviews._file(A)
    d = json.loads(Path(f).read_text())
    d["reviews"].append(dict(d["reviews"][0], id="0123456789ab", at=9 ** 400))
    Path(f).write_text(json.dumps(d))
    assert [r["id"] for r in agent_reviews.list_reviews(A)] == [rid]


def test_wrong_types_in_the_reviews_file_do_not_break_answer_or_cancel(client, two, mx):
    """Options that are not texts or a missing question made answer and cancel raise (cancel after saving
    `cancelled`, the thread card left waiting): such an entry is dropped like one with a bad date."""
    rid = agent_reviews.ask(A, "NOTOOL look")["id"]
    f = agent_reviews._file(A)
    d = json.loads(Path(f).read_text())
    good = d["reviews"][0]
    d["reviews"] += [dict({k: v for k, v in good.items() if k != "question"}, id="0123456789ac", options=[1, 2]),
                     dict(good, id="0123456789ad", files=[None])]
    Path(f).write_text(json.dumps(d))
    assert [r["id"] for r in agent_reviews.list_reviews(A)] == [rid]
    for bad in ("0123456789ac", "0123456789ad"):
        with pytest.raises(agents.AgentError):
            agent_reviews.cancel(A, bad)
        with pytest.raises(agents.AgentError):
            agent_reviews.answer(A, bad, 0)
    assert agent_reviews.cancel(A, rid)["status"] == "cancelled"
