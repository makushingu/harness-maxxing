"""Antigravity (`agy acp`) on the shared fake ACP agent (tests/fake_antigravity.py): what is its own - the key it reads
(GEMINI_API_KEY, selected by `authenticate`), its flag that asks nothing, its home, its model chosen after the session
opens, its tool names, where it says its tokens, its install. What every engine must do is in
tests/test_engine_conformance.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from maxxing.engines import acp, antigravity, contract

TESTS = Path(__file__).parent
PRICES = {"google/gemini-3.8-flash": ("0.000001", "0.00001", "0.0000005")}      # prompt, completion, cache read
MODEL = "gemini/gemini-3.8-flash-medium"


def _run(mx, text: str, thread: str = "t-1", env: dict | None = None, **spec):
    """One message through the helper (a real subprocess, its fake CLI): (events, the fake's last call, process)."""
    store = mx["tmp"] / "fake-antigravity"
    store.mkdir(exist_ok=True)
    (TESTS / "fake_antigravity.py").chmod(0o755)
    prices = mx["tmp"] / "prices.json"
    prices.write_text(json.dumps({"data": [{"id": m, "pricing": {"prompt": p, "completion": c, "input_cache_read": r}}
                                           for m, (p, c, r) in PRICES.items()]}))
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread=thread, stream=False, **spec))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", "antigravity"], input=start + contract.cmd_message(text),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]),
                            "MAXXING_ANTIGRAVITY_BIN": str(TESTS / "fake_antigravity.py"),
                            "FAKE_ANTIGRAVITY_DIR": str(store), "GEMINI_API_KEY": "key-of-the-turn",
                            "MAXXING_PRICES_URL": prices.as_uri(), **(env or {})})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert all(not contract.check(e) for e in evs), [contract.check(e) for e in evs]
    try:
        call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    except OSError:
        call = {}
    return evs, call, p


def _models(mx) -> list[str]:
    f = mx["tmp"] / "fake-antigravity" / "models.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_antigravity_reads_its_key_selects_its_method_has_its_own_home_and_prices_its_tokens(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    server = {"GOOGLE_API_KEY": "google-of-the-server", "GEMINI_BASE_URL": "https://elsewhere.example.com",
              "GOOGLE_GENAI_USE_VERTEXAI": "true"}
    evs, call, p = _run(mx, "hello", system="Be brief.", env=server)
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    # it asks nothing by its flag; its Google sign-in is never selected; its telemetry is off
    home = str(mx["state"] / "engines" / "antigravity" / "homes" / "t-1")
    assert call["argv"] == ["acp", "--gemini-dir", home, "--disable-telemetry", "--dangerously-skip-permissions"]
    assert call["yolo"] and "HOME" not in call["env"]                # its data are moved by its flag, not the turn's HOME
    assert call["auth"] == "gemini-api-key" and not call["loaded"]
    assert call["env"] == {"GEMINI_API_KEY": "key-of-the-turn", "AGY_CLI_DISABLE_AUTO_UPDATE": "true"}   # no other Google one
    assert call["home"] == home
    assert "MANGO" in call["instructions"] and "Be brief." in call["instructions"]      # <its home>/AGENTS.md
    assert _models(mx) == ["gemini-3.8-flash-medium"]                # the model of the session, then the prompt
    kept = "".join(f.read_text(errors="replace") for f in Path(call["home"]).rglob("*") if f.is_file())
    assert "key-of-the-turn" not in kept                             # the key is never written
    # the tokens of the turn are in the prompt's reply (the cached ones apart from the input), priced at list prices
    res = evs[-1]
    assert res["usage"] == {"input": 12130, "output": 40, "cache_read": 100, "cache_write": 0}
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == round(12130 * 1e-6 + 100 * 5e-7 + 40 * 1e-5, 6)
    assert [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake antigravity answer to: hello"]
    assert next(e for e in evs if e["type"] == "init")["model"] == MODEL
    assert res["context_window"] == 1_048_576


def test_antigravity_names_its_tools_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _run(mx, "TOOL please", thread="t-a")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("write_file", "write") and use["paths"] == [str(mx["ws"] / "fake.txt")]
    assert use["input"] == {"file_path": str(mx["ws"] / "fake.txt"), "content": "hi\n"} and not call["asked"]
    evs, call, _ = _run(mx, "SHELL: echo hello_shell", thread="t-b")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"], use["input"]["command"]) == ("run_command", "shell", "echo hello_shell")
    evs, call, _ = _run(mx, "again", thread="t-a", fresh=False)
    assert call["loaded"] and _models(mx)[-1] == "gemini-3.8-flash-medium"      # a load forgets the model: asked again
    (mx["tmp"] / "fake-antigravity" / "forget").write_text("")
    evs, _, p = _run(mx, "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_its_mcp_tools_and_its_steps_reach_harness_as_what_they_are():
    t = acp.Turn.__new__(antigravity.Turn)
    t.mcp = {"tiny-server": {"command": ["x"]}, "tiny": {"command": ["y"]}}
    assert t.tool("mcp_tiny_codeword", "other", {"toolSummary": "s"}) == ("mcp", {"toolSummary": "s"}, "tiny")
    assert t.tool("mcp_tiny_server_codeword", "other", {})[2] == "tiny-server"       # the longest name wins
    assert t.tool("mcp_other_tool", "other", {}) == ("other", {}, "")                # not a server of this turn
    kind, inp, _ = t.tool("update_steps", "other", {"steps": [{"status": "done", "title": "a"},
                                                              {"status": "in_progress", "title": "b"}]})
    assert kind == "todo" and inp == {"todos": [{"content": "a", "status": "pending"},
                                                {"content": "b", "status": "in_progress"}]}
    assert {k for k, _ in antigravity.TOOLS.values()} <= set(contract.TOOL_KINDS)


def test_a_short_internal_call_of_antigravity_is_refused_what_it_asks_and_keeps_its_model(mx):
    evs, call, _ = _run(mx, "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.",
                        model="gemini/gemini-3.7-flash-low")
    assert call["argv"][-1] == "--disable-telemetry" and not call["yolo"]        # it would ask: nobody allows
    assert call["asked"] and call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only." and not Path(call["home"]).exists()
    assert _models(mx) == ["gemini-3.7-flash-low"]                   # the small model, not the session's default one


def test_a_model_it_does_not_offer_or_a_key_that_is_not_for_it_ends_as_an_error(mx):
    evs, _, p = _run(mx, "hello", thread="t-1", model="gemini/gemini-9-nope-low")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1
    assert "gemini-9-nope-low" in " ".join(evs[-1]["errors"]) and not any(e["type"] == "assistant" and "answer" in e["text"]
                                                                          for e in evs)
    # a model of another provider gets no Gemini key: it says so itself, nothing runs on a key it was not meant for
    evs, call, _ = _run(mx, "hello", thread="t-2", model="openrouter/acme/some-model")
    assert not evs[-1]["ok"] and "Authentication required" in " ".join(evs[-1]["errors"])
    (mx["tmp"] / "fake-antigravity" / "providererror").write_text("")      # a wrong key: said as an answer, not an error
    evs, _, p = _run(mx, "hello", thread="t-4")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and "API key not valid" in evs[-1]["errors"][0]
    (mx["tmp"] / "fake-antigravity" / "providererror").unlink()
    evs, _, p = _run(mx, "FAIL now", thread="t-3")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1


def test_antigravity_installs_a_pinned_download_only_when_its_checksum_matches(mx, monkeypatch):
    import io
    import tarfile
    from maxxing.engines import helper
    monkeypatch.setattr(helper, "machine", lambda: ("linux", "riscv64"))
    ok, msg = antigravity.install()
    assert not ok and "not available for this platform" in msg
    assert not antigravity.install("0.0.1")[0]
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        data = b"#!/bin/sh\necho 1.5.21\n"
        info = tarfile.TarInfo("antigravity")
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    import urllib.request
    monkeypatch.setattr(helper, "machine", lambda: ("linux", "x64"))
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(buf.getvalue()))
    ok, msg = antigravity.install()
    assert not ok and "checksum" in msg and not (antigravity.home() / "bin" / "agy").exists()
    import hashlib
    monkeypatch.setitem(antigravity.BUILDS, ("linux", "x64"),
                        ("https://example.com/agy.tar.gz", hashlib.sha512(buf.getvalue()).hexdigest()))
    assert antigravity.install() == (True, antigravity.PIN)
    assert (antigravity.home() / "bin" / "agy").read_bytes() == data and os.access(antigravity.home() / "bin" / "agy",
                                                                                    os.X_OK)
    assert all(len(h) == 128 for _, h in antigravity.BUILDS.values())


def test_antigravity_is_a_beta_engine_that_needs_a_gemini_key(mx):
    from maxxing import config, engines, vault
    assert "antigravity" not in engines.problems()
    caps = engines.caps("antigravity")
    assert caps["status"] == "beta" and caps["vendor"] == "Google" and not caps["images"] and not caps["approvals"]
    assert antigravity.DEFAULT_MODEL in antigravity.models() and antigravity.PROVIDERS == ("gemini",)
    assert antigravity.priced(MODEL) == "google/gemini-3.8-flash" and antigravity.priced("gemini/gemini-4-neon-high") \
        == "google/gemini-4-neon"
    assert antigravity.info(config.load_config(), set())["needs"] == ["install", "key"]
    vault.put("MY_GEMINI", "key-of-the-test")
    config.update_config(providers={"gemini": {"key": "MY_GEMINI"}})
    assert "key" not in antigravity.info(config.load_config(), set())["needs"]
