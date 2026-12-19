"""Providers: who the models are paid to (Settings -> Providers). Data only: adding one is one entry of PROVIDERS.

Three notions, kept apart (docs/dev/ENGINES.md):
  provider   how the AI is paid: a subscription (Claude, ChatGPT: the engine signs in itself) or an API key;
  engine     the coding agent that works (engines/): it says which providers it accepts (`engines` of each entry);
  model      `provider/model` for a provider other than the engine's own (engines.provider_of).

A key provider uses the vault entry the user SELECTED for it (`config.providers.<id>.key`): the keys of the vault are
listed in Settings -> Providers, never taken without being chosen. The turn of an engine gets that value under the
name the engine reads (`env`), whatever the vault entry is called.

Stdlib only: imported by the turn runner (through spawn).
"""
from __future__ import annotations

import json
import math
import threading
import time
import urllib.request

# The KEY providers: an API key of the vault, usable by every engine whose module names it (`PROVIDERS = (...)`).
# A SUBSCRIPTION belongs to its engine (the engine signs in itself): the engine's module declares it
# (`SUBSCRIPTION = {id, label, url, quota}`), so adding an engine never edits this file.
# env       the variable the engines read for this key
# anthropic / openai   its Anthropic- / OpenAI-compatible API (an engine with its own provider goes through it)
# quota     how its remaining usage is read (usage()): the engine's own (a subscription) | openrouter | "" (not shown)
# catalog   public list of its models (Settings -> Engine, favourites): a URL, or "models.dev" (a vendor's own API:
#           its models and their prices come from the public models.dev catalogue, engines/pricelist.direct)
# The ids of the vendors' own APIs are the ones models.dev (and OpenCode) know them by.
KEY_PROVIDERS: list[dict] = [
    {"id": "openrouter", "label": "OpenRouter", "kind": "key", "env": "OPENROUTER_API_KEY",
     "anthropic": "https://openrouter.ai/api", "openai": "https://openrouter.ai/api/v1", "quota": "openrouter",
     "catalog": "https://openrouter.ai/api/v1/models", "url": "https://openrouter.ai/keys"},
    {"id": "anthropic", "label": "Anthropic API", "kind": "key", "env": "ANTHROPIC_API_KEY", "quota": "",
     "url": "https://console.anthropic.com/settings/keys"},
    {"id": "openai", "label": "OpenAI API", "kind": "key", "env": "OPENAI_API_KEY", "quota": "",
     "url": "https://platform.openai.com/api-keys"},
    {"id": "gemini", "label": "Google Gemini API", "kind": "key", "env": "GEMINI_API_KEY", "quota": "",
     "url": "https://aistudio.google.com/apikey"},
    {"id": "mistral", "label": "Mistral API", "kind": "key", "env": "MISTRAL_API_KEY", "quota": "",
     "openai": "https://api.mistral.ai/v1", "catalog": "models.dev", "url": "https://console.mistral.ai/api-keys"},
    {"id": "xai", "label": "xAI API", "kind": "key", "env": "XAI_API_KEY", "quota": "",
     "openai": "https://api.x.ai/v1", "catalog": "models.dev", "url": "https://console.x.ai"},
    {"id": "alibaba", "label": "Alibaba Cloud Model Studio", "kind": "key", "env": "DASHSCOPE_API_KEY", "quota": "",
     "openai": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "catalog": "models.dev",
     "url": "https://modelstudio.console.alibabacloud.com/?tab=playground#/api-key"},
    {"id": "moonshotai", "label": "Moonshot AI API", "kind": "key", "env": "MOONSHOT_API_KEY", "quota": "",
     "openai": "https://api.moonshot.ai/v1", "catalog": "models.dev",
     "url": "https://platform.moonshot.ai/console/api-keys"},
    {"id": "deepseek", "label": "DeepSeek API", "kind": "key", "env": "DEEPSEEK_API_KEY", "quota": "",
     "openai": "https://api.deepseek.com", "catalog": "models.dev", "url": "https://platform.deepseek.com/api_keys"},
    {"id": "groq", "label": "Groq", "kind": "key", "env": "GROQ_API_KEY", "quota": "",
     "openai": "https://api.groq.com/openai/v1", "catalog": "models.dev", "url": "https://console.groq.com/keys"},
    {"id": "cerebras", "label": "Cerebras", "kind": "key", "env": "CEREBRAS_API_KEY", "quota": "",
     "openai": "https://api.cerebras.ai/v1", "catalog": "models.dev", "url": "https://cloud.cerebras.ai"},
    {"id": "togetherai", "label": "Together AI", "kind": "key", "env": "TOGETHER_API_KEY", "quota": "",
     "openai": "https://api.together.xyz/v1", "catalog": "models.dev",
     "url": "https://api.together.ai/settings/api-keys"},
    {"id": "fireworks-ai", "label": "Fireworks AI", "kind": "key", "env": "FIREWORKS_API_KEY", "quota": "",
     "openai": "https://api.fireworks.ai/inference/v1", "catalog": "models.dev",
     "url": "https://app.fireworks.ai/settings/users/api-keys"},
    {"id": "deepinfra", "label": "Deep Infra", "kind": "key", "env": "DEEPINFRA_API_KEY", "quota": "",
     "openai": "https://api.deepinfra.com/v1/openai", "catalog": "models.dev",
     "url": "https://deepinfra.com/dash/api_keys"},
    {"id": "nvidia", "label": "NVIDIA API", "kind": "key", "env": "NVIDIA_API_KEY", "quota": "",
     "openai": "https://integrate.api.nvidia.com/v1", "catalog": "models.dev", "url": "https://build.nvidia.com"},
    {"id": "zai", "label": "Z.AI API", "kind": "key", "env": "ZHIPU_API_KEY", "quota": "",
     "openai": "https://api.z.ai/api/paas/v4", "catalog": "models.dev", "url": "https://z.ai/manage-apikey/apikey-list"},
    {"id": "minimax", "label": "MiniMax API", "kind": "key", "env": "MINIMAX_API_KEY", "quota": "",
     "anthropic": "https://api.minimax.io/anthropic", "catalog": "models.dev",
     "url": "https://platform.minimax.io"},
    # A vendor's plan paid by the month, used with a key or a token of that plan (no sign-in to run): same mechanism
    # as an API key, its models come from models.dev too. `plan`: said as such in Settings -> Providers.
    {"id": "kimi-code-plan-global", "label": "Kimi Code plan", "kind": "key", "plan": True, "env": "KIMI_API_KEY",
     "quota": "", "openai": "https://api.kimi.ai/coding/v1", "catalog": "models.dev",
     "url": "https://www.kimi.ai/code"},
    {"id": "alibaba-coding-plan", "label": "Alibaba Coding Plan", "kind": "key", "plan": True,
     "env": "ALIBABA_CODING_PLAN_API_KEY", "quota": "", "openai": "https://coding-intl.dashscope.aliyuncs.com/v1",
     "catalog": "models.dev", "url": "https://modelstudio.console.alibabacloud.com/?tab=coding-plan"},
    {"id": "zai-coding-plan", "label": "Z.AI Coding Plan", "kind": "key", "plan": True, "env": "ZHIPU_API_KEY",
     "quota": "", "openai": "https://api.z.ai/api/coding/paas/v4", "catalog": "models.dev",
     "url": "https://z.ai"},
    {"id": "minimax-coding-plan", "label": "MiniMax Token Plan", "kind": "key", "plan": True,
     "env": "MINIMAX_API_KEY", "quota": "", "anthropic": "https://api.minimax.io/anthropic", "catalog": "models.dev",
     "url": "https://platform.minimax.io"},
    # Zen (paid as you go) and Go (by the month): one key of the same account for both
    {"id": "opencode", "label": "OpenCode Zen", "kind": "key", "env": "OPENCODE_API_KEY", "quota": "",
     "openai": "https://opencode.ai/inference/openai/v1", "catalog": "models.dev", "url": "https://opencode.ai/auth"},
    {"id": "opencode-go", "label": "OpenCode Go", "kind": "key", "plan": True, "env": "OPENCODE_API_KEY", "quota": "",
     "openai": "https://opencode.ai/inference/go/openai/v1", "catalog": "models.dev", "url": "https://opencode.ai/auth"},
    {"id": "github-copilot", "label": "GitHub Copilot plan", "kind": "key", "plan": True,
     "env": "COPILOT_GITHUB_TOKEN", "quota": "", "catalog": "models.dev",
     "url": "https://github.com/settings/personal-access-tokens/new"},
]


def all_providers() -> list[dict]:
    """Every provider with the engines that use it: the engines' subscriptions first, then the key providers."""
    from maxxing import engines
    subs, keys = [], [{**p, "engines": []} for p in KEY_PROVIDERS]
    for eid in engines.registry():
        mod = engines.module(eid)
        sub = getattr(mod, "SUBSCRIPTION", None)
        if isinstance(sub, dict) and sub.get("id"):
            subs.append({"quota": "", "url": "", **sub, "kind": "subscription", "engines": [eid]})
        for p in keys:
            if p["id"] in getattr(mod, "PROVIDERS", ()):
                p["engines"].append(eid)
    return subs + keys


def __getattr__(name: str):
    if name == "PROVIDERS":
        return all_providers()
    if name == "BY_ID":
        return {p["id"]: p for p in all_providers()}
    raise AttributeError(name)


def get(pid: str) -> dict | None:
    return next((p for p in all_providers() if p["id"] == pid), None)


def chosen_key(cfg: dict, pid: str) -> str:
    """The name of the vault entry selected for a key provider ("" = none)."""
    e = cfg.get("providers")
    e = e.get(pid) if isinstance(e, dict) else None     # config.json edited by hand: a string is no selection
    return str(e.get("key") or "") if isinstance(e, dict) else ""


def key_value(cfg: dict, pid: str) -> str:
    name = chosen_key(cfg, pid)
    if not name:
        return ""
    from maxxing import vault
    return vault.get_in_scope(name, "") or ""             # an entry limited to some topics is never everyone's key


def connected(cfg: dict, pid: str) -> bool:
    """A key provider with a selected key that still exists in the vault. Subscriptions: their engine says."""
    p = get(pid)
    return bool(p and p["kind"] == "key" and key_value(cfg, pid))


def for_engine(engine: str) -> list[dict]:
    return [p for p in all_providers() if engine in p["engines"]]


# the credentials an engine's CLI reads from its environment: a turn of another engine gets none of them but the key
# selected for its model's provider (exposed vault entries and Claude Code's sign-in included: never taken by default)
VENDOR_KEYS = ("OPENAI_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
               "GOOGLE_GENERATIVE_AI_API_KEY", "XAI_API_KEY", "GROQ_API_KEY", "DEEPSEEK_API_KEY", "MISTRAL_API_KEY",
               "MOONSHOT_API_KEY", "DASHSCOPE_API_KEY", "KIMI_API_KEY", "TOGETHER_API_KEY", "TOGETHER_AI_API_KEY", "CEREBRAS_API_KEY",
               "DEEPINFRA_API_KEY", "NVIDIA_API_KEY", "ZHIPU_API_KEY", "MINIMAX_API_KEY", "FIREWORKS_API_KEY", "AZURE_OPENAI_API_KEY",
               "AWS_BEARER_TOKEN_BEDROCK")


def credentials() -> tuple[str, ...]:
    """Every credential variable known here: the vendors' keys, the providers' own (`env`), and each engine's
    sign-in variables (its module's `CREDENTIAL_ENV`: an engine added later is covered without a change here)."""
    from maxxing import engines
    own = [v for e in engines.registry() for v in getattr(engines.module(e), "CREDENTIAL_ENV", ())]
    return tuple(dict.fromkeys([*own, *(p["env"] for p in all_providers() if p.get("env")), *VENDOR_KEYS]))


def needed(engine: str, model: str) -> set[str] | None:
    """The key providers a turn of `engine` on `model` goes through (None = unknown: an engine of any provider
    without a model chosen). A bare id: the engine's vendor API when it accepts its key (Codex: OpenAI, when no
    ChatGPT sign-in), else none (Claude Code: its own sign-in)."""
    from maxxing import engines
    p = engines.provider_of(model)
    if p:
        return {p}
    if engines.caps(engine)["models"] == "provider":
        return None
    return {q["id"] for q in for_engine(engine)            # its vendor's own API (not a compatible one: OpenRouter)
            if q["kind"] == "key" and not (q.get("anthropic") or q.get("openai"))}


def engine_env(cfg: dict, engine: str, model: str = "", agent: bool = False) -> dict[str, str]:
    """What a turn of `engine` changes in its environment ("" = removed): the key selected for the provider its model
    goes through, under the name the engine reads, and nothing else; for an engine with its own provider whose model
    goes through another one (`openrouter/...`), that provider's compatible API in place of its own.
    The engine loses every other credential its CLI could pick up by itself (its module's `DROPS_CREDENTIALS`,
    `credentials()` by default: another engine's sign-in, keys exposed from the vault or named by an agent; Claude Code
    reads none of them and keeps its own sign-in: ()). `through_provider(provider, key, model)` of its module gives
    the environment that sends it through a compatible API. `agent`: a model of an unknown provider gets no key at all."""
    from maxxing import engines
    out: dict[str, str] = {}
    need = needed(engine, model)
    if need is None:
        need = set() if agent else {p["id"] for p in for_engine(engine) if p["kind"] == "key"}
    mod = engines.module(engine)
    drops = getattr(mod, "DROPS_CREDENTIALS", None)
    out = {k: "" for k in (credentials() if drops is None else drops)}
    for p in for_engine(engine):
        if p["kind"] == "key" and p["id"] in need:
            v = key_value(cfg, p["id"])      # providers sharing a variable (an API and its plan): the one chosen wins
            if v or not out.get(p["env"]):
                out[p["env"]] = v
    via = engines.provider_of(model) if engines.caps(engine)["models"] != "provider" else ""
    p = get(via) if via else None
    through = getattr(mod, "through_provider", None)
    if p and through:                    # an engine with its own provider, on a model of another one
        got = through(p, key_value(cfg, via), model[len(via) + 1:])
        if got:                          # its key goes under the names the engine reads; the provider's own variable
            out.pop(p["env"], None)      # keeps what the session had
            out.update(got)
    return out


def billing(cfg: dict, engine: str, model: str = "", agent: bool = False) -> str:
    """Who pays a turn of `engine` on `model` (Settings -> Usage, subscription / API cost): the id of the key provider
    it goes through, else the engine's subscription id (Claude, ChatGPT: its own sign-in), else "" (unknown).
    The same choice as engine_env: a `provider/...` model goes through that provider's key; a vendor key the engine
    reads counts only when the engine is not signed in to its plan (Codex prefers ChatGPT; Claude Code signed in
    with an Anthropic API key instead of a subscription token: the Anthropic API)."""
    from maxxing import config, engines
    mod = engines.module(engine)
    sub = getattr(mod, "SUBSCRIPTION", None)
    sub_id = str(sub.get("id") or "") if isinstance(sub, dict) else ""
    via = engines.provider_of(model)
    if via and (get(via) or {}).get("kind") == "key" and key_value(cfg, via):
        return via
    env = engine_env(cfg, engine, model, agent)
    # a variable shared by an API and its plan (ZHIPU_API_KEY: zai, zai-coding-plan) is paid by the one whose key it holds
    used = [p["id"] for p in for_engine(engine)
            if p["kind"] == "key" and env.get(p["env"]) and env.get(p["env"]) == key_value(cfg, p["id"])]
    if not sub_id:
        return used[0] if used else ""
    if sub_id == "claude":
        s = config.load_secrets()
        if s.get("anthropic_api_key") and not s.get("claude_oauth_token"):
            return "anthropic"
        return sub_id
    signed = getattr(mod, "signed_in", None)
    if used and callable(signed):
        try:
            if not signed():
                return used[0]
        except Exception:  # noqa: BLE001 - its sign-in unreadable: its plan, as before
            pass
    return sub_id


def cli_model(engine: str, model: str) -> str:
    """The model id the engine's CLI is given: Claude Code / Codex on another provider take its own id
    (`openrouter/z-ai/glm-4.6` -> `z-ai/glm-4.6`), OpenCode takes `provider/model` as it is."""
    from maxxing import engines
    p = engines.provider_of(model)
    if p and engines.caps(engine)["models"] != "provider":
        return model[len(p) + 1:]
    return model


def missing_for(cfg: dict, engine: str, model: str) -> str:
    """Why a turn of `engine` on `model` cannot reach its provider ("" = it can): a model of a key provider without a
    selected key, or whose selected key is no longer in the vault or was limited to some topics since."""
    from maxxing import engines, vault
    p = engines.provider_of(model)
    prov = get(p) if p else None
    if prov and prov["kind"] == "key" and engine in prov["engines"] and not key_value(cfg, p):
        if name := chosen_key(cfg, p):
            if vault.get(name) is not None:
                return f"the key {name} selected for {prov['label']} is limited to some topics in Settings -> Keys"
            return f"the key {name} selected for {prov['label']} is no longer in Settings -> Keys"
        return f"no key selected for {prov['label']} (Settings -> Providers)"
    return ""


# ---- remaining usage ------------------------------------------------------------------------------------------------
_cache: dict[str, tuple[float, dict | None]] = {}
_usage_locks: dict[str, threading.Lock] = {}
_usage_locks_guard = threading.Lock()


def _finite(v: object) -> float | None:
    """A JSON number as a finite float, else None: a text or an object (the client formats numbers), a bool, NaN /
    Infinity (json.loads reads them, and 1e400 as inf: strict JSON encoders refuse them), an integer past the float
    range."""
    if not isinstance(v, (int, float)) or isinstance(v, bool):
        return None
    try:
        f = float(v)
    except OverflowError:
        return None
    return f if math.isfinite(f) else None


def openrouter_usage(key: str, max_age_s: float = 120) -> dict | None:
    """{used, limit, remaining} in dollars of an OpenRouter key (GET /api/v1/key), None when unknown."""
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < max_age_s:
        return hit[1]
    with _usage_locks_guard:
        lock = _usage_locks.setdefault(key, threading.Lock())
    with lock:                                   # one request in flight per key: the others wait for its reading
        hit = _cache.get(key)
        if hit and time.time() - hit[0] < max_age_s:
            return hit[1]
        return _openrouter_read(key)


def _openrouter_read(key: str) -> dict | None:
    """GET /api/v1/key of OpenRouter, its reading cached (None too: offline, revoked key)."""
    out = None
    try:
        req = urllib.request.Request("https://openrouter.ai/api/v1/key", headers={"Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=8) as r:
            d = (json.loads(r.read()) or {}).get("data") or {}
        out = {"used": _finite(d.get("usage")) or 0.0, "limit": _finite(d.get("limit")),
               "remaining": _finite(d.get("limit_remaining")), "free_tier": bool(d.get("is_free_tier"))}
    except Exception:  # noqa: BLE001 - offline, revoked key: nothing shown
        out = None
    _cache[key] = (time.time(), out)
    return out


CATALOG_RETRY_S = 300                        # a failed catalog download is tried again after this long


def catalog(pid: str, max_age_s: float = 3600) -> list[dict]:
    """The public model list of a provider ([{id, name, free}]), cached an hour; [] when it has none or is offline."""
    p = get(pid)
    url = (p or {}).get("catalog")
    if not url:
        return []
    if url == "models.dev":                  # a vendor's own API: its models that write text and call tools
        from maxxing.engines import pricelist
        return [{"id": f"{pid}/{mid}", "name": m.get("name") or mid, "free": False}
                for mid, m in sorted((pricelist.direct().get(pid) or {}).items())]
    hit = _cache.get("catalog:" + pid)
    old = list(hit[1]["list"]) if hit and hit[1] else []
    if hit and time.time() - hit[0] < max_age_s and old:
        return old
    failed = _cache.get("catalog-failed:" + pid)
    if failed and time.time() - failed[0] < CATALOG_RETRY_S:    # offline: not waited for again on every opening
        return old
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "harness"}), timeout=15) as r:
            data = (json.loads(r.read()) or {}).get("data") or []
    except Exception:  # noqa: BLE001
        _cache["catalog-failed:" + pid] = (time.time(), None)
        return old
    _cache.pop("catalog-failed:" + pid, None)
    if not isinstance(data, list):           # an external answer: `data` that is not a list carries no model
        data = []
    got = []
    for m in data:
        if isinstance(m, dict) and isinstance(m.get("id"), str):
            pr = m.get("pricing")
            pr = pr if isinstance(pr, dict) else {}      # an external answer: a price that is not an object is none
            free = m["id"].endswith(":free") or (str(pr.get("prompt")) == "0" and str(pr.get("completion")) == "0")
            got.append({"id": f"{pid}/{m['id']}", "name": str(m.get("name") or m["id"])[:120], "free": free})
    if not got and old:                      # an empty answer never replaces a good list (asked again next time)
        return old
    _cache["catalog:" + pid] = (time.time(), {"list": got})
    return got
