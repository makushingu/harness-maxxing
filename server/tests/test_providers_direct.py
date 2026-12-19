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
PLANS = {"kimi": "kimi-code-plan-global", "qwen": "alibaba-coding-plan", "copilot": "github-copilot"}


@pytest.fixture()
def fresh(mx, monkeypatch):
    monkeypatch.setitem(pricelist._dmem, "providers", None)
    monkeypatch.setitem(pricelist._dmem, "failed", 0.0)
    return mx


def test_each_vendor_engine_accepts_its_own_api_and_opencode_accepts_them_all(fresh):
    for engine, pid in OWN.items():
        ids = [p["id"] for p in providers.for_engine(engine)]
        assert ids == ["openrouter", pid] + ([PLANS[engine]] if engine in PLANS else []), (engine, ids)
        p = providers.get(pid)
        assert p["kind"] == "key" and p["openai"].startswith("https://") and p["env"] in providers.credentials()
        assert set(p["engines"]) == {engine, "opencode", "maxxing-code"}      # (Maxxing Code: every key provider)
        from maxxing import engines
        host = p["openai"].split("/")[2]
        assert all(host in engines.module(e).API_DOMAINS for e in (engine, "opencode", "maxxing-code"))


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
    assert set(kept["providers"]) == {p["id"] for p in providers.KEY_PROVIDERS if p.get("catalog") == "models.dev"}
    assert set(OWN.values()) | set(PLANS.values()) <= set(kept["providers"])


def test_the_chat_list_of_a_vendor_engine_adds_its_own_api(fresh, monkeypatch):
    public = [{"id": "openrouter/mistralai/devstral-2512", "name": "d", "free": False},
              {"id": "openrouter/openai/gpt-x", "name": "g", "free": False}]
    monkeypatch.setattr(providers, "catalog", lambda pid, max_age_s=3600, real=providers.catalog:
                        public if pid == "openrouter" else real(pid, max_age_s))
    assert helper.vendor_models("openrouter/mistralai/devstral-2512", "openrouter/mistralai/",
                                ("openrouter", "mistral")) == ["openrouter/mistralai/devstral-2512",
                                                               "mistral/devstral-2512"]


def test_a_catalogue_entry_with_odd_pricing_does_not_break_the_list(fresh, monkeypatch):
    import io
    body = json.dumps({"data": [{"id": "a/b", "pricing": "free"}, {"id": "c/d", "pricing": None},
                                {"id": "e/f", "pricing": {"prompt": "0", "completion": "0"}}]}).encode()
    monkeypatch.setattr(providers.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    monkeypatch.delitem(providers._cache, "catalog:openrouter", raising=False)   # noqa: SLF001
    got = providers.catalog("openrouter")
    assert [(m["id"], m["free"]) for m in got] == [("openrouter/a/b", False), ("openrouter/c/d", False),
                                                   ("openrouter/e/f", True)]


@pytest.mark.parametrize("data", [5, True, "x", {"a": 1}])
def test_a_catalogue_whose_data_is_not_a_list_is_empty_not_an_error(fresh, monkeypatch, data):
    import io
    body = json.dumps({"data": data}).encode()
    monkeypatch.setattr(providers.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    monkeypatch.delitem(providers._cache, "catalog:openrouter", raising=False)   # noqa: SLF001
    assert providers.catalog("openrouter") == []


def test_an_empty_catalogue_answer_keeps_the_last_good_list(fresh, monkeypatch):
    import io
    bodies = [{"data": [{"id": "a/b:free"}]}, {"data": {}}, {"data": []}]
    monkeypatch.setattr(providers.urllib.request, "urlopen",
                        lambda *a, **k: io.BytesIO(json.dumps(bodies.pop(0)).encode()))
    monkeypatch.delitem(providers._cache, "catalog:openrouter", raising=False)   # noqa: SLF001
    good = [{"id": "openrouter/a/b:free", "name": "a/b:free", "free": True}]
    assert providers.catalog("openrouter") == good
    assert providers.catalog("openrouter", max_age_s=0) == good
    assert providers.catalog("openrouter", max_age_s=0) == good and not bodies      # asked again, still kept


def test_an_offline_catalogue_is_not_asked_again_on_every_opening(fresh, monkeypatch):
    calls = []

    def down(*a, **k):
        calls.append(1)
        raise OSError("offline")
    monkeypatch.setattr(providers.urllib.request, "urlopen", down)
    monkeypatch.setattr(providers, "_cache", {})
    assert providers.catalog("openrouter") == [] and providers.catalog("openrouter") == []
    assert len(calls) == 1                                                  # the failure is remembered a while
    monkeypatch.setitem(providers._cache, "catalog-failed:openrouter", (0.0, None))   # noqa: SLF001 - later
    assert providers.catalog("openrouter") == [] and len(calls) == 2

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


def test_a_selected_key_deleted_from_the_vault_is_named_in_the_reason(fresh):
    from maxxing import vault
    vault.put("MY_XAI", "sk-xai")
    cfg = {"providers": {"xai": {"key": "MY_XAI"}}}
    assert providers.missing_for(cfg, "grok", "xai/grok-4.3") == ""
    vault.delete("MY_XAI")
    why = providers.missing_for(cfg, "grok", "xai/grok-4.3")
    assert "MY_XAI" in why and "no longer in Settings -> Keys" in why and not why.startswith("no key selected")


def test_a_selected_key_limited_to_some_topics_afterwards_is_not_called_deleted(fresh):
    # the entry is still in the vault but no longer everyone's (never given to the turn): the reason says where to look
    from maxxing import vault
    vault.put("MY_XAI", "sk-xai")
    cfg = {"providers": {"xai": {"key": "MY_XAI"}}}
    vault.put("MY_XAI", topics=["projects/acme"])
    why = providers.missing_for(cfg, "grok", "xai/grok-4.3")
    assert why == "the key MY_XAI selected for xAI API is limited to some topics in Settings -> Keys"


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


def test_a_plan_paid_by_the_month_is_a_token_chosen_like_a_key(fresh):
    for engine, pid in PLANS.items():
        p = providers.get(pid)
        assert p["kind"] == "key" and p["plan"] and engine in p["engines"] and p["env"] in providers.credentials()
        assert providers.catalog(pid) and pricelist.cost_of(providers.catalog(pid)[0]["id"], {"input": 9, "output": 9}) == 0.0
    from maxxing.engines import copilot, kimi
    # Kimi's own plan is spoken to as Kimi, with the plan's key; any other API as OpenAI's
    env = kimi.model_env("kimi-code-plan-global/kimi-for-coding", {"KIMI_API_KEY": "k-plan"})
    assert (env["KIMI_MODEL_PROVIDER_TYPE"], env["KIMI_MODEL_BASE_URL"], env["KIMI_MODEL_API_KEY"], env["KIMI_MODEL_NAME"]) == (
        "kimi", "https://api.kimi.ai/coding/v1", "k-plan", "kimi-for-coding")
    assert kimi.model_env("moonshotai/kimi-k2.7-code", {"MOONSHOT_API_KEY": "k"})["KIMI_MODEL_PROVIDER_TYPE"] == "openai"
    # Copilot on its own plan: the token, the model, no "bring your own key" and not offline
    env = copilot.model_env("github-copilot/gpt-6-sol", {"COPILOT_GITHUB_TOKEN": "t-plan"})
    assert env == {"COPILOT_GITHUB_TOKEN": "t-plan", "COPILOT_MODEL": "gpt-6-sol", "COPILOT_OFFLINE": ""}


def test_copilot_on_its_plan_gets_the_token_and_nothing_else_of_github(fresh):
    mx = fresh
    store = mx["tmp"] / "fake-copilot"
    store.mkdir(exist_ok=True)
    (TESTS / "fake_copilot.py").chmod(0o755)
    start = contract.cmd_start(contract.TurnSpec(session="s", cwd=str(mx["ws"]), thread="t-1", stream=False,
                                                 model="github-copilot/gpt-6-sol"))
    p = subprocess.run([sys.executable, "-m", "maxxing.engines", "copilot"], input=start + contract.cmd_message("hello"),
                       cwd=mx["ws"], capture_output=True, text=True, timeout=90,
                       env={**os.environ, "MAXXING_STATE": str(mx["state"]),
                            "MAXXING_COPILOT_BIN": str(TESTS / "fake_copilot.py"), "FAKE_COPILOT_DIR": str(store),
                            "COPILOT_GITHUB_TOKEN": "t-plan", "GH_TOKEN": "of-the-server", "GITHUB_TOKEN": "of-the-server"})
    evs = [json.loads(x) for x in p.stdout.splitlines() if x.startswith("{")]
    assert evs and evs[-1]["type"] == "result" and evs[-1]["ok"], (evs, p.stderr)
    env = json.loads((store / "calls.jsonl").read_text().splitlines()[-1])["env"]
    assert env["COPILOT_GITHUB_TOKEN"] == "t-plan" and env["COPILOT_MODEL"] == "gpt-6-sol"
    assert "COPILOT_OFFLINE" not in env and "COPILOT_PROVIDER_BASE_URL" not in env
    assert "GH_TOKEN" not in env and "GITHUB_TOKEN" not in env


def test_a_failed_price_fetch_is_remembered_by_the_next_process(fresh, monkeypatch, tmp_path):
    import urllib.request
    calls = []

    def offline(*a, **k):
        calls.append(1)
        raise OSError("offline")
    monkeypatch.setattr(urllib.request, "urlopen", offline)
    for mem, key, fn in ((pricelist._mem, "models", pricelist.table), (pricelist._dmem, "providers", pricelist.direct)):
        for _ in range(2):                         # each time a "new process": nothing kept in memory
            monkeypatch.setitem(mem, key, None)
            monkeypatch.setitem(mem, "failed", 0.0)
            fn()
    assert len(calls) == 2                         # one fetch per list, the second process read the failure


def test_an_odd_cost_in_the_direct_catalogue_keeps_the_other_models(fresh, monkeypatch):
    """A model whose `cost` is not an object used to empty the whole list of the vendors' own APIs."""
    import io
    body = json.dumps({"mistral": {"models": {
        "odd": {"name": "Odd", "tool_call": True, "cost": "free"},
        "mistral-large": {"name": "Mistral Large", "tool_call": True, "cost": {"input": 2, "output": 6}}}}}).encode()
    monkeypatch.setattr(pricelist, "_file", lambda: fresh["tmp"] / "prices" / "openrouter.json")
    import urllib.request
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(body))
    got = pricelist.direct()["mistral"]
    assert got["mistral-large"]["prompt"] == 2e-6 and got["odd"]["prompt"] == 0.0


def _serve(fresh, monkeypatch, catalogue: dict) -> None:
    import io
    import urllib.request
    monkeypatch.setattr(pricelist, "_file", lambda: fresh["tmp"] / "prices" / "openrouter.json")
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: io.BytesIO(json.dumps(catalogue).encode()))


def test_a_free_cache_read_is_not_billed_at_the_input_price(fresh, monkeypatch):
    """models.dev writes a free cache read as the number 0: it was taken for "no cache price" (the input price)."""
    _serve(fresh, monkeypatch, {"mistral": {"models": {
        "m": {"name": "M", "tool_call": True, "cost": {"input": 2, "output": 6, "cache_read": 0}}}}})
    assert pricelist.direct()["mistral"]["m"]["cache_read"] == 0.0
    assert pricelist.cost_of("mistral/m", {"cache_read": 1_000_000}) == 0.0


def test_cache_writes_are_billed(fresh, monkeypatch):
    """DeepSeek, Copilot and Antigravity say the tokens written to the cache: they were left out of the estimate."""
    _serve(fresh, monkeypatch, {"deepseek": {"models": {
        "d": {"name": "D", "tool_call": True, "cost": {"input": 1, "output": 2, "cache_read": 0.1, "cache_write": 1.25}},
        "e": {"name": "E", "tool_call": True, "cost": {"input": 1, "output": 2}}}}})
    assert pricelist.cost_of("deepseek/d", {"cache_write": 1_000_000}) == 1.25
    assert pricelist.cost_of("deepseek/e", {"cache_write": 1_000_000}) == 1.0           # no price of its own: input's


def test_a_vendor_missing_from_the_direct_catalogue_keeps_its_last_prices(fresh, monkeypatch):
    """One vendor in the answer replaced the whole kept list: the others had no price for a day."""
    f = fresh["tmp"] / "prices" / "direct.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"at": 1.0, "providers": {"xai": {"g": {"name": "G", "prompt": 3e-6, "completion": 1.5e-5,
                                                                    "cache_read": 7.5e-7}}}}))
    _serve(fresh, monkeypatch, {"mistral": {"models": {"m": {"name": "M", "tool_call": True,
                                                              "cost": {"input": 2, "output": 6}}}}})
    got = pricelist.direct()
    assert got["xai"]["g"]["prompt"] == 3e-6 and got["mistral"]["m"]["prompt"] == 2e-6


def test_a_negative_or_nan_vendor_price_is_not_a_negative_cost(fresh, monkeypatch):
    """models.dev prices were taken as they came: a negative price made a negative cost (budgets never reached)."""
    _serve(fresh, monkeypatch, {"mistral": {"models": {
        "neg": {"name": "N", "tool_call": True, "cost": {"input": -3, "output": -15}},
        "ok": {"name": "O", "tool_call": True, "cost": {"input": 2, "output": 6}}}}})
    assert "neg" not in pricelist.direct()["mistral"]
    assert pricelist.cost_of("mistral/neg", {"input": 1000, "output": 1000}) >= 0
    assert pricelist.cost_of("mistral/ok", {"input": 1_000_000}) == 2.0
