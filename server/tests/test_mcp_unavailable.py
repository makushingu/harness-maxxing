"""With no MCP store (no engine keeps one), the /api/mcp routes still load and answer with the reason."""
from __future__ import annotations

import importlib
import sys

import pytest

import maxxing
from maxxing import api, engines


@pytest.fixture
def nostore(monkeypatch):
    for name in ("maxxing.mcp", "maxxing.api.mcp"):   # loaded first: what monkeypatch removes below it restores
        importlib.import_module(name)
    def refuse():
        raise engines.McpUnavailable("no engine keeps MCP servers here")
    monkeypatch.setattr(engines, "mcp_store", refuse)
    for name in ("maxxing.mcp", "maxxing.api.mcp"):   # imported again, without a store (restored afterwards)
        monkeypatch.delitem(sys.modules, name, raising=False)
    monkeypatch.delattr(maxxing, "mcp", raising=False)
    monkeypatch.delattr(api, "mcp", raising=False)


def test_mcp_routes_answer_with_the_reason_without_a_store(nostore, client):
    r = client.get("/api/mcp")
    assert r.status_code == 503, r.text
    assert r.json() == {"error": "mcp_unavailable", "message": "no engine keeps MCP servers here"}
    r = client.post("/api/mcp/login/abc", json={"redirect": "http://localhost/cb?code=x"})
    assert r.status_code == 503, r.text
    r = client.post("/api/mcp/login/abc", json={"redirect": "x" * 8193})
    assert r.status_code == 422, r.text
