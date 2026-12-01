"""What is Kimi Code's and DeepSeek Harness's own (their config, their environment, their install) and the shared ACP
half (engines/acp.py). What every engine must do is tests/test_engine_conformance.py."""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from maxxing.engines import acp, contract, deepseek_harness as dsh, helper, kimi

TESTS = Path(__file__).parent


def _run(mx, engine: str, text: str, thread: str = "t-1", **spec) -> tuple[list[dict], dict, subprocess.CompletedProcess]:
    """One message through the engine's helper (a real subprocess, its fake CLI): (events, the fake's last call)."""
    fake = {"kimi": ("MAXXING_KIMI_BIN", "fake_kimi.py", "FAKE_KIMI_DIR"),
            "deepseek-harness": ("MAXXING_DEEPSEEK_HARNESS_BIN", "fake_dsh.py", "FAKE_DSH_DIR")}[engine]
    store = mx["tmp"] / f"fake-{engine}"
    store.mkdir(exist_ok=True)
    (TESTS / fake[1]).chmod(0o755)
    prices = mx["tmp"] / "prices.json"
    prices.write_text(json.dumps({"data": [{"id": "deepseek/deepseek-v4.1-flash", "pricing": {
        "prompt": "0.000004", "completion": "0.00002"}}]}))
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread=thread, stream=False, **spec))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", engine], input=start + contract.cmd_message(text),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]), fake[0]: str(TESTS / fake[1]),
                            fake[2]: str(store), "OPENROUTER_API_KEY": "sk-or-turn",
                            "MAXXING_PRICES_URL": prices.as_uri()})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert all(not contract.check(e) for e in evs), [contract.check(e) for e in evs]
    try:
        call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    except OSError:
        call = {}
    return evs, call, p


# ---- Kimi Code (ACP) ----------------------------------------------------------------------------------------------
def test_kimi_gets_its_model_by_environment_its_own_home_and_the_folders_memory(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _run(mx, "kimi", "hello", system="Be brief.")
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == ["acp"] and "hello" not in " ".join(call["argv"])          # the message is not in `ps`
    assert call["mode"] == "yolo" and not call["loaded"]
    assert call["model"] == {"KIMI_MODEL_NAME": "moonshotai/kimi-k2.7-code", "KIMI_MODEL_PROVIDER_TYPE": "openai",
                             "KIMI_MODEL_BASE_URL": "https://openrouter.ai/api/v1",
                             "KIMI_MODEL_API_KEY": "sk-or-turn", "KIMI_MODEL_MAX_CONTEXT_SIZE": "262144"}
    assert call["home"] == str(mx["state"] / "engines" / "kimi" / "homes" / "t-1")
    assert "MANGO" in call["instructions"] and "Be brief." in call["instructions"]
    assert "sk-or-turn" not in "".join(f.read_text(errors="replace") for f in Path(call["home"]).rglob("*")
                                       if f.is_file())                              # the key is never written
    # what its protocol does not say is not invented: no cost, the usage is the context it ended with
    res = evs[-1]
    assert res["cost_kind"] == "none" and "cost_usd" not in res and res["usage"]["input"] == 12130
    assert res["context_window"] == 262144
    assert [e["type"] for e in evs] == ["init", "thinking", "assistant", "usage", "result"]
    assert evs[2]["text"] == "Fake Kimi answer to: hello" and evs[1]["text"] == "Thinking about it."


def test_kimi_goes_on_in_its_session_and_two_threads_never_share_a_home(mx):
    _run(mx, "kimi", "hello", thread="t-a")
    evs, call, _ = _run(mx, "kimi", "again", thread="t-a", fresh=False)
    assert call["loaded"] and evs[-1]["ok"]
    assert [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake Kimi answer to: again"]   # no replayed history
    _, other, _ = _run(mx, "kimi", "hello", thread="t-b")
    assert other["home"] != call["home"]


def test_a_short_internal_call_of_kimi_is_refused_what_it_must_ask_for(mx):
    evs, call, _ = _run(mx, "kimi", "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["mode"] == "default" and call["asked"] and call["allowed"] is False
    assert not (mx["ws"] / "fake.txt").exists()
    assert [e["is_error"] for e in evs if e["type"] == "tool_result"] == [True]
    assert call["instructions"] == "Title only."
    assert not Path(call["home"]).exists()                                           # nothing is kept of it


def test_kimi_says_a_provider_error_and_an_answer_cut_short(mx):
    evs, _, p = _run(mx, "kimi", "FAIL now")
    res = evs[-1]
    assert not res["ok"] and res["stop_reason"] == "error" and "Invalid API key" in res["errors"][0]
    assert any(e["type"] == "assistant" and e.get("error") for e in evs) and p.returncode == 1
    evs, _, _ = _run(mx, "kimi", "NOEND", thread="t-2")
    assert not evs[-1]["ok"] and "without a result" in evs[-1]["errors"][0]


def test_acp_servers_and_tool_kinds():
    got = acp.servers({"notes": {"type": "local", "command": ["npx", "notes-mcp"], "environment": {"K": "v"}},
                       "api": {"type": "remote", "url": "https://x.example.com/mcp", "headers": {"A": "b"}},
                       "old": {"type": "remote", "url": "https://x.example.com/sse"}})
    assert got == [{"name": "notes", "command": "npx", "args": ["notes-mcp"], "env": [{"name": "K", "value": "v"}]},
                   {"type": "http", "name": "api", "url": "https://x.example.com/mcp",
                    "headers": [{"name": "A", "value": "b"}]},
                   {"type": "sse", "name": "old", "url": "https://x.example.com/sse", "headers": []}]
    assert set(acp.KINDS.values()) <= set(contract.TOOL_KINDS)
    for mod in (kimi, dsh):
        assert {k for k, _ in mod.TOOLS.values()} <= set(contract.TOOL_KINDS)


# ---- DeepSeek Harness ---------------------------------------------------------------------------------------------
def test_dsh_gets_its_route_in_a_patch_its_home_and_an_estimated_cost(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _run(mx, "deepseek-harness", "TOOL please", add_dirs=["/srv/data"])
    res = evs[-1]
    assert res["ok"] and res["cost_kind"] == "estimated", (evs, p.stderr)
    a = call["argv"]
    assert a[:2] == ["headless", "--json"] and a[a.index("--permission-mode") + 1] == "danger-full-access"
    assert a[a.index("--approval-policy") + 1] == "never" and a[a.index("--add-dir") + 1] == "/srv/data"
    assert "TOOL please" not in a and call["prompt"] == "TOOL please"
    assert call["home"] == str(mx["state"] / "engines" / "deepseek-harness" / "homes" / "t-1")
    assert "MANGO" in call["instructions"]
    assert ("apiKeyEnv: OPENROUTER_API_KEY" in call["patch"] and "sk-or-turn" not in call["patch"]
            and 'baseURL: "https://openrouter.ai/api/v1"' in call["patch"]
            and '- id: "deepseek/deepseek-v4.1-flash"' in call["patch"] and "id: agent-default-model" in call["patch"])
    # two model steps: each one's usage, then what it said; the cost is the tokens at list prices
    assert [e["type"] for e in evs] == ["init", "usage", "thinking", "tool_use", "tool_result", "usage", "assistant",
                                        "result"]
    assert res["usage"] == {"input": 2262, "output": 99, "cache_read": 5760, "cache_write": 0}
    assert res["cost_usd"] == pytest.approx((2262 + 5760) * 0.000004 + 99 * 0.00002)
    use = next(e for e in evs if e["type"] == "tool_use")
    assert use["kind"] == "write" and use["paths"] == [str(mx["ws"] / "fake.txt")]


def test_a_short_internal_call_of_dsh_is_read_only_and_keeps_nothing(mx):
    _, call, _ = _run(mx, "deepseek-harness", "hello", ephemeral=True, only_kinds=[], instructions="Title only.")
    a = call["argv"]
    assert a[a.index("--permission-mode") + 1] == "read-only" and call["instructions"] == "Title only."
    assert not Path(call["home"]).exists()


def test_dsh_says_a_provider_error_once_and_an_answer_cut_short(mx):
    evs, _, p = _run(mx, "deepseek-harness", "FAIL now")
    res = evs[-1]
    assert not res["ok"] and res["stop_reason"] == "error" and len(res["errors"]) == 1 and "AUTH" in res["errors"][0]
    assert p.returncode == 1
    evs, _, _ = _run(mx, "deepseek-harness", "NOEND", thread="t-2")
    assert not evs[-1]["ok"] and "without a result" in evs[-1]["errors"][0]


def test_dsh_uses_a_node_recent_enough_or_its_own(mx, monkeypatch, tmp_path):
    monkeypatch.delenv("MAXXING_DEEPSEEK_HARNESS_BIN", raising=False)
    monkeypatch.setattr(dsh.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(helper, "node_version", lambda node: (22, 3, 0))
    assert dsh.node() is None and dsh.binary() is None and dsh.version() is None      # too old: not usable
    monkeypatch.setattr(helper, "node_version", lambda node: (24, 9, 0))
    assert dsh.node() == "/usr/bin/node"
    own = dsh.home() / "node" / "bin"
    own.mkdir(parents=True)
    (own / "node").write_text("#!/bin/sh\n")
    assert dsh.node() == str(own / "node")                                            # its own download first
    assert dsh.command("/x/lib/bin.js") == [str(own / "node"), "/x/lib/bin.js"]
    assert dsh.command("/x/fake_dsh.py") == [sys.executable, "/x/fake_dsh.py"]


def test_dsh_downloads_node_only_with_the_published_checksum(mx, monkeypatch, tmp_path):
    system, arch = helper.machine()
    name = f"node-v{dsh.NODE_PIN}-{system}-{arch}"
    dist = tmp_path / "dist" / f"v{dsh.NODE_PIN}"
    dist.mkdir(parents=True)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:xz") as t:
        data = b"#!/bin/sh\necho v24.23.0\n"
        ti = tarfile.TarInfo(f"{name}/bin/node")
        ti.size, ti.mode = len(data), 0o755
        t.addfile(ti, io.BytesIO(data))
    (dist / f"{name}.tar.xz").write_bytes(buf.getvalue())
    monkeypatch.setattr(dsh, "NODE_DIST", (tmp_path / "dist").as_uri())
    (dist / "SHASUMS256.txt").write_text(f"{'0' * 64}  {name}.tar.xz\n")
    ok, msg = dsh.install_node()
    assert not ok and "checksum" in msg and not (dsh.home() / "node").exists()
    assert not list(dsh.home().glob("*.tar.xz"))
    (dist / "SHASUMS256.txt").write_text(f"{hashlib.sha256(buf.getvalue()).hexdigest()}  {name}.tar.xz\n")
    ok, msg = dsh.install_node()
    assert ok and msg == dsh.NODE_PIN and os.access(dsh.home() / "node" / "bin" / "node", os.X_OK)


def test_the_two_engines_are_listed_as_beta_with_what_they_need(mx):
    from maxxing import config, engines, vault
    assert list(engines.registry())[-2:] == ["kimi", "deepseek-harness"] and not engines.problems()
    for eid, mod in (("kimi", kimi), ("deepseek-harness", dsh)):
        caps = engines.caps(eid)
        assert caps["status"] == "beta" and caps["rules"] == "sandbox" and caps["models"] == "provider"
        assert mod.info(config.load_config(), set())["needs"] == ["install", "key"]
    assert engines.unsupported("kimi", budget=True, model="")              # no cost: a budget is refused, said
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}})
    assert kimi.info(config.load_config(), set())["needs"] == ["install"]
