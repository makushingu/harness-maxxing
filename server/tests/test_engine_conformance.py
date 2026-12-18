"""What every engine must do: the scenarios of `engine_scenarios.py` (read its docstring), run here for the shipped
engines, the two templates of docs/dev (the 4th and 5th engine, dropped in a test workspace as a stranger would) and
any engine named by $MAXXING_ENGINE_CONFORMANCE (a list of engine folders holding a `conformance.json`).

A user tests an engine of their own with `maxxing engines test <id-or-folder>`, the same scenarios without pytest.

HOW TO ADD A SHIPPED ENGINE TO THE SUITE
  1. write its fake CLI in tests/ (it prints what the real one prints; a prompt word may drive it: SLOW, TOOL...,
     and a file `forget` in its folder makes it answer "unknown thread" on resume);
  2. add one dict to `ENGINES` (the fields: engine_scenarios.py docstring). An engine of a folder with a
     `conformance.json` is declared by that file instead (`engine_scenarios.load`).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from maxxing import config, engines, vault

import engine_scenarios as S
from engine_scenarios import NotApplicable, calls_of as _calls_of, forget_by_marker

TESTS = Path(__file__).parent
DOCS = TESTS.parents[1] / "docs" / "dev"


# ---- the engines under test ---------------------------------------------------------------------------------------
def _setup_claude(mx, mp) -> None:
    pass                                                  # the `mx` fixture already points at tests/fake_claude.py


def _setup_opencode(mx, mp) -> None:
    mp.setenv("MAXXING_OPENCODE_BIN", str(TESTS / "fake_opencode.py"))
    mp.setenv("FAKE_OPENCODE_DIR", str(mx["tmp"] / "fake-opencode"))
    (mx["tmp"] / "fake-opencode").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-opencode"))


def _setup_codex(mx, mp) -> None:
    (TESTS / "fake_codex.py").chmod(0o755)
    mp.setenv("MAXXING_CODEX_BIN", str(TESTS / "fake_codex.py"))
    mp.setenv("FAKE_CODEX_DIR", str(mx["tmp"] / "fake-codex"))
    (mx["tmp"] / "fake-codex").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-codex"))
    prices = mx["tmp"] / "prices.json"                    # OpenRouter's catalogue, offline
    prices.write_text(json.dumps({"data": [{"id": "openai/gpt-6.2-sol", "pricing": {
        "prompt": "0.000004", "completion": "0.00002"}}]}))
    mp.setenv("MAXXING_CODEX_PRICES_URL", prices.as_uri())
    from maxxing.engines import codex
    mp.setattr(codex, "PRICES_URL", prices.as_uri())
    mp.setattr(codex, "_models", {"at": 0.0, "list": []})


def _setup_kimi(mx, mp) -> None:
    (TESTS / "fake_kimi.py").chmod(0o755)
    mp.setenv("MAXXING_KIMI_BIN", str(TESTS / "fake_kimi.py"))
    mp.setenv("FAKE_KIMI_DIR", str(mx["tmp"] / "fake-kimi"))
    (mx["tmp"] / "fake-kimi").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-kimi"))


def _setup_dsh(mx, mp) -> None:
    (TESTS / "fake_dsh.py").chmod(0o755)
    mp.setenv("MAXXING_DEEPSEEK_HARNESS_BIN", str(TESTS / "fake_dsh.py"))
    mp.setenv("FAKE_DSH_DIR", str(mx["tmp"] / "fake-dsh"))
    (mx["tmp"] / "fake-dsh").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-dsh"))
    prices = mx["tmp"] / "list-prices.json"                # OpenRouter's catalogue, offline
    prices.write_text(json.dumps({"data": [{"id": "deepseek/deepseek-v4.1-flash", "pricing": {
        "prompt": "0.000004", "completion": "0.00002"}}]}))
    mp.setenv("MAXXING_PRICES_URL", prices.as_uri())
    from maxxing.engines import pricelist
    mp.setattr(pricelist, "URL", prices.as_uri())
    mp.setattr(pricelist, "_mem", {"at": 0.0, "models": None, "failed": 0.0})


def _activate_gemini(mx) -> None:
    vault.put("MY_GEMINI", "gemini-test")
    config.update_config(providers={"gemini": {"key": "MY_GEMINI"}}, engine="antigravity")


def _setup_acp(name: str, model: str):
    """An engine on the shared fake ACP agent (tests/fake_acp.py): its fake, its folder, its model's list price."""
    def setup(mx, mp) -> None:
        (TESTS / f"fake_{name}.py").chmod(0o755)
        mp.setenv(f"MAXXING_{name.upper()}_BIN", str(TESTS / f"fake_{name}.py"))
        store = mx["tmp"] / f"fake-{name}"
        mp.setenv(f"FAKE_{name.upper()}_DIR", str(store))
        store.mkdir(exist_ok=True)
        mp.setenv("MAXXING_SANDBOX_WRITABLE", str(store))
        prices = mx["tmp"] / "list-prices.json"            # OpenRouter's catalogue, offline
        prices.write_text(json.dumps({"data": [{"id": model, "pricing": {"prompt": "0.000004",
                                                                         "completion": "0.00002"}}]}))
        mp.setenv("MAXXING_PRICES_URL", prices.as_uri())
        from maxxing.engines import pricelist
        mp.setattr(pricelist, "URL", prices.as_uri())
        mp.setattr(pricelist, "_mem", {"at": 0.0, "models": None, "failed": 0.0})
    return setup


def _setup_maxxing_code(mx, mp) -> None:
    (TESTS / "fake_maxxing_code.py").chmod(0o755)
    mp.setenv("MAXXING_CODE_BIN", str(TESTS / "fake_maxxing_code.py"))
    store = mx["tmp"] / "fake-mxcode"
    mp.setenv("FAKE_MXCODE_DIR", str(store))
    store.mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(store))


def _acp(eid: str, model: str, cost_kind: str, write: str, **more) -> dict:
    name = eid.replace("-", "_")
    return {"id": eid, "setup": _setup_acp(name, model), "activate": _activate_openrouter(eid), "plain": "hello",
            "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"}, "tool_names": {write},
            "cost_kind": cost_kind, "interrupted": ("interrupted",), "shell": "SHELL: {cmd}",
            "calls": _calls_of(f"fake-{name}"), "resumed": lambda c: c["loaded"], "per_message": True,
            "forget": forget_by_marker(f"fake-{name}"), **more}


def _activate_openrouter(engine: str):
    def activate(mx) -> None:
        vault.put("MY_OPENROUTER", "sk-or-test")
        config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}}, engine=engine)
    return activate


def _activate_opencode(mx) -> None:
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}}, engine="opencode")


def _activate_codex(mx) -> None:
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine="codex",
                         claude_dir=str(mx["tmp"] / "claude-home"))


def _forget_opencode(eng) -> None:
    """OpenCode's data wiped (what `thread_alive` looks for): its session database goes."""
    shutil.rmtree(eng["mx"]["state"] / "engines" / "opencode" / "home" / "data" / "opencode", ignore_errors=True)


ENGINES = [
    {"id": "claude-code", "setup": _setup_claude, "activate": lambda mx: None, "plain": "NOTOOL hello",
     "tool": "WRITEFILE:out.txt NOTOOL", "slow": "SLOW work", "tool_kinds": {"write"}, "cost_kind": "reported",
     "interrupted": ("error", "interrupted"), "shell": None, "calls": _calls_of("fake-claude"),
     "resumed": lambda c: "--resume" in c["argv"] or c.get("continued", False), "per_message": False,
     "forget": forget_by_marker("fake-claude")},
    {"id": "opencode", "setup": _setup_opencode, "activate": _activate_opencode, "plain": "hello",
     "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"}, "cost_kind": "reported",
     "interrupted": ("interrupted",), "shell": "SHELL: {cmd}", "calls": _calls_of("fake-opencode"),
     "resumed": lambda c: "-s" in c["argv"], "per_message": True, "forget": _forget_opencode},
    {"id": "codex", "setup": _setup_codex, "activate": _activate_codex, "plain": "hello", "tool": "TOOL please",
     "slow": "SLOW work", "tool_kinds": {"shell", "edit", "todo"}, "cost_kind": "estimated",
     "interrupted": ("interrupted",), "shell": "SHELL: {cmd}", "calls": _calls_of("fake-codex"),
     "resumed": lambda c: "resume" in c["argv"], "per_message": True, "forget": forget_by_marker("fake-codex")},
    {"id": "kimi", "setup": _setup_kimi, "activate": _activate_openrouter("kimi"), "plain": "hello",
     "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"}, "tool_names": {"Write"}, "cost_kind": "none",
     "interrupted": ("interrupted",), "shell": "SHELL: {cmd}", "calls": _calls_of("fake-kimi"),
     "resumed": lambda c: c["loaded"], "per_message": True, "forget": forget_by_marker("fake-kimi")},
    {"id": "deepseek-harness", "setup": _setup_dsh, "activate": _activate_openrouter("deepseek-harness"),
     "plain": "hello", "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"},
     "cost_kind": "estimated", "interrupted": ("interrupted",), "shell": "SHELL: {cmd}",
     "calls": _calls_of("fake-dsh"), "resumed": lambda c: "--session-id" in c["argv"], "per_message": True,
     "forget": forget_by_marker("fake-dsh")},
    _acp("qwen", "qwen/qwen3-coder-next", "estimated", "write_file"),
    _acp("copilot", "openai/gpt-4.1-mini", "estimated", "create"),
    _acp("vibe", "mistralai/devstral-2512", "estimated", "write_file"),
    _acp("grok", "x-ai/grok-4.3", "estimated", "write"),
    _acp("antigravity", "google/gemini-3.8-flash", "estimated", "write_file", activate=_activate_gemini),
    _acp("unharnessed", "qwen/qwen3-coder-next", "none", "Python cell", tool_kinds={"shell"}),   # one tool: a Python cell
    {"id": "maxxing-code", "setup": _setup_maxxing_code, "activate": _activate_openrouter("maxxing-code"),
     "plain": "hello", "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"}, "tool_names": {"write"},
     "cost_kind": "reported", "interrupted": ("interrupted",), "shell": "SHELL: {cmd}",
     "calls": _calls_of("fake-mxcode"), "resumed": lambda c: c["loaded"], "per_message": True,
     "forget": forget_by_marker("fake-mxcode")},
    # not shipped engines: the templates of docs/dev, found in the workspace's `engines/` folder
    S.load(DOCS / "engine-template"),
    S.load(DOCS / "engine-template-api"),
    *S.declared(),                                        # $MAXXING_ENGINE_CONFORMANCE
]


@pytest.fixture(params=ENGINES, ids=lambda e: e["id"])
def eng(request, mx, monkeypatch):
    e = S.prepare(request.param, mx, monkeypatch)
    request.addfinalizer(lambda: S.finish(e))
    return e


@pytest.mark.parametrize("scenario", S.SCENARIOS, ids=lambda f: f.__name__)
def test_scenario(eng, scenario):
    try:
        scenario(eng)
    except NotApplicable as e:
        pytest.skip(f"not applicable: {e}")


# ---- `maxxing engines test`: the same scenarios, without pytest, for an engine of the user's -------------------------
def test_the_command_runs_the_scenarios_for_an_engine_folder(tmp_path, capsys, monkeypatch):
    import argparse

    from maxxing import cmd_engines
    monkeypatch.setenv("MAXXING_STATE", str(tmp_path / "outer-state"))
    rc = cmd_engines._handler(argparse.Namespace(engines_cmd="test", engine=str(DOCS / "engine-template"),
                                                 only="forgot", json=False))
    out = capsys.readouterr().out
    assert rc == 0 and "a thread the cli forgot is told before any event" in out and "2 passed" in out, out
    bad = tmp_path / "bad"
    bad.mkdir()
    assert cmd_engines._handler(argparse.Namespace(engines_cmd="test", engine=str(bad), only="", json=False)) == 2
