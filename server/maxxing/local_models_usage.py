"""Usage of the local models (the Usage tab of the Local models page): what each model did, day by day, and who
asked for it - an API key of the gateway (api/local_models.py) or Harness itself (dictation: voice.py, reading
aloud: tts.py, wherever they are called from).

- Counted only while the feature is on (`local_models_feature`); a model called straight on its engine's own port
  (Ollama's 11434...) never goes through Harness and is not counted.
- `<state>/local_models_usage.json` = {"days": {"YYYY-MM-DD": {"<model>\\t<via>": {req, err, in, out, ms, audio_s,
  chars, gen_ms}}}}, the day in the Harness time zone (sessions/store.day_of), DAYS days kept. `via`: `key:<id>` or `harness`.
  `in` / `out`: tokens as the engine reports them (`usage` of the answer, streams too); a stream without `usage`
  counts one output token per chunk that carries text (what Ollama and llama.cpp send). `ms`: from the request to the
  last byte; `gen_ms` the same for the answers that had output tokens (the speed: out / gen_ms). `audio_s`: seconds heard (dictation) or spoken (voice). `chars`: characters read aloud.
- Counted in memory, written at most every FLUSH_S seconds (a timer writes what the last call left), before every
  read (summary()), when the gateway shuts down and when the process exits.
- `via` comes from a context variable the gateway sets for the request (to_thread copies it): everything else is
  Harness.
"""
from __future__ import annotations

import atexit
import contextvars
import fcntl
import json
import logging
import math
import threading
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from . import config

log = logging.getLogger("maxxing.local_models_usage")

DAYS = 31
FLUSH_S = 30.0
FIELDS = ("req", "err", "in", "out", "ms", "gen_ms", "audio_s", "chars")
HARNESS = "harness"
CAP = 10**9                     # a counter of one call (an engine may report anything: 1e308 tokens...)

via: contextvars.ContextVar[str] = contextvars.ContextVar("local_models_via", default=HARNESS)

_lock = threading.Lock()
_pending: dict[str, dict[str, dict[str, float]]] = {}    # day -> "model\tvia" -> counters not written yet
_flushed = time.monotonic()
_timer: threading.Timer | None = None                    # writes the counters of a call that no other call follows
_writer: threading.Thread | None = None                  # the last writer thread record() started


def _path() -> Path:
    return config.STATE / "local_models_usage.json"


def _on() -> bool:
    try:
        return bool(config._setting("local_models_feature"))
    except Exception:  # noqa: BLE001 - counting never fails a request
        return False


def record(model: str, *, ok: bool = True, ms: float = 0, tokens_in: int = 0, tokens_out: int = 0,
           audio_s: float = 0, chars: int = 0, who: str | None = None, when: float | None = None) -> None:
    """Count one call of `model` (never raises)."""
    global _flushed, _writer
    try:
        if not model or not _on():
            return
        from .sessions.store import day_of
        day = day_of(when or time.time())
        key = f"{model[:200]}\t{who or via.get()}"
        with _lock:
            c = _pending.setdefault(day, {}).setdefault(key, dict.fromkeys(FIELDS, 0))
            c["req"] += 1
            c["err"] += 0 if ok else 1
            c["in"] += max(0, min(CAP, int(_num(tokens_in))))
            c["out"] += max(0, min(CAP, int(_num(tokens_out))))
            c["ms"] += max(0, int(ms or 0))
            c["gen_ms"] += max(0, int(ms or 0)) if tokens_out else 0
            c["audio_s"] += max(0.0, float(audio_s or 0))
            c["chars"] += max(0, int(chars or 0))
            due = time.monotonic() - _flushed > FLUSH_S
            if due:
                _flushed = time.monotonic()          # one writer thread at a time
            else:
                _arm()
        if due:                              # never the file on the caller's thread (the gateway's is the event loop)
            _writer = threading.Thread(target=flush, name="local-models-usage", daemon=True)
            _writer.start()
    except Exception:  # noqa: BLE001
        log.exception("could not count a local model call")


def _arm() -> None:
    """(under _lock) Write the pending counters in FLUSH_S seconds even if no other call comes."""
    global _timer
    if _timer is None:
        _timer = threading.Timer(FLUSH_S, _timed_flush)
        _timer.daemon = True
        _timer.start()


def _timed_flush() -> None:
    global _timer
    with _lock:
        _timer = None
    try:
        flush()
    except Exception:  # noqa: BLE001
        log.exception("could not save the usage of the local models")


def _load() -> dict:
    data = config.read_json(_path(), {}) or {}
    days = data.get("days") if isinstance(data, dict) else None
    return {"days": days if isinstance(days, dict) else {}}


def flush() -> None:
    """Add what was counted in memory to the file (and forget the days past DAYS)."""
    global _flushed
    with _lock:
        _flushed = time.monotonic()
        if not _pending:
            return
        pending = {d: dict(v) for d, v in _pending.items()}
        _pending.clear()
    try:                                     # without _lock: record() runs on the event loop, never waits for the file
        with open(_path().with_suffix(".lock"), "a") as lk:   # other processes (voice jobs, CLI) count too
            fcntl.flock(lk, fcntl.LOCK_EX)
            _merge(pending)
    except Exception:  # noqa: BLE001 - kept for the next try
        log.exception("could not save the usage of the local models")
        with _lock:
            for day, rows in pending.items():
                for k, add in rows.items():
                    c = _pending.setdefault(day, {}).setdefault(k, dict.fromkeys(FIELDS, 0))
                    for f in FIELDS:
                        c[f] += add[f]


def _at_exit() -> None:
    """A short-lived process (CLI, voice job) never waits for the timer; a writer thread already took the pending
    counters out of memory: let it finish (a daemon thread dies with the process), then write what is left."""
    w = _writer
    if w is not None and w.is_alive():
        w.join(timeout=5)
    flush()


atexit.register(_at_exit)


def _sound(data: Any) -> bool:
    """The shape _load() reads in full: {"days": {day: {...}}}. Anything else is kept before being written over."""
    days = data.get("days", {}) if isinstance(data, dict) else None
    return isinstance(days, dict) and all(isinstance(v, dict) for v in days.values())


def _merge(pending: dict) -> None:
    data = _load()
    for day, rows in pending.items():
        cur = data["days"].setdefault(day, {})
        if not isinstance(cur, dict):
            cur = data["days"][day] = {}
        for k, add in rows.items():
            row = cur.get(k) if isinstance(cur.get(k), dict) else {}
            cur[k] = {f: round(_num(row.get(f)) + add[f], 3) for f in FIELDS}
    for day in sorted(data["days"])[:-DAYS]:
        del data["days"][day]
    data["days"] = {d: v for d, v in data["days"].items() if isinstance(v, dict)}   # kept aside just below
    config.keep_damaged(_path(), _sound)     # a file that did not parse (or had another shape) was read as empty: keep its history first
    config.write_json(_path(), data, mode=0o600)


def _num(v: Any) -> float:
    """A finite number (0 for anything else), at most CAP * CAP: the sums of summary() stay convertible to int."""
    try:
        f = float(v) if v is not None else 0.0
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return max(-float(CAP * CAP), min(f, float(CAP * CAP))) if math.isfinite(f) else 0.0


def summary(days: int = 30) -> dict:
    """The Usage tab: totals, per day, per model, per caller over the last `days` days (today included)."""
    from .sessions.store import day_of
    flush()
    days = max(1, min(DAYS, int(days)))
    data = _load()["days"]
    now = time.time()
    today = date.fromisoformat(day_of(now))              # calendar days: a 23 h or 25 h (DST) day is neither skipped nor repeated
    wanted = [(today - timedelta(days=i)).isoformat() for i in range(days - 1, -1, -1)]
    zero = dict.fromkeys(FIELDS, 0.0)
    total = dict(zero)
    per_day = {d: dict(zero) for d in wanted}
    models: dict[str, dict] = {}
    callers: dict[str, dict] = {}
    for d in wanted:
        rows = data.get(d) if isinstance(data.get(d), dict) else {}
        for k, row in rows.items():
            if not isinstance(row, dict) or "\t" not in k:
                continue
            model, who = k.split("\t", 1)
            vals = {f: _num(row.get(f)) for f in FIELDS}
            for acc in (total, per_day[d], models.setdefault(model, {**zero, "last_day": d, "callers": set()}),
                        callers.setdefault(who, {**zero, "models": set()})):
                for f in FIELDS:
                    acc[f] += vals[f]
            models[model]["last_day"] = max(models[model]["last_day"], d)
            models[model]["callers"].add(who)
            callers[who]["models"].add(model)

    def out(acc: dict) -> dict:
        o = {f: (round(acc[f], 1) if f == "audio_s" else int(acc[f])) for f in FIELDS}
        o["avg_ms"] = int(acc["ms"] / acc["req"]) if acc["req"] else 0
        o["tps"] = round(acc["out"] / (acc["gen_ms"] / 1000), 1) if acc["out"] and acc["gen_ms"] else None
        return o

    return {
        "days": days,
        "total": out(total),
        "per_day": [{"date": d, **out(per_day[d])} for d in wanted],
        "models": sorted(({"model": m, **out(a), "last_day": a["last_day"], "callers": sorted(a["callers"])}
                          for m, a in models.items()), key=lambda r: -r["req"]),
        "callers": sorted(({"via": w, **out(a), "models": sorted(a["models"])} for w, a in callers.items()),
                          key=lambda r: -r["req"]),
    }


# ---- reading the tokens of an answer --------------------------------------------------------------------------
def tokens_of(obj: Any) -> tuple[int, int]:
    """(input, output) tokens of one JSON answer or stream event: OpenAI (`usage.prompt_tokens/completion_tokens`),
    Responses and Anthropic (`usage.input_tokens/output_tokens`, `message.usage` / `response.usage` in streams)."""
    if not isinstance(obj, dict):
        return 0, 0
    found: list[dict] = []
    if isinstance(obj.get("usage"), dict):
        found.append(obj["usage"])
    for k in ("message", "response"):
        if isinstance(obj.get(k), dict) and isinstance(obj[k].get("usage"), dict):
            found.append(obj[k]["usage"])
    tin = tout = 0
    for u in found:
        tin = max(tin, min(CAP, int(_num(u.get("prompt_tokens") or u.get("input_tokens")))))
        tout = max(tout, min(CAP, int(_num(u.get("completion_tokens") or u.get("output_tokens")))))
    return tin, tout


def _has_text(obj: dict) -> bool:
    """A stream chunk that carries generated text (counted as one token when the stream has no `usage`)."""
    for ch in obj.get("choices") or ():
        if isinstance(ch, dict):
            d = ch.get("delta") if isinstance(ch.get("delta"), dict) else {}
            if d.get("content") or d.get("reasoning_content") or d.get("reasoning") or ch.get("text"):
                return True
    if obj.get("type") in ("content_block_delta", "response.output_text.delta"):
        return True
    return False


class Meter:
    """Reads the tokens of an answer while it is relayed (feed() every chunk, done() at the end)."""
    MAX_BODY = 2_000_000                 # a plain JSON answer is parsed only up to this size (images are bigger)

    def __init__(self, content_type: str):
        ct = (content_type or "").lower()
        self.sse = "event-stream" in ct
        self.json = "json" in ct
        self.buf = bytearray()
        self.tin = self.tout = self.chunks = 0
        self.too_big = False

    def feed(self, data: bytes) -> None:
        try:
            if self.sse:
                self.buf += data
                while (i := self.buf.find(b"\n")) >= 0:
                    line = bytes(self.buf[:i]).strip()
                    del self.buf[:i + 1]
                    self._line(line)
                if len(self.buf) > self.MAX_BODY:     # a line that never ends
                    self.buf.clear()
            elif self.json and not self.too_big:
                self.buf += data
                if len(self.buf) > self.MAX_BODY:
                    self.too_big = True
                    self.buf.clear()
        except Exception:  # noqa: BLE001 - reading never breaks the relay
            log.debug("meter", exc_info=True)

    def _line(self, line: bytes) -> None:
        if not line.startswith(b"data:"):
            return
        raw = line[5:].strip()
        if not raw or raw == b"[DONE]":
            return
        try:
            obj = json.loads(raw)
        except ValueError:
            return
        if not isinstance(obj, dict):
            return
        tin, tout = tokens_of(obj)
        self.tin, self.tout = max(self.tin, tin), max(self.tout, tout)
        if _has_text(obj):
            self.chunks += 1

    def done(self) -> tuple[int, int]:
        try:
            if self.sse and self.buf:
                self._line(bytes(self.buf).strip())
            elif self.json and self.buf and not self.too_big:
                obj = json.loads(bytes(self.buf))
                self.tin, self.tout = tokens_of(obj)
        except Exception:  # noqa: BLE001
            pass
        self.buf = bytearray()
        return self.tin, self.tout or self.chunks
