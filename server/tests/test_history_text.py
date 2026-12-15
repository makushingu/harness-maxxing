"""The catch-up history handed to an engine that did not take part: read line by line, same text as before."""
import json
import random
import tracemalloc

from maxxing.sessions import normalize, runner, store


def _reference(sid: str, start: int, end: int, limit: int) -> str:
    """The former implementation (the whole slice in memory): the output must not change."""
    with open(store.log_path(sid), "rb") as f:
        f.seek(start)
        raw = f.read(end - start)
    parts = []
    for ev in normalize.normalize_lines(raw.decode("utf-8", "replace").split("\n")):
        t, txt = ev.get("type"), ev.get("text")
        if t == "user" and ev.get("source") == "system":
            continue
        if t in ("user", "assistant", "voice_text") and isinstance(txt, str) and txt.strip():
            parts.append(("[ASSISTANT] " if t == "assistant" else "[USER] ") + txt.strip()[:8000])
        elif t == "tool_use":
            parts.append("[DID] " + " ".join(str(ev.get("summary") or ev.get("name") or "").split())[:240])
        elif t == "tool_result" and ev.get("is_error"):
            parts.append("[FAILED] " + " ".join(str(txt or "").split())[:300])
    text = "\n\n".join(parts)
    if len(text) > limit:
        text = text[:limit // 4] + "\n\n[... part of the history left out ...]\n\n" + text[-limit * 3 // 4:]
    return text


def _line(i: int, rnd: random.Random) -> dict:
    text = f"message {i} " + "é" * rnd.randint(0, 3000)
    if i % 3:
        return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}
    return {"type": "user", "message": {"role": "user", "content": text}}


def _session(lines) -> str:
    m = store.new_meta("", "History")
    store.create(m)
    with open(store.log_path(m["id"]), "a", encoding="utf-8") as f:
        for ev in lines:
            f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    return m["id"]


def test_history_text_unchanged_for_any_limit_and_offsets(mx):
    rnd = random.Random(7)
    sid = _session(_line(i, rnd) for i in range(120))
    size = store.log_path(sid).stat().st_size
    for limit in (10, 101, 999, 4001, 60000, 10**7):
        for start, end in ((0, size), (size // 3, size), (17, size - 5), (0, size // 2)):
            assert runner.history_text(sid, start, end, limit) == _reference(sid, start, end, limit)
    assert runner.history_text(sid, size, 0) == ""


def test_history_text_does_not_load_the_whole_slice(mx):
    rnd = random.Random(3)
    big = "x" * 20000
    sid = _session([_line(i, rnd) for i in range(10)] + [
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": f"{i} {big}"}]}}
        for i in range(1600)])
    size = store.log_path(sid).stat().st_size
    assert size > 30_000_000
    tracemalloc.start()
    try:
        out = runner.history_text(sid, 0, size)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8_000_000, peak
    assert out.endswith("1599 " + "x" * 7995) and out == _reference(sid, 0, size, runner.CATCH_UP_MAX)


def test_the_hand_off_summary_is_part_of_the_history(mx):
    """The seed of a continuation (source system, kind seed) is what the new engine must read; a summary request is not."""
    sid = _session([
        {"type": "mx_user", "text": "Write a summary of this session", "source": "system", "kind": "handoff", "at": 1},
        {"type": "mx_user", "text": "Context carried over: the blog runs on Hugo", "source": "system", "kind": "seed",
         "at": 2},
        {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": "Got it."}]}}])
    out = runner.history_text(sid, 0, store.log_size(sid))
    assert "the blog runs on Hugo" in out and "Write a summary" not in out and "Got it." in out
