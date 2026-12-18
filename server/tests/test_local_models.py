"""Local models: discovery (a fake Ollama, a fake LocalAI), keys, the public gateway (auth, routing, streaming), the
page routes."""
import json
import threading
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from maxxing import config, local_models as lm

SEEN: list[dict] = []


class FakeOllama(BaseHTTPRequestHandler):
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
        if self.path == "/api/version":
            return self._json({"version": "9.9.9"})
        if self.path == "/api/tags":
            return self._json({"models": [
                {"name": "llama3.2:3b", "size": 2_000_000_000,
                 "details": {"family": "llama", "parameter_size": "3.2B", "quantization_level": "Q4_K_M"}},
                {"name": "nomic-embed-text:latest", "size": 270_000_000, "details": {}}]})
        if self.path == "/api/ps":
            return self._json({"models": [{"name": "llama3.2:3b"}]})
        self._json({"error": "no"}, 404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if self.path == "/api/show":                 # what a model does (not a request of the gateway)
            caps = {"nomic-embed-text:latest": ["embedding"]}.get(body.get("model"), ["completion", "tools"])
            return self._json({"capabilities": caps})
        SEEN.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization"),
                     "key": self.headers.get("x-api-key"), "host": self.headers.get("Host")})
        if self.path == "/v1/chat/completions" and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for word in ("Hel", "lo"):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            return
        if self.path == "/v1/embeddings" and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            import gzip                              # an engine (or a proxy in front of it) that compresses
            data = gzip.compress(json.dumps({"ok": self.path, "model": body.get("model")}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if self.path in ("/v1/chat/completions", "/v1/messages", "/v1/embeddings"):
            return self._json({"ok": self.path, "model": body.get("model")})
        self._json({"error": "no"}, 404)

    def do_DELETE(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        SEEN.append({"path": self.path})
        self._json({})


class FakeLocalAI(FakeOllama):
    jobs: dict[str, int] = {}

    def do_GET(self):
        if self.path == "/v1/models":
            return self._json({"data": [{"id": "sd-1.5-ggml"}, {"id": "whisper-1"}]})
        if self.path == "/v1/models/capabilities":
            return self._json({"data": [{"id": "sd-1.5-ggml", "capabilities": ["image"]},
                                        {"id": "whisper-1", "capabilities": ["transcript"]}]})
        if self.path.startswith("/models/jobs/"):
            n = self.jobs["j1"] = self.jobs.get("j1", 0) + 1
            return self._json({"processed": n >= 2, "message": "downloading", "current_bytes": 50 * n,
                               "total_bytes": 100, "progress": 50 * n})
        self._json({"error": "no"}, 404)

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if self.path == "/v1/audio/transcriptions":
            SEEN.append({"path": self.path, "type": self.headers.get("Content-Type"), "raw": raw})
            return self._json({"text": "from localai"})
        body = json.loads(raw or b"{}")
        SEEN.append({"path": self.path, "body": body})
        if self.path == "/models/apply":
            return self._json({"uuid": "j1", "status": "/models/jobs/j1"})
        if self.path.startswith("/models/delete/"):
            return self._json({})
        if self.path == "/v1/images/generations":
            return self._json({"data": [{"b64_json": "x"}], "model": body.get("model")})
        self._json({"error": "no"}, 404)


@pytest.fixture
def ollama(monkeypatch):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setenv("MAXXING_OLLAMA_URL", f"http://127.0.0.1:{srv.server_port}")
    monkeypatch.setattr(lm, "PROBE_PORTS", {})
    lm.forget()
    SEEN.clear()
    yield srv
    srv.shutdown()
    lm.forget()


@pytest.fixture
def localai(monkeypatch, ollama):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLocalAI)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(lm, "PROBE_PORTS", {srv.server_port: "LocalAI"})
    FakeLocalAI.jobs.clear()
    lm.forget()
    yield srv
    srv.shutdown()


@pytest.fixture
def on(client, ollama):
    client.put("/api/settings", json={"local_models_feature": True, "public_url": "https://ui.example.com"})
    return client


def _anon(client) -> TestClient:
    return TestClient(client.app)


def test_off_by_default_and_the_gateway_is_closed(client, ollama):
    assert config.load_config()["local_models_feature"] is False
    s = client.get("/api/local-models").json()
    assert s["on"] is False and "models" not in s
    r = _anon(client).get("/api/local-models/v1/models", headers={"Authorization": "Bearer hm-local-x"})
    assert r.status_code == 404
    assert client.post("/api/local-models/keys", json={"name": "x"}).status_code == 409


def test_the_page_shows_the_models_the_address_and_a_default_key(on):
    s = on.get("/api/local-models").json()
    assert s["on"] and s["url"] == "https://ui.example.com/api/local-models/v1"
    assert s["local_url"].endswith("/api/local-models/v1")
    assert s["servers"][0] == {"source": "Ollama", "base": s["servers"][0]["base"], "ok": True, "count": 2, "added": False}
    ids = {m["id"]: m for m in s["models"]}
    assert ids["llama3.2:3b"]["loaded"] is True and ids["llama3.2:3b"]["params"] == "3.2B"
    assert ids["nomic-embed-text:latest"]["loaded"] is False
    assert "base" not in ids["llama3.2:3b"]
    [k] = s["keys"]
    assert k["default"] and "hash" not in k
    value = on.get("/api/local-models/key").json()["value"]
    assert value.startswith(lm.KEY_PREFIX) and value.endswith(k["hint"])
    assert config.get_secret(lm.VAULT_KEY) == value                    # sessions and scripts read it from the vault
    stored = json.loads((config.STATE / "local_models.json").read_text())
    assert value not in json.dumps(stored)                             # only its hash on disk
    assert (config.STATE / "local_models.json").stat().st_mode & 0o077 == 0


def test_the_gateway_needs_a_key(on):
    on.get("/api/local-models")
    anon = _anon(on)
    assert anon.get("/api/local-models/v1/models").status_code == 401
    assert anon.get("/api/local-models/v1/models", headers={"Authorization": "Bearer hm-local-nope"}).status_code == 401
    r = anon.post("/api/local-models/v1/chat/completions", json={"model": "llama3.2:3b"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "invalid_api_key"


def test_the_gateway_lists_and_relays_with_either_header(on):
    on.get("/api/local-models")
    key = on.get("/api/local-models/key").json()["value"]
    anon = _anon(on)
    r = anon.get("/api/local-models/v1/models", headers={"Authorization": f"Bearer {key}"})
    assert r.status_code == 200 and {m["id"] for m in r.json()["data"]} == {"llama3.2:3b", "nomic-embed-text:latest"}
    r = anon.post("/api/local-models/v1/messages", headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
                  json={"model": "llama3.2:3b", "max_tokens": 5, "messages": []})
    assert r.status_code == 200 and r.json() == {"ok": "/v1/messages", "model": "llama3.2:3b"}
    assert SEEN[-1]["auth"] is None and SEEN[-1]["key"] is None       # our key never reaches the model server


def test_the_gateway_answers_for_one_model(on):
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    r = anon.get("/api/local-models/v1/models/llama3.2:3b", headers=h)
    assert r.status_code == 200 and r.json()["id"] == "llama3.2:3b" and r.json()["object"] == "model"
    r = anon.get("/api/local-models/v1/models/gpt-9", headers=h)
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
    assert anon.get("/api/local-models/v1/models/llama3.2:3b").status_code == 401


def test_a_loop_on_an_unknown_model_does_not_rescan_every_time(on, monkeypatch):
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    discover, fresh = lm.discover, []

    async def counted(f=False):
        fresh.append(f)
        return await discover(f)
    monkeypatch.setattr(lm, "discover", counted)
    anon = _anon(on)
    for _ in range(20):
        assert anon.post("/api/local-models/v1/chat/completions", headers=h, json={"model": "gpt-9"}).status_code == 404
    assert fresh.count(True) <= 1


def test_a_compressed_engine_reply_reaches_the_client_readable(on):
    on.get("/api/local-models")
    key = on.get("/api/local-models/key").json()["value"]
    r = _anon(on).post("/api/local-models/v1/embeddings", headers={"Authorization": f"Bearer {key}"},
                       json={"model": "nomic-embed-text:latest", "input": "x"})
    assert r.status_code == 200 and r.json() == {"ok": "/v1/embeddings", "model": "nomic-embed-text:latest"}


def test_the_gateway_streams(on):
    on.get("/api/local-models")
    key = on.get("/api/local-models/key").json()["value"]
    with _anon(on).stream("POST", "/api/local-models/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                          json={"model": "llama3.2:3b", "stream": True, "messages": []}) as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        text = "".join(r.iter_text())
    assert text.count("data: ") == 3 and text.endswith("[DONE]\n\n")


def test_unknown_model_unknown_route_and_no_admin_routes(on):
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    r = anon.post("/api/local-models/v1/chat/completions", headers=h, json={"model": "gpt-9"})
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
    assert anon.post("/api/local-models/v1/chat/completions", headers=h, json={}).status_code == 400
    for path in ("api/pull", "api/delete", "pull", "../api/pull"):
        r = anon.post(f"/api/local-models/v1/{path}", headers=h, json={"model": "llama3.2:3b"})
        assert r.status_code in (401, 404)                             # ../ leaves the gateway: a signed-in route
    assert not any("pull" in s["path"] or "delete" in s["path"] for s in SEEN)
    # the page's own routes need the session, not a key
    assert anon.post("/api/local-models/pull", headers=h, json={"name": "x"}).status_code == 401
    assert anon.get("/api/local-models", headers=h).status_code == 401


def test_more_keys_are_shown_once_and_can_be_revoked(on):
    on.get("/api/local-models")
    r = on.post("/api/local-models/keys", json={"name": "laptop"}).json()
    value, kid = r["value"], r["key"]["id"]
    anon = _anon(on)
    h = {"Authorization": f"Bearer {value}"}
    assert anon.get("/api/local-models/v1/models", headers=h).status_code == 200
    keys = on.get("/api/local-models").json()["keys"]
    assert [k["name"] for k in keys] == ["default", "laptop"] and all("value" not in k for k in keys)
    assert on.delete(f"/api/local-models/keys/{kid}").status_code == 200
    assert anon.get("/api/local-models/v1/models", headers=h).status_code == 401


def test_a_new_default_key_replaces_the_old_one(on):
    on.get("/api/local-models")
    old = on.get("/api/local-models/key").json()["value"]
    new = on.post("/api/local-models/keys/default").json()["value"]
    assert new != old and config.get_secret(lm.VAULT_KEY) == new
    anon = _anon(on)
    assert anon.get("/api/local-models/v1/models", headers={"Authorization": f"Bearer {old}"}).status_code == 401
    assert anon.get("/api/local-models/v1/models", headers={"Authorization": f"Bearer {new}"}).status_code == 200


def test_the_default_key_can_be_renewed_with_every_key_slot_taken(on, monkeypatch):
    monkeypatch.setattr(lm, "MAX_KEYS", 3)
    on.get("/api/local-models")
    for name in ("laptop", "phone"):
        assert on.post("/api/local-models/keys", json={"name": name}).status_code == 200
    assert on.post("/api/local-models/keys", json={"name": "more"}).status_code == 400
    r = on.post("/api/local-models/keys/default")                 # it takes the place of the old default key
    assert r.status_code == 200 and config.get_secret(lm.VAULT_KEY) == r.json()["value"]


def test_two_first_uses_at_once_make_one_default_key_kept_in_the_vault(client, monkeypatch):
    import time
    load = lm._load

    def slow_load():
        data = load()
        time.sleep(0.05)                 # both callers read the file before either writes
        return data
    monkeypatch.setattr(lm, "_load", slow_load)
    set_secret, calls = config.set_secret, []

    def late_first_write(name, value):
        calls.append(value)
        if len(calls) == 1:
            time.sleep(0.3)              # the first key's vault write lands after the second key's
        set_secret(name, value)
    monkeypatch.setattr(config, "set_secret", late_first_write)
    threads = [threading.Thread(target=lm.ensure_default_key) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for k in load()["keys"] if k.get("default")) == 1
    assert lm.default_key_value()


def test_a_key_check_reads_the_file_only_when_it_changed(client, monkeypatch):
    _, value = lm.create_key("app")
    read, reads = config.read_json, []
    monkeypatch.setattr(config, "read_json", lambda *a, **k: reads.append(1) or read(*a, **k))
    assert all(lm.check_key(value) for _ in range(30))
    assert len(reads) <= 1
    k2, v2 = lm.create_key("other")                  # a new key is seen at once
    assert lm.check_key(v2) == k2["id"]
    lm.revoke_key(k2["id"])
    assert lm.check_key(v2) is None and lm.check_key(value)


def test_a_key_revoked_by_another_process_while_the_server_saves_last_use_stays_revoked(on, monkeypatch):
    import os
    import subprocess
    import sys
    srv = str(Path(__file__).resolve().parents[1])
    _, value = lm.create_key("laptop")
    kid = lm.check_key(value)
    assert kid
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env["MAXXING_STATE"] = str(config.STATE)
    load, cli = lm._load, []

    def racing():
        data = load()                    # the server read the keys, then the CLI revokes one before it writes
        code = f"import sys; sys.path.insert(0, {srv!r}); from maxxing import local_models as lm; " \
               f"assert lm.revoke_key({kid!r})"
        cli.append(subprocess.Popen([sys.executable, "-I", "-c", code], env=env, cwd=srv))
        try:
            cli[0].wait(3)               # without a file lock it is done at once; with it, it waits for this save
        except subprocess.TimeoutExpired:
            pass
        return data
    monkeypatch.setattr(lm, "_load", racing)
    lm._flush_used()
    monkeypatch.setattr(lm, "_load", load)
    assert cli[0].wait(30) == 0
    assert lm.check_key(value) is None


def test_revoke_default_racing_new_default_keeps_vault(mx, monkeypatch):
    lm.ensure_default_key()
    old = next(k for k in lm.list_keys() if k["default"])
    real_get, other = config.get_secret, []

    def get_secret(name, default=None):
        if name == lm.VAULT_KEY and not other:        # revoke_key looks at the vault: a new default key is made now
            other.append(threading.Thread(target=lm.ensure_default_key))
            other[0].start()
            other[0].join(1)             # done at once outside the lock; with it, it waits for the revoke
        return real_get(name, default)
    monkeypatch.setattr(config, "get_secret", get_secret)
    assert lm.revoke_key(old["id"])
    other[0].join()
    monkeypatch.setattr(config, "get_secret", real_get)
    new = [k for k in lm.list_keys() if k["default"]]
    assert new and new[0]["id"] != old["id"]
    lm.ensure_default_key()
    assert lm.default_key_value()        # the new default key's value is still in the vault


def test_odd_last_used_does_not_break_list_keys(mx):
    lm.ensure_default_key()
    data = json.loads(lm._path().read_text())
    data["keys"][0].update(last_used="2026-12-01", created=[1])      # edited by hand
    lm._path().write_text(json.dumps(data))
    k = lm.list_keys()[0]
    assert k["last_used"] is None and k["created"] == 0


def test_new_default_key_vault_failure_leaves_no_half_state(mx, monkeypatch):
    lm.ensure_default_key()
    before, real_set = lm.default_key_value(), config.set_secret
    assert before

    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(config, "set_secret", full)
    with pytest.raises(OSError):
        lm.create_key("default", default=True)
    monkeypatch.setattr(config, "set_secret", real_set)
    lm.ensure_default_key()
    assert lm.default_key_value() == before          # the old default key is kept, with its value


def test_backends_are_checked_and_listed(on):
    assert on.put("/api/local-models/backends", json={"urls": ["ftp://x"]}).status_code == 400
    r = on.put("/api/local-models/backends", json={"urls": ["http://127.0.0.1:9/v1/", "http://127.0.0.1:9"]})
    assert r.json()["backends"] == ["http://127.0.0.1:9"]
    servers = on.get("/api/local-models").json()["servers"]
    added = [s for s in servers if s["added"]]
    assert added == [{"source": "http://127.0.0.1:9", "base": "http://127.0.0.1:9", "ok": False, "count": 0,
                      "added": True}]


def test_the_gateway_itself_cannot_be_added_as_an_engine(on, capsys):
    from maxxing import cli
    port = config.local_port()
    own = [f"http://127.0.0.1:{port}/api/local-models/v1", "https://ui.example.com/api/local-models",
           f"http://x@127.0.0.1:{port}", f"http://127.0.0.2:{port}", f"http://LOCALHOST.:{port}",
           f"http://[::ffff:127.0.0.1]:{port}", f"http://127.1:{port}", "https://UI.example.com.:443"]
    for url in own:
        r = on.put("/api/local-models/backends", json={"urls": [url]})
        assert r.status_code == 400, url
    assert on.put("/api/local-models/backends", json={"urls": ["http://127.0.0.1:9"]}).status_code == 200
    assert cli.main(["local-models", "server", "add", own[0]]) == 2 and "own address" in capsys.readouterr().err


def test_an_engine_saved_before_the_public_url_pointed_at_it_does_not_block_removing_another(on):
    assert on.put("/api/local-models/backends",
                  json={"urls": ["https://box.example.net", "http://10.0.0.5:9"]}).status_code == 200
    config.update_config(public_url="https://box.example.net")
    r = on.put("/api/local-models/backends", json={"urls": ["https://box.example.net"]})
    assert r.status_code == 200 and r.json()["backends"] == ["https://box.example.net"]
    assert on.put("/api/local-models/backends", json={"urls": ["https://box.example.net/x"]}).status_code == 400


def test_an_engine_address_without_a_host_is_refused(on):
    for url in ("http:///x", "https://", "http://:9"):
        assert on.put("/api/local-models/backends", json={"urls": [url]}).status_code == 400, url
    assert lm.backends() == []


def test_the_page_says_what_each_model_does(on, localai):
    s = on.get("/api/local-models").json()
    kinds = {m["id"]: m["kind"] for m in s["models"] if m["server"] != "harness"}
    assert kinds == {"llama3.2:3b": "text", "nomic-embed-text:latest": "embeddings", "sd-1.5-ggml": "image",
                     "whisper-1": "transcript"}
    assert [x["source"].split(" (")[0] for x in s["servers"] if x["source"] != "Harness"] == ["Ollama", "LocalAI"]
    assert "voice" not in s
    sugg = {x["name"]: x for x in s["suggestions"]}
    assert sugg["llama3.2:3b"]["installed"] and sugg["sd-1.5-ggml"]["installed"] and sugg["nomic-embed-text"]["installed"]
    assert not sugg["qwen3:4b"]["installed"]
    assert {x["kind"] for x in s["suggestions"]} == set(lm.KINDS) - {"video"}
    assert lm.suggestions(4.0, set())[0]["fits"] and not [x for x in lm.suggestions(4.0, set()) if x["name"] == "qwen3:8b"][0]["fits"]
    assert "install" not in s and "pulls" not in s                 # installing is a session's job, never this API


def test_kind_from_capabilities_then_from_the_name():
    assert lm.kind_of("x", ["chat", "vision", "tools"]) == "vision"
    assert lm.kind_of("x", ["chat", "tools"]) == "text"
    assert lm.kind_of("x", ["rerank"]) == "embeddings"
    assert lm.kind_of("x", ["sound_generation"]) == "tts"
    assert lm.kind_of("x", ["video"]) == "video"
    names = {"qwen2.5vl:3b": "vision", "llava:7b": "vision", "bge-m3": "embeddings", "whisper-large-v3": "transcript",
             "Systran/faster-distil-whisper-small.en": "transcript", "nvidia/parakeet-tdt-0.6b-v3": "transcript",
             "nvidia/canary-1b-flash": "transcript", "mistralai/Voxtral-Mini-3B-2507": "transcript",
             "UsefulSensors/moonshine-base": "transcript", "kyutai/stt-1b-en_fr": "transcript",
             "gpt-4o-mini-transcribe": "transcript", "ResembleAI/chatterbox": "tts", "hexgrad/Kokoro-82M": "tts",
             "kokoro": "tts", "ltx-video": "video", "flux.2-klein-4b": "image", "qwen2.5-coder:7b": "text"}
    assert {n: lm.kind_of(n) for n in names} == names
    assert lm._model("qwen2.5-coder:7b", "Ollama", "", "ollama", "text")["code"]
    assert not lm._model("llama3.2:3b", "Ollama", "", "ollama", "text")["code"]


@pytest.fixture
def harness_voice(monkeypatch):
    """Whisper `small` downloaded and chosen for dictation, Piper with one voice; transcription and speech faked."""
    from maxxing import tts, voice
    monkeypatch.setattr(voice, "local_installed", lambda: True)
    monkeypatch.setattr(voice, "model_present", lambda n: n == "small")
    monkeypatch.setattr(voice, "settings", lambda: {"engine": "local", "model": "small"})
    monkeypatch.setattr(tts, "installed_voices", lambda: ["fr_FR-tom-medium"])
    monkeypatch.setattr(tts, "piper_bin", lambda: Path(__file__))
    calls = []
    monkeypatch.setattr(lm, "harness_transcribe", lambda src, mid, lang, fmt: (
        calls.append((mid, lang, fmt, src.read_bytes())) or ({"text": "bonjour"}, "application/json")))
    monkeypatch.setattr(lm, "harness_speech", lambda text, v, speed, fmt: calls.append((text, v, fmt)) or b"RIFFwav")
    lm.forget()
    return calls


def test_the_voice_of_harness_is_listed_and_served_like_the_other_models(on, harness_voice):
    s = on.get("/api/local-models").json()
    own = {m["id"]: m for m in s["models"] if m["server"] == "harness"}
    assert set(own) == {"harness/whisper-small", "harness/piper"}
    assert own["harness/whisper-small"]["kind"] == "transcript" and own["harness/whisper-small"]["used"]
    assert own["harness/piper"]["kind"] == "tts" and own["harness/piper"]["voices"] == ["fr_FR-tom-medium"]
    assert {x["name"]: x["installed"] for x in s["suggestions"]}["harness/whisper-small"]
    assert any(x["source"] == "Harness" and x["count"] == 2 for x in s["servers"])
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    ids = [m["id"] for m in anon.get("/api/local-models/v1/models", headers=h).json()["data"]]
    assert "harness/piper" in ids
    r = anon.post("/api/local-models/v1/audio/transcriptions", headers=h,
                  data={"model": "whisper-1", "language": "fr"}, files={"file": ("a.ogg", b"OGG", "audio/ogg")})
    assert r.status_code == 200 and r.json() == {"text": "bonjour"}
    assert harness_voice[-1] == ("harness/whisper-small", "fr", "json", b"OGG")      # whisper-1: the chosen model
    r = anon.post("/api/local-models/v1/audio/speech", headers=h,
                  json={"model": "harness/piper", "input": "Salut", "voice": "alloy", "response_format": "wav"})
    assert r.status_code == 200 and r.content == b"RIFFwav" and r.headers["content-type"] == "audio/wav"
    assert anon.post("/api/local-models/v1/audio/speech", headers=h,
                     json={"model": "harness/piper", "input": "x", "response_format": "ogg"}).status_code == 400
    r = anon.post("/api/local-models/v1/chat/completions", headers=h, json={"model": "harness/piper", "messages": []})
    assert r.status_code == 400 and "audio/speech" in r.json()["error"]["message"]


def test_a_speech_format_that_is_not_a_text_is_refused(on, harness_voice):
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = TestClient(on.app, raise_server_exceptions=False)
    for fmt in (["wav"], {"wav": 1}):
        r = anon.post("/api/local-models/v1/audio/speech", headers=h,
                      json={"model": "harness/piper", "input": "x", "response_format": fmt})
        assert r.status_code == 400 and "response_format" in r.json()["error"]["message"]


def test_the_voice_of_harness_takes_a_few_requests_at_once(on, harness_voice, monkeypatch):
    from maxxing.api import local_models as gw
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    speak = lambda: anon.post("/api/local-models/v1/audio/speech", headers=h,  # noqa: E731
                              json={"model": "harness/piper", "input": "Salut", "response_format": "wav"})
    assert speak().status_code == 200 and gw._voice == 0               # the slot is given back
    monkeypatch.setattr(gw, "_voice", gw.MAX_VOICE)                   # every slot taken
    r = speak()
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded"


def test_a_transcription_goes_to_the_engine_that_has_the_model(on, localai):
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    r = _anon(on).post("/api/local-models/v1/audio/transcriptions", headers=h,
                       data={"model": "whisper-1"}, files={"file": ("a.wav", b"RIFF", "audio/wav")})
    assert r.status_code == 200 and r.json() == {"text": "from localai"}
    assert SEEN[-1]["type"].startswith("multipart/form-data") and b"RIFF" in SEEN[-1]["raw"]


def test_files_sent_at_once_are_capped(on, localai, monkeypatch):
    from maxxing.api import local_models as gw
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    send = lambda: anon.post("/api/local-models/v1/audio/transcriptions", headers=h,  # noqa: E731
                             data={"model": "whisper-1"}, files={"file": ("a.wav", b"RIFF", "audio/wav")})
    assert send().status_code == 200 and gw._uploads == 0             # the slot is given back
    monkeypatch.setattr(gw, "_uploads", gw.MAX_UPLOADS)               # every slot taken
    r = send()
    assert r.status_code == 429 and r.json()["error"]["code"] == "rate_limit_exceeded"
    r = anon.post("/api/local-models/v1/chat/completions", headers=h, json={"model": "llama3.2:3b", "messages": []})
    assert r.status_code == 200                                       # JSON requests are not capped


def test_no_install_download_or_remove_routes(on):
    assert on.post("/api/local-models/install", json={}).status_code in (404, 405)
    assert on.post("/api/local-models/pull", json={"name": "x"}).status_code in (404, 405)
    assert on.delete("/api/local-models/models/llama3.2:3b").status_code in (404, 405)


def test_the_gateway_relays_images_to_localai(on, localai):
    on.get("/api/local-models")
    value = on.get("/api/local-models/key").json()["value"]
    r = _anon(on).post("/api/local-models/v1/images/generations", headers={"Authorization": f"Bearer {value}"},
                       json={"model": "sd-1.5-ggml", "prompt": "a cat"})
    assert r.status_code == 200 and r.json()["model"] == "sd-1.5-ggml"
    assert SEEN[-1]["path"] == "/v1/images/generations"


def test_a_session_installs_the_voice_of_harness_from_the_shell(client, monkeypatch, capsys):
    """`maxxing voice install|tts-install|remove`: what the Dictation and Voice tabs ask a session to run."""
    from maxxing import cli, tts, voice
    done = []
    monkeypatch.setattr(voice, "local_installed", lambda: bool(done))
    monkeypatch.setattr(voice, "model_present", lambda n: ("model", n) in done)
    monkeypatch.setattr(voice, "_install_deps", lambda: done.append("deps"))
    monkeypatch.setattr(voice, "_download_subprocess", lambda n: done.append(("model", n)))
    assert cli.main(["voice", "install", "base"]) == 0
    assert done == ["deps", ("model", "base")] and "harness/whisper-base" in capsys.readouterr().out
    assert cli.main(["voice", "install", "base"]) == 0 and done == ["deps", ("model", "base")]   # nothing twice
    assert cli.main(["voice", "tts-install", "nope"]) == 2 and "unknown voice" in capsys.readouterr().err
    monkeypatch.setattr(tts, "install", lambda v: tts._install.update(state="done") or {"voices": v or ["fr_FR-tom-medium"]})
    assert cli.main(["voice", "tts-install"]) == 0 and "fr_FR-tom-medium" in capsys.readouterr().out


class FakeOddDevice(BaseHTTPRequestHandler):
    """A device's model server that answers JSON that is not an object."""
    body = b"[1]"

    def log_message(self, *a):
        pass

    def _send(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(self.body)))
        self.end_headers()
        self.wfile.write(self.body)

    do_GET = do_POST = _send


@pytest.mark.parametrize("body", [b"[1]", b'"x"', b"3"])
def test_a_device_answering_odd_json_never_hides_the_other_models(ollama, monkeypatch, body):
    """(ver or {}).get on a list raised AttributeError inside the gather: the whole discovery failed, the Local models
    page was a 500 and no model was served while that device was online."""
    import asyncio
    import httpx
    FakeOddDevice.body = body
    odd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOddDevice)
    threading.Thread(target=odd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{odd.server_port}"
    devs = [{"device": "dev_0123abcd", "name": "laptop", "server": s, "source": f"laptop · {s}", "base": base}
            for s in ("ollama", "localai")]

    async def device_servers():
        return devs
    monkeypatch.setattr(lm, "device_servers", device_servers)
    monkeypatch.setattr(lm, "client", lambda timeout, found=None: httpx.AsyncClient(timeout=timeout))
    try:
        data = asyncio.run(lm.discover(fresh=True))
    finally:
        odd.shutdown()
        lm.forget()
    assert [m for m in data["models"] if m["server"] == "ollama" and not m["id"].startswith("laptop/")]
    assert [s["ok"] for s in data["servers"] if s.get("device")] == [False, False]


def test_a_model_of_a_device_gone_offline_never_goes_to_the_system_dns(on, monkeypatch):
    """A device's model still in the 5 s list but its computer offline: no transport was mounted, so the request went to
    http://device-<id>-<port>.invalid through the system resolver (the id leaked, a search domain could answer)."""
    import socket
    on.get("/api/local-models")
    key = on.get("/api/local-models/key").json()["value"]
    m = {"id": "laptop/llama3", "server": "ollama", "base": "http://device-dev_0123abcd-11434.invalid",
         "device": "dev_0123abcd", "upstream": "llama3"}

    async def route(model):
        return m if model == "laptop/llama3" else None

    async def device_servers():
        return []
    resolved = []
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: resolved.append(host) or real(host, *a, **k))
    monkeypatch.setattr(lm, "route", route)
    monkeypatch.setattr(lm, "device_servers", device_servers)
    r = _anon(on).post("/api/local-models/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                       json={"model": "laptop/llama3", "messages": []})
    assert r.status_code == 503 and r.json()["error"]["code"] == "device_offline"
    assert not [h for h in resolved if "invalid" in str(h)]


@pytest.mark.parametrize("caps_body,tags_body", [
    ({"data": None}, {"models": None}),
    ({"data": 5}, {"models": 5}),
    ({"data": [{"id": "m1", "capabilities": 5}]}, {"models": "x"}),
])
def test_odd_model_lists_from_a_server_never_break_the_discovery(caps_body, tags_body):
    """data / models / capabilities that are not lists (null, a number, a text): read as empty, the models of
    /v1/models still listed and kinded by their names."""
    import asyncio
    import httpx

    def answer(req):
        path = req.url.path
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "m1"}, {"id": "nomic-embed"}]})
        if path == "/v1/models/capabilities":
            return httpx.Response(200, json=caps_body)
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.9"})
        if path == "/api/tags":
            return httpx.Response(200, json=tags_body)
        return httpx.Response(200, json={})

    async def go():
        async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as cl:
            return (await lm._openai(cl, "http://srv", "srv"), await lm._ollama(cl, "http://oll", "Ollama"))
    models, (info, ollama_models) = asyncio.run(go())
    assert {m["id"]: m["kind"] for m in models} == {"m1": "text", "nomic-embed": "embeddings"}
    assert info["running"] and ollama_models == []
    assert lm.kind_of("m1", 5) == "text"


def test_the_login_of_an_added_engine_never_reaches_key_holders(on, localai, monkeypatch):
    monkeypatch.setattr(lm, "PROBE_PORTS", {})
    url = f"http://admin:S3CRET@127.0.0.1:{localai.server_port}"
    assert on.put("/api/local-models/backends", json={"urls": [url]}).status_code == 200
    on.get("/api/local-models")
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    anon = _anon(on)
    r = anon.get("/api/local-models/v1/models", headers=h)
    owned = {m["id"]: m["owned_by"] for m in r.json()["data"]}
    assert owned["sd-1.5-ggml"] == f"http://127.0.0.1:{localai.server_port}"
    assert "S3CRET" not in r.text and "S3CRET" not in anon.get("/api/local-models/v1/models/sd-1.5-ggml", headers=h).text
    localai.shutdown()
    localai.server_close()
    r = anon.post("/api/local-models/v1/images/generations", headers=h, json={"model": "sd-1.5-ggml"})
    assert r.status_code == 502 and "S3CRET" not in r.text and "admin" not in r.text


def test_a_damaged_keys_file_is_kept_before_it_is_written_again(on):
    on.get("/api/local-models")
    on.post("/api/local-models/keys", json={"name": "laptop"})
    path = config.STATE / "local_models.json"
    path.write_bytes(path.read_bytes()[:-5])                      # cut by a full disk
    assert on.get("/api/local-models").status_code == 200
    [copy] = config.damaged_copies(path)
    assert b"laptop" in copy.read_bytes() and copy.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("keys", [None, "x", [{"name": "no id"}, 3, None], [{"id": "d1", "default": True}],
                                  [{"id": "d1", "default": True, "hash": 7}], [{"id": "d1", "default": True, "hash": "é" * 64}]])
def test_an_odd_keys_entry_never_breaks_the_page_or_the_gateway(on, keys):
    path = config.STATE / "local_models.json"
    path.write_text(json.dumps({"keys": keys}))
    assert lm.check_key(lm.KEY_PREFIX + "x") is None
    assert lm.default_key_value() == ""
    assert on.get("/api/local-models").status_code == 200
    h = {"Authorization": f"Bearer {on.get('/api/local-models/key').json()['value']}"}
    assert _anon(on).get("/api/local-models/v1/models", headers=h).status_code == 200


@pytest.mark.parametrize("raw, want", [("http://10.0.0.5:8080", ["http://10.0.0.5:8080"]), ({"a": 1}, []), (5, []),
                                       (["http://a:1", 3], ["http://a:1"])])
def test_engines_written_by_hand_are_read_as_a_list(client, raw, want):
    config.update_config(local_models_backends=raw)
    assert lm.backends() == want


def test_calls_at_once_share_one_scan_and_devices_are_scanned_with_the_engines(monkeypatch):
    import asyncio
    import time as _time
    scans = []

    async def slow(*a, **k):
        await asyncio.sleep(0.3)
        return None

    async def ollama(*a, **k):
        scans.append(1)
        await asyncio.sleep(0.3)
        return {"installed": False, "running": False, "version": "", "url": "x"}, []

    async def devs():
        return [{"name": "pc", "device": "d1", "server": "openai", "base": "http://pc", "source": "PC"}]
    monkeypatch.setattr(lm, "_ollama", ollama)
    monkeypatch.setattr(lm, "_openai", slow)
    monkeypatch.setattr(lm, "_device", slow)
    monkeypatch.setattr(lm, "device_servers", devs)
    monkeypatch.setattr(lm, "client", lambda *a, **k: __import__("httpx").AsyncClient())
    monkeypatch.setattr(lm, "harness_models", lambda: [])
    lm.forget()

    async def run():
        t = _time.monotonic()
        out = await asyncio.gather(*[lm.discover() for _ in range(10)])
        return _time.monotonic() - t, out
    took, out = asyncio.run(run())
    lm.forget()
    assert len(scans) == 1 and all(o is out[0] for o in out)
    assert took < 0.55
