"""List prices from OpenRouter's public catalogue: a router listed at "-1" (no fixed price) is an unknown model,
never a negative cost."""
from __future__ import annotations

import json

from maxxing.engines import codex, pricelist

CATALOGUE = {"data": [
    {"id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}},
    {"id": "openai/gpt-6.2-sol", "pricing": {"prompt": "0.000004", "completion": "0.00002"}},
]}
USAGE = {"input": 1000, "output": 1000}


def _catalogue(mx) -> str:
    f = mx["tmp"] / "catalogue.json"
    f.write_text(json.dumps(CATALOGUE))
    return f.as_uri()


def test_a_router_without_a_fixed_price_costs_nothing_in_the_list_prices(mx, monkeypatch):
    monkeypatch.setattr(pricelist, "URL", _catalogue(mx))
    monkeypatch.setattr(pricelist, "_mem", {"at": 0.0, "models": None, "failed": 0.0})
    assert "openrouter/auto" not in pricelist.table()
    assert pricelist.cost_of("openrouter/openrouter/auto", USAGE) == 0.0
    assert pricelist.cost_of("openrouter/openai/gpt-6.2-sol", USAGE) == 0.024


def test_a_router_without_a_fixed_price_costs_nothing_in_codex_prices(mx, monkeypatch):
    monkeypatch.setattr(codex, "PRICES_URL", _catalogue(mx))
    monkeypatch.setattr(codex, "_prices_mem", {"at": 0.0, "models": None})
    monkeypatch.setattr(codex, "_prices_failed", {"at": 0.0})
    assert "openrouter/auto" not in codex.prices()
    assert codex.cost_of("openrouter/openrouter/auto", USAGE) == 0.0
    assert codex.cost_of("gpt-6.2-sol", USAGE) == 0.024
