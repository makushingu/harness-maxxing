"""Wake word (wake.py): off by default, a phrase of the owner's choice, heard by the local Whisper only."""
from __future__ import annotations

from pathlib import Path

import pytest

from maxxing import voice, voicecall, wake


@pytest.mark.parametrize("phrase,heard,ok,rest", [
    ("Hey Harness", "Hey, Harness!", True, ""),
    ("Hey Harness", "hey harnes what is on today?", True, "what is on today"),
    ("Hey Harness", "Euh, hey Harness, lance le rapport.", True, "lance le rapport"),
    ("OK maison", "Ok Maison, éteins tout", True, "éteins tout"),
    ("Hey Harness", "heyharness", True, ""),
    ("Hey Harness", "Hello there, how are you?", False, ""),
    ("Hey Harness", "the harness is broken hey", False, ""),
    ("Hey Harness", "", False, ""),
    ("Bonjour Jarvis", "bonjour à tous", False, ""),
    ("Hey Harness", "Hey - Harness, what's up", True, "what's up"),       # a lone dash is not a word
    ("Hey Harness", "Hey — Harness, what's up", True, "what's up"),
    ("Hey Harness", "Hey-Harness, what's up", True, "what's up"),
    ("Hey Harness", "Heyharness, écris un mail à Paul.", True, "écris un mail à Paul"),   # glued: kept as written
    ("Hey Harness", "Hey Har ness, Écris à Paul", True, "Écris à Paul"),                  # split: kept as written
])
def test_match(phrase, heard, ok, rest):
    assert wake.match(phrase, heard) == (ok, rest)


def test_phrases_are_checked():
    assert wake.check_phrase("  Hey   Harness ") == "Hey Harness"
    for bad in ("ok", "one two three four five six", "x" * 41):
        with pytest.raises(wake.WakeError):
            wake.check_phrase(bad)


def test_off_by_default_and_a_phrase_first(client):
    st = client.get("/api/voice/call").json()
    assert st["settings"]["wake"] is False and st["settings"]["wake_phrase"] == ""
    assert "ready" in st["wake"]
    r = client.put("/api/voice/call/settings", json={"wake": True})
    assert r.status_code == 400 and "invalid_wake_phrase" in r.text
    r = client.put("/api/voice/call/settings", json={"wake": True, "wake_phrase": "Hey Harness"})
    assert r.status_code == 200 and r.json()["settings"]["wake"] is True
    assert client.put("/api/voice/call/settings", json={"wake_phrase": "no"}).status_code == 400
    r = client.put("/api/voice/call/settings", json={"wake": False})
    assert r.json()["settings"] == {**r.json()["settings"], "wake": False, "wake_phrase": "Hey Harness"}


def test_the_endpoint_refuses_while_off_and_uses_the_local_whisper_only(client, monkeypatch):
    audio = {"audio": ("a.webm", b"\x1a\x45\xdf\xa3" + b"0" * 100, "audio/webm")}
    assert client.post("/api/voice/wake", files=audio).status_code == 409
    client.put("/api/voice/call/settings", json={"wake": True, "wake_phrase": "Hey Harness"})
    seen = {}

    def fake(src, language=None, engine=None, among=(), model=None, max_seconds=None):
        seen["engine"], seen["exists"] = engine, src.exists()
        return {"text": "Hey Harness, open the blog", "duration_s": 2.0}
    monkeypatch.setattr(voice, "transcribe_file", fake)
    r = client.post("/api/voice/wake", files=audio)
    assert r.status_code == 200 and r.json() == {"heard": True, "rest": "open the blog"}
    assert seen == {"engine": "local", "exists": True}
    import os
    from maxxing import config
    assert not [f for f in os.listdir(config.state_dir("voice", "tmp")) if f.startswith("wake-")]   # deleted
    big = {"audio": ("a.webm", b"0" * (wake.MAX_BYTES + 1), "audio/webm")}
    assert client.post("/api/voice/wake", files=big).status_code == 413
    assert voicecall.settings()["wake"] is True


def test_a_long_burst_is_cut_before_whisper(monkeypatch):
    """/api/voice/wake takes up to MAX_BYTES: ten minutes of Opus were converted and transcribed before the 6 s check."""
    seen, heard = {}, []

    def fake_normalise(src, dest, max_seconds=voice.MAX_SECONDS):
        seen["max"] = max_seconds
        raise voice.VoiceError(413, "too_long", "too long")
    monkeypatch.setattr(voice, "readiness", lambda s: (True, None))
    monkeypatch.setattr(voice, "normalise", fake_normalise)
    monkeypatch.setitem(voice._ENGINES, "local", lambda *a: heard.append(a) or {"text": "Hey Harness"})
    assert wake.hear(Path("/nonexistent.webm"), "Hey Harness") == {"heard": False, "rest": ""}
    assert seen["max"] <= wake.MAX_SECONDS + 1 and not heard
