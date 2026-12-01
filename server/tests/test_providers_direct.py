"""The vendors' own APIs as key providers (Mistral, xAI, Alibaba, Moonshot AI, DeepSeek): each one is accepted by its
vendor's engine and by OpenCode, its models and prices come from the public models.dev catalogue (a small file here),
and a turn on one of its models gets that key and that API, never OpenRouter's."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from maxxing import providers
from maxxing.engines import contract, helper, pricelist

TESTS = Path(__file__).parent
OWN = {"vibe": "mistral", "grok": "xai", "qwen": "alibaba", "kimi": "moonshotai", "deepseek-harness": "deepseek"}


@pytest.fixture()
def fresh(mx, monkeypatch):
    monkeypatch.setitem(pricelist._dmem, "providers", None)
    monkeypatch.setitem(pricelist._dmem, "failed", 0.0)
    return mx


def test_each_vendor_engine_accepts_its_own_api_and_opencode_accepts_them_all(fresh):
    for engine, pid in OWN.items():
        ids = [p["id"] for p in providers.for_engine(engine)]
        assert ids == ["openrouter", pid], (engine, ids)
        p = providers.get(pid)
        assert p["kind"] == "key" and p["openai"].startswith("https://") and p["env"] in providers.credentials()
        assert set(p["engines"]) == {engine, "opencode"}
        from maxxing import engines
        host = p["openai"].split("/")[2]
        assert host in engines.module(engine).API_DOMAINS and host in engines.module("opencode").API_DOMAINS


def test_models_and_prices_of_an_own_api_come_from_the_public_catalogue(fresh):
    got = providers.catalog("mistral")
    assert got == [{"id": "mistral/devstral-2512", "name": "Devstral 2", "free": False}]      # no embedding model
    assert [m["id"] for m in providers.catalog("xai")] == ["xai/grok-4.3"]                    # no image model
    assert pricelist.name("xai/grok-4.3") == "grok-4.3" and pricelist.name("openrouter/x-ai/grok-4.3") == "x-ai/grok-4.3"
    assert pricelist.name("gpt-5") == "gpt-5" and pricelist.name("openai/gpt-x") == "openai/gpt-x"
    usage = {"input": 1_000_000, "output": 1_000_000, "cache_read": 1_000_000}
    assert pricelist.cost_of("mistral/devstral-2512", usage) == 2.44
    assert pricelist.cost_of("moonshotai/kimi-k2.7-code", usage) == 3.7      # no cached price: the input's
    assert pricelist.cost_of("mistral/unknown", usage) == 0.0
    # kept for a day: the second call reads the file
    kept = json.loads((fresh["state"] / "engines" / "direct.json").read_text())
    assert set(kept["providers"]) == set(OWN.values())


def test_the_chat_list_of_a_vendor_engine_adds_its_own_api(fresh, monkeypatch):
    public = [{"id": "openrouter/mistralai/devstral-2512", "name": "d", "free": False},
              {"id": "openrouter/openai/gpt-x", "name": "g", "free": False}]
    monkeypatch.setattr(providers, "catalog", lambda pid, max_age_s=3600, real=providers.catalog:
                        public if pid == "openrouter" else real(pid, max_age_s))
    assert helper.vendor_models("openrouter/mistralai/devstral-2512", "openrouter/mistralai/",
                                ("openrouter", "mistral")) == ["openrouter/mistralai/devstral-2512",
                                                               "mistral/devstral-2512"]


def test_a_turn_on_an_own_api_gets_that_key_and_no_other(fresh, client):
    from maxxing import config, vault
    vault.put("MY_MISTRAL", "sk-mistral")
    vault.put("OPENROUTER_API_KEY", "sk-or")
    cfg = config.load_config()
    cfg["providers"] = {"mistral": {"key": "MY_MISTRAL"}, "openrouter": {"key": "OPENROUTER_API_KEY"}}
    env = providers.engine_env(cfg, "vibe", "mistral/devstral-2512")
    assert env["MISTRAL_API_KEY"] == "sk-mistral" and env["OPENROUTER_API_KEY"] == ""
    env = providers.engine_env(cfg, "vibe", "openrouter/mistralai/devstral-2512")
    assert env["OPENROUTER_API_KEY"] == "sk-or" and env["MISTRAL_API_KEY"] == ""
    assert providers.missing_for(cfg, "grok", "xai/grok-4.3").startswith("no key selected for xAI API")


def test_qwen_on_alibabas_own_api_is_sent_there_and_priced_at_its_prices(fresh):
    mx = fresh
    store = mx["tmp"] / "fake-qwen"
    store.mkdir(exist_ok=True)
    (TESTS / "fake_qwen.py").chmod(0o755)
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-1", stream=False,
                                                 model="alibaba/qwen3-coder-plus"))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", "qwen"], input=start + contract.cmd_message("hello"),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]), "MAXXING_QWEN_BIN": str(TESTS / "fake_qwen.py"),
                            "FAKE_QWEN_DIR": str(store), "DASHSCOPE_API_KEY": "sk-dash", "OPENROUTER_API_KEY": ""})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert evs and evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    env = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])["env"]
    assert (env["OPENAI_API_KEY"], env["OPENAI_BASE_URL"], env["OPENAI_MODEL"]) == (
        "sk-dash", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "qwen3-coder-plus")
    # 12030 fresh + 100 cached in, 40 out, at Alibaba's own list prices (1 / 0.5 / 10 dollars per million)
    assert evs[-1]["cost_kind"] == "estimated"
    assert evs[-1]["cost_usd"] == round(12030 * 1e-6 + 100 * 5e-7 + 40 * 1e-5, 6)
