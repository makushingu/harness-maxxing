"""Local models: discovery (a fake Ollama, a fake LocalAI), keys, the public gateway (auth, routing, streaming), the
page routes."""
import json
import threading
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
        SEEN.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization"),
                     "key": self.headers.get("x-api-key")})
        if self.path == "/v1/chat/completions" and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for word in ("Hel", "lo"):
                self.wfile.write(f"data: {json.dumps({'choices': [{'delta': {'content': word}}]})}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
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
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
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


def test_backends_are_checked_and_listed(on):
    assert on.put("/api/local-models/backends", json={"urls": ["ftp://x"]}).status_code == 400
    r = on.put("/api/local-models/backends", json={"urls": ["http://127.0.0.1:9/v1/", "http://127.0.0.1:9"]})
    assert r.json()["backends"] == ["http://127.0.0.1:9"]
    servers = on.get("/api/local-models").json()["servers"]
    added = [s for s in servers if s["added"]]
    assert added == [{"source": "http://127.0.0.1:9", "base": "http://127.0.0.1:9", "ok": False, "count": 0,
                      "added": True}]


def test_the_page_says_what_each_model_does_and_shows_the_voice_of_harness(on, localai):
    s = on.get("/api/local-models").json()
    kinds = {m["id"]: m["kind"] for m in s["models"]}
    assert kinds == {"llama3.2:3b": "text", "nomic-embed-text:latest": "embeddings", "sd-1.5-ggml": "image",
                     "whisper-1": "voice"}
    assert [x["source"].split(" (")[0] for x in s["servers"]] == ["Ollama", "LocalAI"]
    assert set(s["voice"]) == {"dictation", "reading"}
    sugg = {x["name"]: x for x in s["suggestions"]}
    assert sugg["llama3.2:3b"]["installed"] and sugg["sd-1.5-ggml"]["installed"] and sugg["nomic-embed-text"]["installed"]
    assert not sugg["qwen3:4b"]["installed"] and {x["kind"] for x in s["suggestions"]} == {"text", "embeddings", "image"}
    assert lm.suggestions(4.0, set())[0]["fits"] and not [x for x in lm.suggestions(4.0, set()) if x["name"] == "qwen3:8b"][0]["fits"]
    assert "install" not in s and "pulls" not in s                 # installing is a session's job, never this API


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
