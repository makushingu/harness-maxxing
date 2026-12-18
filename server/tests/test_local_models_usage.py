"""Usage of the local models (local_models_usage.py, the Usage tab): what the gateway relays (tokens read from JSON
answers and streams), what Harness's own voice does, who asked, nothing counted while the feature is off."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from maxxing import local_models as lm, local_models_usage as lmu
from test_local_models import _anon, ollama, on  # noqa: F401 - the fixtures


class FakeEngine(BaseHTTPRequestHandler):
    """An OpenAI-compatible server: `/v1/models`, chat with `usage`, streams with and without `usage`, an error."""

    def log_message(self, *a):
        pass

    def _json(self, data, status=200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/v1/models":
            return self._json({"data": [{"id": "qwen3:4b"}, {"id": "broken"}]})
        self._json({"error": "no"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if body.get("model") == "broken":
            return self._json({"error": {"message": "out of memory"}}, 500)
        if self.path == "/v1/messages":
            return self._json({"content": [], "usage": {"input_tokens": 7, "output_tokens": 3}})
        if not body.get("stream"):
            return self._json({"choices": [], "usage": {"prompt_tokens": 12, "completion_tokens": 30}})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for word in ("a", "b", "c", "d"):
            self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n".encode())
        if (body.get("stream_options") or {}).get("include_usage"):
            usage = {"choices": [], "usage": {"prompt_tokens": 9, "completion_tokens": 40}}
            self.wfile.write(f"data: {json.dumps(usage)}\n\n".encode())
        self.wfile.write(b"data: [DONE]\n\n")


@pytest.fixture
def engine(on):  # noqa: F811
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeEngine)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    assert on.put("/api/local-models/backends", json={"urls": [f"http://127.0.0.1:{srv.server_port}"]}).status_code == 200
    lm.forget()
    lmu._pending.clear()
    yield on
    srv.shutdown()
    if lmu._timer:
        lmu._timer.cancel()
        lmu._timer = None


def _key(client) -> dict:
    client.get("/api/local-models")
    return {"Authorization": f"Bearer {client.get('/api/local-models/key').json()['value']}"}


def test_the_gateway_counts_tokens_of_answers_and_streams_per_model_and_key(engine):
    h = _key(engine)
    anon = _anon(engine)
    chat = {"model": "qwen3:4b", "messages": []}
    assert anon.post("/api/local-models/v1/chat/completions", headers=h, json=chat).status_code == 200
    with anon.stream("POST", "/api/local-models/v1/chat/completions", headers=h, json={**chat, "stream": True}) as r:
        "".join(r.iter_text())                                          # no usage: one token per text chunk
    with anon.stream("POST", "/api/local-models/v1/chat/completions", headers=h,
                     json={**chat, "stream": True, "stream_options": {"include_usage": True}}) as r:
        "".join(r.iter_text())
    assert anon.post("/api/local-models/v1/messages", headers=h, json=chat).status_code == 200
    assert anon.post("/api/local-models/v1/chat/completions", headers=h,
                     json={"model": "broken", "messages": []}).status_code == 500
    u = engine.get("/api/local-models/usage").json()
    assert u["total"]["req"] == 5 and u["total"]["err"] == 1
    m = {x["model"]: x for x in u["models"]}
    assert m["qwen3:4b"]["req"] == 4 and m["qwen3:4b"]["in"] == 12 + 9 + 7
    assert m["qwen3:4b"]["out"] == 30 + 4 + 40 + 3
    assert m["broken"]["err"] == 1 and m["broken"]["out"] == 0
    (who,) = u["callers"]
    assert who["via"].startswith("key:") and who["default"] and who["name"] == "default" and not who["revoked"]
    assert u["per_day"][-1]["req"] == 5 and len(u["per_day"]) == 30


def test_harness_own_voice_is_counted_as_harness(engine, monkeypatch, tmp_path):
    from maxxing import tts, voice
    monkeypatch.setattr(voice, "readiness", lambda s: (True, None))
    monkeypatch.setattr(voice, "settings", lambda: {"engine": "local", "model": "small", "language": "fr"})
    monkeypatch.setattr(voice, "normalise", lambda src, dest, m: 4.5)
    monkeypatch.setitem(voice._ENGINES, "local", lambda wav, lang, s: {"text": "salut", "model": "small"})
    src = tmp_path / "a.ogg"
    src.write_bytes(b"x")
    voice.transcribe_file(src)
    monkeypatch.setattr(tts, "root", lambda: tmp_path)
    (tmp_path / "venv" / "bin").mkdir(parents=True)
    (tmp_path / "venv" / "bin" / "python").write_text("")
    monkeypatch.setattr(tts, "pick_voice", lambda *a: "v")
    monkeypatch.setattr(tts, "_synth", lambda text, vid, speed: {"file": "x.wav", "seconds": 2.0, "voice": vid})
    tts.synth("Bonjour à tous")
    u = engine.get("/api/local-models/usage").json()
    m = {x["model"]: x for x in u["models"]}
    assert m["harness/whisper-small"]["audio_s"] == 4.5 and m["harness/whisper-small"]["callers"] == ["harness"]
    assert m["harness/piper"]["chars"] == len("Bonjour à tous") and m["harness/piper"]["audio_s"] == 2.0
    assert [c["via"] for c in u["callers"]] == ["harness"]


def test_nothing_is_counted_while_the_feature_is_off(engine):
    engine.put("/api/settings", json={"local_models_feature": False})
    lmu.record("qwen3:4b", tokens_out=5)
    assert not lmu._pending
    assert engine.get("/api/local-models/usage").status_code == 409


def test_counts_survive_in_the_file_and_old_days_are_dropped(engine, monkeypatch):
    monkeypatch.setattr(lmu, "DAYS", 3)
    for i in range(5):
        lmu.record("qwen3:4b", tokens_out=1, when=1_700_000_000 + i * 86400)
    lmu.flush()
    data = json.loads(lmu._path().read_text())
    assert len(data["days"]) == 3
    lmu.record("qwen3:4b", tokens_out=2, who="key:k1")
    u = lmu.summary(1)
    assert u["total"]["out"] == 2 and u["callers"][0]["via"] == "key:k1"


def test_the_meter_reads_anthropic_and_responses_streams():
    m = lmu.Meter("text/event-stream")
    for line in ({"type": "message_start", "message": {"usage": {"input_tokens": 11, "output_tokens": 1}}},
                 {"type": "content_block_delta", "delta": {"text": "hi"}},
                 {"type": "message_delta", "usage": {"output_tokens": 25}}):
        raw = f"event: x\ndata: {json.dumps(line)}\n\n".encode()
        m.feed(raw[:7])
        m.feed(raw[7:])                                                 # a line cut across two chunks
    assert m.done() == (11, 25)
    m = lmu.Meter("text/event-stream")
    m.feed(f"data: {json.dumps({'type': 'response.completed', 'response': {'usage': {'input_tokens': 3, 'output_tokens': 8}}})}\n".encode())
    assert m.done() == (3, 8)
    big = lmu.Meter("application/json")
    big.feed(b"{" + b" " * (lmu.Meter.MAX_BODY + 1))
    assert big.done() == (0, 0)


def test_a_last_call_is_written_even_if_no_other_call_follows(engine, monkeypatch):
    monkeypatch.setattr(lmu, "FLUSH_S", 0.2)
    lmu.record("qwen3:4b", tokens_out=3)          # the first one is written at once (the file is old enough)
    lmu.record("qwen3:4b", tokens_out=4)          # this one waits for the timer
    def out() -> float:
        if not lmu._path().exists():
            return 0
        rows = json.loads(lmu._path().read_text()).get("days", {})
        return sum(r["out"] for d in rows.values() for r in d.values())
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and out() != 7:
        time.sleep(0.05)
    assert out() == 7 and not lmu._pending


def test_a_call_is_not_held_while_another_process_writes_the_file(engine, monkeypatch):
    import fcntl
    monkeypatch.setattr(lmu, "FLUSH_S", 3600)
    lmu.record("qwen3:4b", tokens_out=1)
    if lmu._timer:
        lmu._timer.cancel()
        lmu._timer = None
    lk = open(lmu._path().with_suffix(".lock"), "a")      # another process (CLI, voice job) holds the file
    fcntl.flock(lk, fcntl.LOCK_EX)
    try:
        writer = threading.Thread(target=lmu.flush, daemon=True)
        writer.start()
        time.sleep(0.3)                                   # the flush waits for the file lock
        t0 = time.monotonic()
        call = threading.Thread(target=lambda: lmu.record("qwen3:4b", tokens_out=2), daemon=True)
        call.start()
        call.join(2.0)
        took = time.monotonic() - t0
    finally:
        fcntl.flock(lk, fcntl.LOCK_UN)
        lk.close()
    writer.join(5.0)
    assert took < 0.2
    assert lmu.summary(1)["total"]["out"] == 3


def test_an_absurd_token_count_does_not_break_the_usage_tab(engine):
    m = lmu.Meter("text/event-stream")
    m.feed(b'data: {"choices":[],"usage":{"prompt_tokens":1,"completion_tokens":1e308}}\n\n')
    _, tout = m.done()
    for _ in range(2):
        lmu.record("qwen3:4b", tokens_out=tout)
        lmu.flush()
    r = engine.get("/api/local-models/usage")
    assert r.status_code == 200
    assert 0 < r.json()["total"]["out"] < 10**12
    data = json.loads(lmu._path().read_text())          # a file written before the fix
    data["days"][next(iter(data["days"]))]["qwen3:4b\tharness"].update({"out": float("inf"), "in": 1e308})
    lmu._path().write_text(json.dumps(data))
    lmu.record("qwen3:4b", tokens_in=1e308, who="key:k1")
    assert engine.get("/api/local-models/usage").status_code == 200


def test_a_short_lived_process_writes_its_count_when_it_exits(engine):
    import os
    import subprocess
    import sys
    from pathlib import Path
    code = "from maxxing import local_models_usage as lmu; lmu.record('harness/whisper-small', audio_s=3.0, ms=10)"
    p = subprocess.run([sys.executable, "-c", code], env=dict(os.environ), capture_output=True, text=True,
                       cwd=Path(__file__).resolve().parents[1], timeout=60)
    assert p.returncode == 0, p.stderr[-500:]
    assert lmu.summary(1)["total"]["req"] == 1


def test_a_short_lived_process_whose_last_call_starts_a_write_does_not_lose_it(engine):
    import os
    import subprocess
    import sys
    from pathlib import Path
    code = ("import time; from maxxing import local_models_usage as lmu; "
            "lmu._flushed = time.monotonic() - 3600; lmu.record('harness/whisper-small', ms=10)")  # due: a writer thread
    n = 20
    for _ in range(n):
        p = subprocess.run([sys.executable, "-c", code], env=dict(os.environ), capture_output=True, text=True,
                           cwd=Path(__file__).resolve().parents[1], timeout=60)
        assert p.returncode == 0 and "Traceback" not in p.stderr, p.stderr[-500:]
    assert lmu.summary(1)["total"]["req"] == n


def test_a_damaged_usage_file_is_kept_before_it_is_written_over(engine):
    p = lmu._path()
    damaged = '{"days": {"2026-12-01": {"qwen3:4b\\tharness": {"req": 5}}}'      # cut short: the last brace is missing
    p.write_text(damaged)
    lmu.record("qwen3:4b", tokens_out=1)
    lmu.flush()
    kept = [x for x in p.parent.iterdir() if x.name.startswith(p.name + ".damaged-")]
    assert len(kept) == 1 and kept[0].read_text() == damaged
    assert lmu.summary(1)["total"]["out"] == 1


def test_summary_window_never_skips_a_dst_day(engine, monkeypatch):
    from datetime import datetime
    from zoneinfo import ZoneInfo
    assert engine.put("/api/settings", json={"timezone": "Europe/Paris"}).status_code == 200
    z = ZoneInfo("Europe/Paris")
    lmu.record("qwen3:4b", tokens_out=7, when=datetime(2026, 3, 29, 12, 0, tzinfo=z).timestamp())   # a 23 h day
    now = datetime(2026, 4, 2, 0, 30, tzinfo=z).timestamp()                                          # 00:30, four days later
    monkeypatch.setattr(lmu.time, "time", lambda: now)
    u = lmu.summary(7)
    assert [d["date"] for d in u["per_day"]] == [f"2026-03-{d}" for d in range(27, 32)] + ["2026-04-01", "2026-04-02"]
    assert u["total"]["out"] == 7


@pytest.mark.parametrize("damaged", [{"days": [{"2026-12-01": {"qwen3:4b\tharness": {"req": 5}}}]},
                                     {"days": {"2026-12-01": [["qwen3:4b\tharness", {"req": 5}]]}}])
def test_a_wrong_shape_is_kept_before_it_is_written_over(engine, damaged):
    p = lmu._path()
    p.write_text(json.dumps(damaged))                   # valid JSON, but not {"days": {day: {...}}}: read as empty
    lmu.record("qwen3:4b", tokens_out=1)
    lmu.flush()
    kept = [x for x in p.parent.iterdir() if x.name.startswith(p.name + ".damaged-")]
    assert len(kept) == 1 and json.loads(kept[0].read_text()) == damaged
    assert lmu.summary(1)["total"]["out"] == 1
    lmu.record("qwen3:4b", tokens_out=1)
    lmu.flush()
    assert len([x for x in p.parent.iterdir() if x.name.startswith(p.name + ".damaged-")]) == 1   # one copy, not one per write
