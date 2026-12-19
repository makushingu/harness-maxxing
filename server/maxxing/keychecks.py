"""Health checks of the Keys vault: a key may hold a command (`maxxing keys check-set NAME "command"`, Settings ->
Keys) that tells whether it still works (a token not revoked, a sign-in cookie not expired). The command runs with
the key in its environment as $NAME, TIMEOUT_S at most; exit code 0 = ok. Its output is kept trimmed to OUT_MAX
characters, the value scrubbed out. Only the owner sets a command (never an agent turn: agent_guard, cmd_keys).

The server runs every check once per PERIOD_S (`run_due`, from the feed's alerts pass): a failure posts ONE
notification (source `keys`, ref `key:<NAME>#check`) naming the agents that use the key; the next success ends it.
"""
from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import signal
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

from . import logs, vault

log = logging.getLogger("maxxing.keychecks")

TIMEOUT_S = 30
OUT_MAX = 300
PERIOD_S = 24 * 3600
SOURCE = "keys"
URL = "/settings/keys"
_running = threading.Lock()
_locks: dict[str, threading.Lock] = {}            # one check of a key at a time ("Run now" during the daily pass)
_locks_guard = threading.Lock()


def _ref(name: str) -> str:
    return f"key:{name}#check"


# a run, with the full lines before it when it is wrapped (`base64` cuts at 76 columns, openssl at 64)
_B64 = re.compile(r"(?:[A-Za-z0-9+/_-]{60,}\r?\n)*[A-Za-z0-9+/_-]{8,}={0,2}")
_ALPHABETS = (re.compile(r"[^A-Za-z0-9+/]"), base64.b64decode), (re.compile(r"[^A-Za-z0-9_-]"), base64.urlsafe_b64decode)
_PIECE = 12                                     # a decoded run holding this many characters of the value in a row


def _hide_pieces(text: str, pieces: set[str]) -> str:
    """The text without any run holding _PIECE characters of the value in a row, "\\" and line ends left out: the
    value folded by the output, written in two parts, or escaped twice in JSON ("ab\\\\\\/cd")."""
    keep = [i for i, c in enumerate(text) if c not in "\\\r\n"]
    flat = "".join(text[i] for i in keep)
    hidden = []                                   # [start, end) in `text`
    for j in range(len(flat) - _PIECE + 1):
        if flat[j:j + _PIECE] in pieces:
            start, end = keep[j], keep[j + _PIECE - 1] + 1
            if hidden and start <= hidden[-1][1]:
                hidden[-1][1] = max(hidden[-1][1], end)
            else:
                hidden.append([start, end])
    for start, end in reversed(hidden):
        text = text[:start] + "[hidden]" + text[end:]
    return text


def _scrub(text: str, value: str) -> str:
    """The output without the value (and without its lines' halves when the value spans several lines), nor any
    base64 that holds it or 12 characters of it in a row (`curl -v -u user:$KEY` prints `Authorization: Basic
    <base64 of user:key>`; `base64` wraps at 76 columns; a URL path glues it to other characters), nor any secret
    the logs hide."""
    if value:
        text = text.replace(value, "[hidden]")
        quoted = json.dumps(value)[1:-1]                                        # in JSON: "\u00e9", "ab\/cd" (PHP)
        for shown in sorted({quoted, quoted.replace("/", "\\/"), value.replace("/", "\\/")} - {value}, key=len,
                            reverse=True):                                  # "\u00E9" too (Java, .NET)
            rx = re.sub(r"\\\\u([0-9a-f]{4})", r"\\\\u(?i:\1)", re.escape(shown))
            text = re.sub(rx, "[hidden]", text)
        encoded = {urllib.parse.quote(value, safe=""), urllib.parse.quote(value), urllib.parse.quote_plus(value)}
        for shown in sorted(encoded - {value}, key=len, reverse=True):          # in a URL: ?key=ab%2Bcd%2F... or %2f
            text = re.sub(re.escape(shown), "[hidden]", text, flags=re.I)
        parts = [value] if len(value) >= 6 else []
        for part in (p.strip() for p in value.splitlines()):
            if len(part) >= 8:
                text = text.replace(part, "[hidden]")
                parts.append(part)

        pieces = {p[i:i + _PIECE] for p in parts for i in range(len(p) - _PIECE + 1)}

        def holds(raw: str) -> bool:
            return any(p in raw for p in parts) or any(raw[i:i + _PIECE] in pieces for i in range(len(raw) - _PIECE + 1))

        def hide(m: re.Match) -> str:
            # every offset: a run glued to a URL path ("/v1/<base64>") does not start on the base64's 4-char boundary
            tok = m.group(0)
            for other, decode in _ALPHABETS:
                clean = other.sub("", tok)
                for i in range(4):
                    chunk = clean[i:]
                    try:
                        raw = decode(chunk[:len(chunk) // 4 * 4]).decode("utf-8", "replace")
                    except (ValueError, TypeError):
                        continue
                    if holds(raw):
                        return "[hidden]"
            return tok
        if parts:
            text = _hide_pieces(text, pieces)
            text = _B64.sub(hide, text)
    return logs.redact(text)


def _trim(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= OUT_MAX else text[:OUT_MAX - 3] + "..."


def _lock_for(name: str) -> threading.Lock:
    with _locks_guard:
        return _locks.setdefault(name, threading.Lock())


def run(name: str, now: float | None = None) -> dict:
    """Run the check of `name` now -> {name, ok, out, at} (stored with the key; `error` when it has no check). Two
    runs of the same key wait for each other: the second sees the first one's notification, never posts another."""
    with _lock_for(name):
        return _run(name, now)


def _run(name: str, now: float | None) -> dict:
    c = vault.checks().get(name)
    value = vault.get(name)
    if not c or value is None:
        return {"name": name, "ok": None, "out": "", "at": None, "error": "no check"}
    env = {**os.environ, name: value}
    for k in [k for k in env if k.startswith("MAXXING_AGENT")]:     # never taken for an agent's turn
        env.pop(k, None)
    at = time.time() if now is None else now
    try:
        p = subprocess.Popen(["/bin/sh", "-c", c["command"]], env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(Path.home()),
                             start_new_session=True)
        try:
            data, _ = p.communicate(timeout=TIMEOUT_S)
            ok = p.returncode == 0
            out = _scrub((data or b"")[:65536].decode("utf-8", "replace"), value).strip() \
                or f"exit code {p.returncode}"
        except subprocess.TimeoutExpired:
            with contextlib.suppress(OSError):
                os.killpg(p.pid, signal.SIGKILL)          # its children too
            p.communicate()
            ok, out = False, f"no answer after {TIMEOUT_S} s"
    except OSError as e:
        ok, out = False, f"cannot run: {e.strerror or e}"
    out = _trim(_scrub(out, value))
    vault.record_check(name, c["command"], ok, out, at)
    try:
        _notify(name, ok, out)
    except Exception:  # noqa: BLE001 - a notification never stops the checks
        log.exception("key check %s: feed", name)
    return {"name": name, "ok": ok, "out": out, "at": at}


def users(name: str) -> list[dict]:
    """The agents whose `keys` hold `name`: [{path, display_name}]."""
    from . import agents
    try:
        return [{"path": a["path"], "display_name": a.get("display_name") or a["name"]}
                for a in agents.list_agents(counts=False) if name in (a.get("keys") or [])]
    except Exception:  # noqa: BLE001
        return []


def _notify(name: str, ok: bool, out: str) -> None:
    from . import feed
    ref = _ref(name)
    if ok:
        feed.resolve(ref, "The next check worked")
        return
    if feed.find(ref):
        return
    who = users(name)
    body = f"{out}\n\n" + (("Agents that use it: " + ", ".join(u["display_name"] for u in who) + ".")
                           if who else "No agent uses it.") + " Replace the key in Settings -> Keys."
    feed.post(f"Key {name}: its check failed", body, "warning", SOURCE, URL, ref=ref)


def due(now: float | None = None) -> list[str]:
    """The keys whose check has not run for PERIOD_S."""
    now = time.time() if now is None else now
    return sorted(k for k, c in vault.checks().items() if not c.get("at") or now - c["at"] >= PERIOD_S)


def run_due(now: float | None = None) -> list[dict]:
    """Run the checks that are due (one pass at a time: a second caller returns at once)."""
    if not _running.acquire(blocking=False):
        return []
    try:
        return [run(n, now) for n in due(now)]
    finally:
        _running.release()


def run_due_background() -> bool:
    """The server's daily pass: the due checks in a thread of their own (each may take TIMEOUT_S) -> started."""
    if not due() or _running.locked():
        return False
    threading.Thread(target=run_due, name="keychecks", daemon=True).start()
    return True
