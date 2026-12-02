"""The engines driven over the Agent Client Protocol with the shared fake agent (tests/fake_acp.py): what is each
one's own (its command line, its environment, its home, how it is told to ask nothing, where it says its tokens).
What every engine must do is in tests/test_engine_conformance.py."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from maxxing.engines import contract, qwen

TESTS = Path(__file__).parent
PRICES = {"qwen/qwen3-coder-next": ("0.000001", "0.00001", "0.0000005")}      # prompt, completion, cache read


def _run(mx, engine: str, text: str, thread: str = "t-1", env: dict | None = None,
         **spec) -> tuple[list[dict], dict, subprocess.CompletedProcess]:
    """One message through the engine's helper (a real subprocess, its fake CLI): (events, the fake's last call)."""
    name = engine.replace("-", "_")
    store = mx["tmp"] / f"fake-{engine}"
    store.mkdir(exist_ok=True)
    (TESTS / f"fake_{name}.py").chmod(0o755)
    prices = mx["tmp"] / "prices.json"
    prices.write_text(json.dumps({"data": [{"id": m, "pricing": {"prompt": p, "completion": c, "input_cache_read": r}}
                                           for m, (p, c, r) in PRICES.items()]}))
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread=thread, stream=False, **spec))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", engine], input=start + contract.cmd_message(text),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]),
                            f"MAXXING_{name.upper()}_BIN": str(TESTS / f"fake_{name}.py"),
                            f"FAKE_{name.upper()}_DIR": str(store), "OPENROUTER_API_KEY": "sk-or-turn",
                            "MAXXING_PRICES_URL": prices.as_uri(), **(env or {})})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert all(not contract.check(e) for e in evs), [contract.check(e) for e in evs]
    try:
        call = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])
    except OSError:
        call = {}
    return evs, call, p


def _kept(call: dict) -> str:
    return "".join(f.read_text(errors="replace") for f in Path(call["home"]).rglob("*") if f.is_file())


# ---- Qwen Code ----------------------------------------------------------------------------------------------------
def test_qwen_gets_its_model_by_environment_its_own_home_and_one_instructions_file(mx):
    (mx["ws"] / "CLAUDE.md").write_text("# Folder\n\nThe codeword is MANGO.\n")
    evs, call, p = _run(mx, "qwen", "hello", system="Be brief.", env={"OPENAI_API_KEY": "sk-of-the-server"})
    assert evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    assert call["argv"] == ["--acp"] and call["mode"] == "yolo" and not call["loaded"]
    env = call["env"]
    assert (env["OPENAI_API_KEY"], env["OPENAI_BASE_URL"], env["OPENAI_MODEL"]) == (
        "sk-or-turn", "https://openrouter.ai/api/v1", "qwen/qwen3-coder-next")       # the turn's key, not the server's
    assert env["QWEN_CODE_NO_RELAUNCH"] == "1" and env["QWEN_CODE_DISABLE_CRON"] == "1"
    assert call["home"] == str(mx["state"] / "engines" / "qwen" / "homes" / "t-1") == env["QWEN_HOME"]
    assert "MANGO" in call["instructions"] and "Be brief." in call["instructions"]
    settings = json.loads(call["files"]["settings.json"])
    assert settings["context"]["fileName"] == ["AGENTS.md"]          # it would read the folder's CLAUDE.md a second time
    assert settings["general"]["enableAutoUpdate"] is False and settings["memory"]["enableManagedAutoMemory"] is False
    assert "sk-or-turn" not in _kept(call)                                           # the key is never written
    # the tokens of its model call, priced at list prices: 12030 fresh + 100 cached in, 40 out
    res = evs[-1]
    assert res["usage"] == {"input": 12030, "output": 40, "cache_read": 100, "cache_write": 0}
    assert res["cost_kind"] == "estimated" and res["cost_usd"] == round(12030 * 1e-6 + 100 * 5e-7 + 40 * 1e-5, 6)
    assert [e["type"] for e in evs] == ["init", "thinking", "usage", "assistant", "result"]
    assert evs[3]["text"] == "Fake qwen answer to: hello"


def test_qwen_names_its_tools_resumes_and_says_a_lost_session(mx):
    evs, call, _ = _run(mx, "qwen", "TOOL please", thread="t-a")
    use = next(e for e in evs if e["type"] == "tool_use")
    assert (use["name"], use["kind"]) == ("write_file", "write") and use["paths"] == [str(mx["ws"] / "fake.txt")]
    assert use["input"]["file_path"].endswith("fake.txt") and not call["asked"]    # the input it filled, not the empty one
    evs, call, _ = _run(mx, "qwen", "again", thread="t-a", fresh=False)
    assert call["loaded"] and [e["text"] for e in evs if e["type"] == "assistant"] == ["Fake qwen answer to: again"]
    (mx["tmp"] / "fake-qwen" / "forget").write_text("")
    evs, _, p = _run(mx, "qwen", "again", thread="t-a", fresh=False)
    assert p.returncode == 1 and "thread lost" in p.stderr and not evs


def test_a_short_internal_call_of_qwen_is_refused_what_it_asks_and_a_question_is_cancelled(mx):
    evs, call, _ = _run(mx, "qwen", "TOOL please", ephemeral=True, only_kinds=[], instructions="Title only.")
    assert call["argv"] == ["--acp", "--approval-mode", "default"] and call["mode"] == "default"
    assert call["asked"] and call["allowed"] is False and not (mx["ws"] / "fake.txt").exists()
    assert call["instructions"] == "Title only." and not Path(call["home"]).exists()
    evs, call, _ = _run(mx, "qwen", "ASK me then TOOL", thread="t-2")
    assert call["question"] == {"outcome": "cancelled"} and evs[-1]["ok"]            # nobody is there to answer
    evs, _, p = _run(mx, "qwen", "FAIL now", thread="t-3")
    assert not evs[-1]["ok"] and evs[-1]["stop_reason"] == "error" and p.returncode == 1


def test_an_agent_that_asks_is_allowed_once_never_for_ever(mx, monkeypatch):
    """Outside its "ask nothing" mode an agent asks; "always" would make some write a settings file in the folder."""
    monkeypatch.setattr(qwen.Turn, "MODE", "")
    from maxxing.engines import acp
    t = acp.Turn.__new__(qwen.Turn)
    sent: list[dict] = []
    t._send, t.interrupted, t.spec = sent.append, False, contract.TurnSpec(session="s", cwd="/tmp", thread="t")
    opts = [{"optionId": "always", "kind": "allow_always"}, {"optionId": "once", "kind": "allow_once"}]
    t._asked({"id": 7, "method": "session/request_permission", "params": {"options": opts}})
    assert sent[-1]["result"]["outcome"] == {"outcome": "selected", "optionId": "once"}


def test_the_acp_engines_are_listed_as_beta_with_what_they_need(mx):
    from maxxing import config, engines, vault
    assert not engines.problems()
    for eid, mod in (("qwen", qwen),):
        caps = engines.caps(eid)
        assert caps["status"] == "beta" and caps["rules"] == "sandbox" and caps["models"] == "provider"
        assert mod.info(config.load_config(), set())["needs"] == ["install", "key"]
        assert {k for k, _ in mod.TOOLS.values()} <= set(contract.TOOL_KINDS)
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}})
    assert qwen.info(config.load_config(), set())["needs"] == ["install"]
