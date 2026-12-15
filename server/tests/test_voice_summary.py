"""The summary the Listen button reads: written by the small model (mocked), cached per answer, off switch."""
from maxxing import config, engines, tts, voice_summary

LONG = ("# Release\n\nI fixed the login bug in `auth.py`, added a regression test and updated the changelog. " * 6
        + "\n\n```bash\nnpm test\n```\n\nThe deploy is still to do, and the docs need a review.")


def _quick(monkeypatch, **out):
    calls = []

    def fake(prompt, **kw):
        calls.append((prompt, kw))
        return {"ok": True, "text": "Login bug fixed with a test. The deploy remains.", "error": "", **out}

    monkeypatch.setattr(engines, "quick", fake)
    return calls


def test_summary_is_written_by_haiku_then_cached(client, monkeypatch):
    calls = _quick(monkeypatch)
    r = client.post("/api/voice/summary", json={"text": LONG})
    assert r.status_code == 200
    assert r.json() == {"summary": "Login bug fixed with a test. The deploy remains.", "short": False, "cached": False}
    prompt, kw = calls[0]
    assert kw["model"] == "haiku" and "language of the answer" in kw["system"]
    assert not kw.get("tools")                        # no tool: a hostile answer can only bend the summary
    assert "login bug" in prompt
    again = client.post("/api/voice/summary", json={"text": LONG}).json()
    assert again["cached"] is True and again["summary"] == r.json()["summary"]
    assert len(calls) == 1                                      # the second press costs nothing
    assert client.post("/api/voice/summary", json={"text": LONG + " Plus one."}).json()["cached"] is False
    assert len(calls) == 2


def test_cache_survives_a_restart_and_a_damaged_file_is_a_miss(client, monkeypatch):
    calls = _quick(monkeypatch)
    client.post("/api/voice/summary", json={"text": LONG})
    voice_summary._file(LONG).write_text("{not json")
    assert client.post("/api/voice/summary", json={"text": LONG}).json()["cached"] is False
    assert len(calls) == 2
    assert config.read_json(voice_summary._file(LONG))["summary"].startswith("Login bug")


def test_a_short_answer_is_its_own_summary(client, monkeypatch):
    calls = _quick(monkeypatch)
    r = client.post("/api/voice/summary", json={"text": "**Done.** The tests pass. `ls` ran."})
    assert r.json() == {"summary": tts.spoken_text("**Done.** The tests pass. `ls` ran."), "short": True, "cached": False}
    assert calls == []


def test_a_long_answer_sends_its_start_and_its_end(client, monkeypatch):
    calls = _quick(monkeypatch)
    big = "START " + "word " * 10_000 + " THE-END"
    client.post("/api/voice/summary", json={"text": big})
    sent = calls[0][0]
    assert len(sent) < voice_summary.INPUT_CHARS + 20 and sent.startswith("START") and sent.endswith("THE-END")


def test_the_model_answer_is_cleaned_and_cut(client, monkeypatch):
    _quick(monkeypatch, text="**Summary** [the PR](https://x.y/1): " + "Done. " * 400)
    s = client.post("/api/voice/summary", json={"text": LONG}).json()["summary"]
    assert len(s) <= voice_summary.MAX_CHARS and "**" not in s and "https" not in s


def test_summary_errors(client, monkeypatch):
    assert client.post("/api/voice/summary", json={"text": "```x```"}).json()["error"] == "tts_nothing_to_say"
    assert client.post("/api/voice/summary", json={"text": "```x```"}).status_code == 422
    _quick(monkeypatch, ok=False, error="boom")
    r = client.post("/api/voice/summary", json={"text": LONG})
    assert r.status_code == 502 and r.json()["error"] == "summary_failed" and "boom" in r.json()["message"]
    _quick(monkeypatch, ok=False, error="could not start", spawn_failed=True)
    r = client.post("/api/voice/summary", json={"text": LONG})
    assert r.status_code == 503 and r.json()["error"] == "summary_unavailable"
    _quick(monkeypatch, text="   ")
    assert client.post("/api/voice/summary", json={"text": LONG}).status_code == 502
    assert not list(voice_summary._file(LONG).parent.glob("*.json"))     # a failure is never cached


def test_the_listen_switch_turns_the_summary_off(client, monkeypatch):
    calls = _quick(monkeypatch)
    assert client.put("/api/voice/settings", json={"listen": False}).json()["settings"]["listen"] is False
    r = client.post("/api/voice/summary", json={"text": LONG})
    assert r.status_code == 403 and r.json()["error"] == "listen_off" and calls == []


def test_the_summary_needs_a_sign_in(client):
    client.cookies.clear()
    assert client.post("/api/voice/summary", json={"text": LONG}).status_code == 401


def test_only_the_newest_summaries_are_kept(client, monkeypatch):
    _quick(monkeypatch)
    monkeypatch.setattr(voice_summary, "KEEP", 2)
    for i in range(4):
        client.post("/api/voice/summary", json={"text": LONG + f" Part {i}."})
    assert len(list(voice_summary._file(LONG).parent.glob("*.json"))) == 2
