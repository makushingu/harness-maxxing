"""`maxxing agents flow`: how agents are chained (maxxing/agent_flow.py), its CLI and GET /api/agents/flow."""
from __future__ import annotations

import json

from maxxing import agent_flow, agents, cli


def P(name: str, project: str = "acme") -> str:
    return f"projects/{project}/topics/blog/agents/{name}"


def ag(name: str, after: list[str] | None = None, enabled: bool = True, project: str = "acme", **trig) -> dict:
    return {"path": P(name, project), "enabled": enabled,
            "triggers": [{"kind": "agent", "agent": s if "/" in s else P(s), "on": "ok", "match": "", "enabled": True,
                          **trig} for s in after or []]}


def test_chain_of_two():
    f = agent_flow.flow([ag("research"), ag("writer", ["research"], match="report", on="any")])
    assert f["edges"] == [{"from": P("research"), "to": P("writer"), "on": "any", "match": "report"}]
    assert f["roots"] == [P("research")] and f["chains"] == [[P("research"), P("writer")]]
    assert not (f["cycles"] or f["too_deep"] or f["dangling"] or f["disabled"])


def test_chain_of_three_and_fan_out():
    f = agent_flow.flow([ag("a"), ag("b", ["a"]), ag("c", ["b"]), ag("d", ["a"])])
    assert f["roots"] == [P("a")]
    assert f["chains"] == [[P("a"), P("b"), P("c")], [P("a"), P("d")]]
    assert f["too_deep"] == []


def test_cycle_is_reported_once():
    f = agent_flow.flow([ag("a", ["b"]), ag("b", ["a"]), ag("c", ["b"])])
    assert f["cycles"] == [[P("a"), P("b")]]
    assert f["roots"] == []
    assert "Cycle: a -> b -> a (runs stop after 3 hops)" in agent_flow.render_text(f)


def test_too_deep():
    names = ["a", "b", "c", "d", "e"]
    f = agent_flow.flow([ag(n, [names[i - 1]] if i else None) for i, n in enumerate(names)])
    assert f["too_deep"] == [[P(n) for n in names]]
    ok = agent_flow.flow([ag(n, [names[i - 1]] if i else None) for i, n in enumerate(names[:4])])
    assert ok["too_deep"] == []                                   # 3 hops is the limit


def test_dense_graph_is_bounded():
    names = [f"n{i}" for i in range(24)]                          # every agent after all the earlier ones: 2**22 paths
    f = agent_flow.flow([ag(n, names[:i]) for i, n in enumerate(names)])
    assert len(f["chains"]) <= agent_flow.MAX_CHAINS and f["too_deep"]
    loop = agent_flow.flow([ag(n, [m for m in names[:12] if m != n]) for n in names[:12]])
    assert len(loop["chains"]) <= agent_flow.MAX_CHAINS and loop["cycles"]


def test_longer_than_the_limit_is_cut_at_one_hop_past():
    names = [f"n{i}" for i in range(8)]
    f = agent_flow.flow([ag(n, [names[i - 1]] if i else None) for i, n in enumerate(names)])
    assert f["too_deep"] == [[P(n) for n in names[:5]]] and f["roots"] == [P("n0")]


def test_dangling_source():
    f = agent_flow.flow([ag("writer", [P("gone")])])
    assert f["edges"] == [] and f["dangling"][0]["from"] == P("gone") and f["dangling"][0]["to"] == P("writer")
    assert "no longer exists" in agent_flow.render_text(f)


def test_disabled_trigger_ignored_and_disabled_agent_noted():
    f = agent_flow.flow([ag("a"), {**ag("b", ["a"]), "triggers": [{**ag("b", ["a"])["triggers"][0], "enabled": False}]},
                         ag("c", ["a"], enabled=False)])
    assert [e["to"] for e in f["edges"]] == [P("c")]
    assert f["disabled"] == [P("c")]
    assert agent_flow.flow([])["edges"] == []


def test_feed_triggers_are_not_links():
    a = {"path": P("a"), "enabled": True, "triggers": [{"kind": "feed", "source": "shop"}]}
    assert agent_flow.flow([a, ag("b", ["a"])])["edges"][0]["from"] == P("a")
    assert agent_flow.flow([a])["edges"] == []


def test_project_filter():
    rows = [ag("a"), ag("b", ["a"]), ag("x", project="other"), ag("y", ["x"], project="other")]
    f = agent_flow.flow(rows, "acme")
    assert [e["to"] for e in f["edges"]] == [P("b")]


def test_render_text_and_mermaid():
    f = agent_flow.flow([ag("research"), ag("writer", ["research"], match="report")])
    assert 'research -> writer (on ok, match "report")' in agent_flow.render_text(f)
    assert agent_flow.render_text(agent_flow.flow([])).startswith("No agent is chained")
    m = agent_flow.render_mermaid(f).splitlines()
    assert m[0] == "graph LR" and m[1] == '  n0["research"] -->|ok: report| n1["writer"]'


def test_cli_and_api(client, topic, capsys):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    for n in ("writer", "editor"):
        assert client.post("/api/agents", json={"topic_path": topic, "name": n}).status_code == 200
    assert cli.main(["agents", "after", "editor", "writer"]) == 0
    capsys.readouterr()
    assert cli.main(["agents", "flow", "--json"]) == 0
    f = json.loads(capsys.readouterr().out)
    assert f["chains"] == [[P("writer"), P("editor")]]
    assert cli.main(["agents", "flow"]) == 0 and "writer -> editor (on ok)" in capsys.readouterr().out
    assert cli.main(["agents", "flow", "--mermaid", "--project", "acme"]) == 0
    assert capsys.readouterr().out.startswith("graph LR")
    assert client.get("/api/agents/flow").json() == f
    assert client.get("/api/agents/flow?project=nope").json()["edges"] == []
    assert agents.MAX_DEPTH == f["max_depth"]
