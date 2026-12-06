"""Final pass on the optimised Telegram bridge: live status reads, state ordering, the merged approval / alert sends,
the notification hooks into the other messaging apps, forget() and the long-text splits on their edges."""
from __future__ import annotations

import asyncio
import time
import types

import pytest

from maxxing import config, twofactor
from maxxing.telegram import format as fmt
from maxxing.telegram import gateway
from _conn_helpers import mx_state  # noqa: F401  (fixture)


# ---- live status --------------------------------------------------------------------------------
class _LogSvc:
    """A session log of `n` tool calls, 10 bytes each, read at most READ_CHUNK bytes at a time (as the real one)."""
    READ_CHUNK = 100

    def __init__(self, n: int) -> None:
        self.events = [{"type": "tool_use", "id": f"t{i}", "name": f"Tool{i}"} for i in range(n)]
        self.reads = 0

    def read_events(self, sid: str, offset: int = 0) -> tuple[list[dict], int]:
        self.reads += 1
        i = offset // 10
        got = self.events[i:i + self.READ_CHUNK // 10]
        return got, offset + 10 * len(got)


class _Out:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.edits: list[str] = []

    async def send_html(self, chat, thread, html, **kw):
        self.sent.append(html)
        return {"message_id": 5}

    async def _edit(self, msg, html, **kw):
        self.edits.append(html)


def _p(started_ago: float) -> dict:
    p = {"chat": 1, "thread": None, "offset": 0}
    gateway.Gateway._reset_status(p)
    p["started"] = time.monotonic() - started_ago
    return p


def test_final_status_counts_every_step_of_a_backlog_bigger_than_one_read(monkeypatch):
    svc = _LogSvc(35)                                   # 350 bytes: four reads of 100
    monkeypatch.setattr(gateway, "_service", lambda: svc)
    out, p = _Out(), _p(0.5)
    asyncio.run(gateway.Gateway._progress(out, "s1", p))   # too early: nothing read, nothing shown
    assert svc.reads == 0 and not out.sent and p["offset"] == 0
    asyncio.run(gateway.Gateway._progress(out, "s1", p, final="ok"))
    assert len(p["steps"]) == 35 and p["offset"] == 350
    assert "35 steps" in out.sent[-1] and "Tool34" in out.sent[-1]


def test_live_status_catches_up_then_edits_at_most_every_few_seconds(monkeypatch):
    svc = _LogSvc(12)
    monkeypatch.setattr(gateway, "_service", lambda: svc)
    out, p = _Out(), _p(gateway.PROGRESS_DELAY + 1)
    asyncio.run(gateway.Gateway._progress(out, "s1", p))
    assert len(out.sent) == 1 and len(p["steps"]) == 12 and p["msg_id"] == 5
    svc.events += [{"type": "tool_use", "id": "late", "name": "Late"}]
    reads = svc.reads
    asyncio.run(gateway.Gateway._progress(out, "s1", p))   # edited just now: no read, no edit
    assert svc.reads == reads and not out.edits
    asyncio.run(gateway.Gateway._progress(out, "s1", p, final="error"))   # the end always edits
    assert len(p["steps"]) == 13 and out.edits and "13 steps" in out.edits[-1]


# ---- state ordering -----------------------------------------------------------------------------
def test_an_older_last_session_write_never_overwrites_a_newer_one(mx_state):
    gateway._note_last("new", 200.0)
    gateway._note_last("old", 100.0)                    # its worker thread ran late
    assert gateway.load_state()["last"] == {"sid": "new", "at": 200.0}
    gateway._note_last("newer", 300.0)
    assert gateway.load_state()["last"]["sid"] == "newer"
    gateway.update_state(last={"sid": "x", "at": "garbage"})   # hand-edited: never blocks a write
    gateway._note_last("y", 1.0)
    assert gateway.load_state()["last"]["sid"] == "y"


# ---- approvals and alerts: one send helper ------------------------------------------------------
@pytest.fixture
def sends(mx_state, monkeypatch):
    calls: list[dict] = []
    box = {"target": None, "ok": True}

    def fake_send(key, parts, silent, markup=None, target=None, sent=None, bind=None):
        calls.append({"key": key, "parts": parts, "silent": silent, "markup": markup, "target": target,
                      "bind": bind})
        if box["ok"] and sent is not None:
            sent.append(900 + len(calls))
        return box["ok"]
    monkeypatch.setattr(gateway, "_send_sync", fake_send)
    monkeypatch.setattr(gateway, "_agent_target", lambda tok, chat, path: box["target"])
    monkeypatch.setattr(gateway, "token", lambda: "1:x")
    gateway.mutate_tg(lambda t: t.update(chat_id=-100))
    return calls, box


def test_send_for_agent_binds_replies_only_outside_the_agents_thread(sends):
    calls, box = sends
    assert gateway._send_for_agent("1:x", -100, "", "h", True, None) == (-100, 901)
    assert calls[-1]["bind"] is None and calls[-1]["silent"] is True
    box["target"] = (-100, 77)                          # the agent's own thread: a reply there reaches it anyway
    assert gateway._send_for_agent("1:x", -100, "projects/a/topics/b/agents/w", "h", False, {"k": 1}) == (-100, 902)
    assert calls[-1]["bind"] is None and calls[-1]["target"] == (-100, 77) and calls[-1]["markup"] == {"k": 1}
    box["target"] = (-100, None)                        # main chat: replies bound to the agent
    gateway._send_for_agent("1:x", -100, "projects/a/topics/b/agents/w", "h", False, None)
    assert calls[-1]["bind"] == {"agent": "projects/a/topics/b/agents/w"}
    box["ok"] = False
    assert gateway._send_for_agent("1:x", -100, "", "h", False, None) is None


def test_alert_sound_follows_its_rule(sends, monkeypatch):
    calls, _ = sends
    monkeypatch.setattr(gateway, "_note_set", lambda *a: None)
    for ev, silent in (({"id": 1, "title": "t"}, True), ({"id": 2, "title": "t", "telegram": "loud"}, False),
                       ({"id": 3, "title": "t", "ref": "approval:9"}, False)):
        gateway._alert_send_sync(ev)
        assert calls[-1]["silent"] is silent and calls[-1]["key"] == gateway.ALERTS
    n = len(calls)
    gateway._alert_send_sync({"id": 4, "title": "t", "telegram": "off"})
    assert len(calls) == n


def test_approval_message_is_remembered_with_its_buttons(sends, monkeypatch):
    calls, _ = sends
    notes: dict = {}
    monkeypatch.setattr(gateway, "_note_set", lambda k, v: notes.__setitem__(k, v))
    gateway._approval_send_sync({"id": "r1", "tool": "Bash", "input": {"command": "ls"}})
    assert calls[-1]["silent"] is False
    datas = [b["callback_data"] for row in calls[-1]["markup"]["inline_keyboard"] for b in row]
    assert datas == ["p:r1:allow", "p:r1:deny"]
    assert gateway._approval_msgs["r1"][:2] == (-100, 901) and notes["p:r1"][:2] == [-100, 901]
    gateway._approval_msgs.pop("r1", None)


# ---- the other messaging apps: never raise, follow the sign-in switch ---------------------------
def test_messaging_hooks_never_raise_and_respect_login_alerts(mx_state, monkeypatch):
    from maxxing.messaging import notify
    got: list[tuple] = []
    monkeypatch.setattr(notify, "report", lambda kind, md, silent=False: got.append((kind, md, silent)))
    gateway.alert("signed in")
    gateway.system_alert("update failed")
    gateway.notify_cron_report("Job", "out", markdown=False)
    assert [g[0] for g in got] == ["system", "system", "crons"] and got[0][2] is True and got[1][2] is False
    gateway.mutate_tg(lambda t: t.update(login_alerts=False))
    got.clear()
    gateway.alert("signed in")
    gateway.system_alert("x")
    assert [g[0] for g in got] == ["system"]

    def boom(*a, **k):
        raise RuntimeError("app down")
    monkeypatch.setattr(notify, "report", boom)
    gateway.alert("a")
    assert gateway.system_alert("b") is False
    gateway.notify_agent("projects/a/topics/b/agents/w", "done")
    gateway.notify_cron_report("Job", "out")


# ---- forget() -----------------------------------------------------------------------------------
@pytest.mark.parametrize("others", [[], ["slack"]])
def test_forget_keeps_two_step_only_when_another_app_answers(mx_state, monkeypatch, others):
    forgot: list[bool] = []
    monkeypatch.setattr(twofactor, "apps", lambda: list(others))
    monkeypatch.setattr(twofactor, "forget_devices", lambda: forgot.append(True))
    gateway.mutate_tg(lambda t: t.update(chat_id=-100, two_factor=True, session_threads={"s": {"tid": 3}}))
    gateway.update_state(last={"sid": "s", "at": 1.0})
    asyncio.run(gateway.forget())
    tg = gateway.tg_config()
    assert tg["chat_id"] is None and tg["session_threads"] == {} and gateway.load_state() == {}
    assert bool(tg.get("two_factor")) is bool(others)
    assert forgot == ([] if others else [True])


# ---- splits on their edges ----------------------------------------------------------------------
def test_splits_on_the_edges():
    assert fmt.render("") == [] and fmt.plain("") == [""]
    assert fmt.plain("a" * 4096) == ["a" * 4096]                       # exactly at the limit: one message
    assert all(fmt._u16(x) <= 4096 for x in fmt.plain("a" * 4097)) and len(fmt.plain("a" * 4097)) == 2
    emoji = "😀" * 2048                                                  # 4096 UTF-16 units
    assert fmt.plain(emoji) == [emoji]
    parts = fmt.plain(emoji + "😀")
    assert len(parts) == 2 and all(fmt._u16(x) <= 4096 for x in parts)
    assert "".join(parts).replace("\n", "") == emoji + "😀"            # cut between code points, never in a pair
    assert fmt.plain("a\r\nb") == ["a\r\nb"]
    lines = "\n".join("x" * 99 for _ in range(41))                       # 41 * 100 - 1 = 4099
    parts = fmt.plain(lines)
    assert [fmt._u16(x) for x in parts] == [4099 - 100, 99]
    parts = fmt.render("&" * 5000 + "\n" + "b")
    assert all(fmt._u16(x) <= 4096 for x in parts) and fmt.strip_tags("".join(parts)).count("&") == 5000
    code = "```py\n" + "\n".join("<" * 100 for _ in range(200)) + "\n```"
    parts = fmt.render(code)
    assert len(parts) > 1 and all(x.startswith("<pre>") and x.endswith("</pre>") and fmt._u16(x) <= 4096 for x in parts)
