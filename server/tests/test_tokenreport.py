"""`maxxing sessions token-report`: reads Claude Code transcripts (synthetic ones here)."""
from __future__ import annotations

import json

from maxxing.engines import claude_tokenreport as tokenreport


def _assistant(mid, ctx_read, write, out=100, at="2026-10-16T10:00:00Z", model="claude-opus-5-5", tool=None):
    content = [{"type": "tool_use", "id": tool[0], "name": tool[1], "input": {}}] if tool else []
    return {"type": "assistant", "timestamp": at, "message": {
        "id": mid, "model": model, "role": "assistant", "content": content,
        "usage": {"input_tokens": 1, "cache_creation_input_tokens": write, "cache_read_input_tokens": ctx_read,
                  "output_tokens": out}}}


def _user(text=None, result=None):
    if result:
        return {"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": result[0], "content": result[1]}]}}
    return {"type": "user", "message": {"role": "user", "content": text}}


def _write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r, separators=(",", ":")) for r in rows) + "\n")


def test_report_buckets_rewrites_tools_and_simulation(tmp_path):
    rows = [_user("hello"), _assistant("msg_1", 0, 30_000, tool=("t1", "Bash")),
            _user(result=("t1", "x" * 5000)), _assistant("msg_2", 30_000, 450_000),
            _assistant("msg_2", 30_000, 450_000),                                       # streamed twice: counted once
            _user("next"), _assistant("msg_3", 480_000, 1000, at="2026-10-16T10:05:00Z"),
            _user("later"), _assistant("msg_4", 0, 481_000, at="2026-10-16T12:00:00Z"),  # idle > 1 h: rewritten
            _user(result=("t9", [{"type": "image", "source": {"data": "A" * 99999}}]))]
    _write(tmp_path / "proj" / "s1.jsonl", rows)
    r = tokenreport.report(tmp_path)
    assert r["sessions"] == 1 and r["calls"] == 4
    assert r["cache_rewrites"]["idle"]["count"] == 1 and r["cache_rewrites"]["idle"]["tokens"] == 481_000
    assert r["tool_results"]["Bash"] == 5000 and r["tool_results"]["(images)"] == tokenreport.IMAGE_CHARS
    assert sum(b["calls"] for b in r["buckets"]) == 4 and r["first_call_median"] == 30_001
    sims = {(s["threshold"], s["inside_turns"]): s["vs_no_compaction"] for s in r["compaction"]}
    assert sims[(400_000, True)] <= sims[(400_000, False)] <= 0
    text = tokenreport.render(r)
    assert "cache rewritten mid-session" in text and "between and inside turns" in text


def test_odd_tool_result_lines_are_skipped_not_fatal(tmp_path):
    p = tmp_path / "s.jsonl"
    p.write_text("\n".join([
        '[{"role":"user","type":"tool_result"}]',                                   # a list, not an object
        '{"role":"user","type":"tool_result","message":"text"}',                     # message as text
        json.dumps({"type": "user", "message": {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": ["x"], "content": "abc"}]}}, separators=(",", ":")),
        json.dumps(_assistant("msg_1", 0, 1000), separators=(",", ":")),
    ]) + "\n")
    calls, tools = tokenreport.read_calls(p)
    assert len(calls) == 1 and tools == {"?": 3}


def test_days_also_limits_the_tool_results(tmp_path):
    """`--days` filtered the calls, but the tool results of the whole file were counted."""
    old = dict(_user(result=("t1", "x" * 7000)), timestamp="2020-01-01T10:00:00Z")
    new = dict(_user(result=("t2", "y" * 300)), timestamp="2999-01-01T10:00:00Z")
    _write(tmp_path / "proj" / "s1.jsonl", [_assistant("msg_1", 0, 1000, at="2020-01-01T09:59:00Z", tool=("t1", "Bash")),
                                            old, _assistant("msg_2", 0, 1000, at="2999-01-01T09:59:00Z",
                                                            tool=("t2", "Bash")), new])
    assert tokenreport.report(tmp_path, days=1)["tool_results"] == {"Bash": 300}


def test_the_median_of_an_even_count_is_the_middle_of_its_two_middle_values():
    assert tokenreport._median([100, 900]) == 500 and tokenreport._median([5, 1, 9]) == 5
    assert tokenreport._median([]) == 0
