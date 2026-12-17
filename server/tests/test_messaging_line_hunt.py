"""LINE adapter, bug hunt: signature edge cases, events of separate webhooks reach the core in order (one session for a
burst of photos, not one each), LINE's limits counted in UTF-16 units, a malformed event never drops the others, the
quota refusal and its recovery, postbacks in groups, the reply token through the real core. httpx.MockTransport only."""
from __future__ import annotations

import asyncio
import json

import httpx

from maxxing.messaging import core as mcore
from maxxing.messaging import store
from maxxing.messaging.base import Button
from maxxing.messaging.channels import line

from test_messaging_core import FakeService
from test_messaging_line import SECRET, body_of, deliver, ev, hook, ln, mock, run, text  # noqa: F401 - fixture


def _u16(s: str) -> int:
    return len(s.encode("utf-16-le")) // 2


def test_signature_edge_cases(ln):
    core, ch = ln
    raw = json.dumps({"events": [ev(message=text("hi"))]}).encode()
    sig = line.signature(SECRET, raw)
    assert run(ch.on_webhook("POST", {"x-line-signature": sig}, {}, raw + b" "))[0] == 401      # body changed
    assert run(ch.on_webhook("POST", {"x-line-signature": sig[:-2]}, {}, raw))[0] == 401
    assert run(ch.on_webhook("POST", {"x-line-signature": "é" * 44}, {}, raw))[0] == 401         # never raises
    store.set_secret("line", "channel_secret", None)
    assert run(ch.on_webhook("POST", {"x-line-signature": line.signature("", raw)}, {}, raw))[0] == 401
    assert core.received == []


def test_events_of_separate_webhooks_reach_the_core_in_order(ln, monkeypatch):
    """LINE posts each event on its own: three photos sent at once are one session, in the order sent."""
    _, ch = ln
    store.update("line", owners=["U111"], home="U111")
    svc = FakeService()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    monkeypatch.setattr(mcore, "_topic_dir", lambda path: ch._tmp)
    core = mcore.Core()
    ch.core = core
    core.channels["line"] = ch

    def h(req):
        if req.url.path.endswith("/content"):
            return httpx.Response(200, content=b"img", headers={"content-type": "image/jpeg"})
        return httpx.Response(200, json={"displayName": "Ann"})
    mock(ch, h)

    async def go(tmp):
        ch._tmp = tmp
        for k in range(3):
            raw = json.dumps({"events": [ev(eid=f"e{k}", message={"type": "image", "id": f"m{k}"})]}).encode()
            assert (await ch.on_webhook("POST", {"x-line-signature": line.signature(SECRET, raw)}, {}, raw))[0] == 200
        end = asyncio.get_running_loop().time() + 3
        while len(svc.messages) < 3 and asyncio.get_running_loop().time() < end:
            await asyncio.sleep(0.01)
        await core.stop()
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        run(go(Path(d)))
    assert len(svc.sessions) == 1
    assert [m[2][0].rsplit("/", 1)[-1].split(".")[0] for m in svc.messages] == ["file-m0", "file-m1", "file-m2"]


def test_text_and_labels_fit_in_utf16_units(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "s"}]}))
    run(ch.send("U111", "😀" * 4900, buttons=[[Button("🚀" * 15, "a:1")]]))
    msg = body_of(ch.calls[0])["messages"][0]
    assert _u16(msg["text"]) <= line.TEXT_MAX and msg["text"].startswith("😀") and "�" not in msg["text"]
    label = body_of(ch.calls[0])["messages"][-1]["quickReply"]["items"][0]["action"]["label"]
    assert _u16(label) <= line.LABEL_MAX and label == "🚀" * 10


def test_a_text_rich_in_emojis_is_sent_whole_in_several_messages(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "s"}]}))
    run(ch.send("U111", "😀" * 2600 + "END", buttons=[[Button("ok", "a:1")]]))
    msgs = body_of(ch.calls[0])["messages"]
    assert "".join(m["text"] for m in msgs) == "😀" * 2600 + "END"
    assert all(_u16(m["text"]) <= line.TEXT_MAX for m in msgs) and len(msgs) == 2
    assert "quickReply" in msgs[-1] and "quickReply" not in msgs[0]


def test_a_malformed_event_never_drops_the_others(ln):
    core, ch = ln
    mock(ch, lambda req: httpx.Response(200, json={}))
    bad = ev(eid="b", source={"type": "group", "groupId": "C1", "userId": "U1"},
             message=text("@Bot hi", mid="mb", mention={"mentionees": [{"index": "x", "length": 4, "isSelf": True}]}))
    good = ev(eid="g", message=text("fine", mid="mg"))
    run(deliver(core, ch, bad, good))
    assert [i.text for i in core.received] == ["fine"]


def test_postback_in_a_group_and_sticker(ln):
    core, ch = ln
    mock(ch, lambda req: httpx.Response(200, json={}))
    src = {"type": "group", "groupId": "Cgrp", "userId": "U222"}
    run(deliver(core, ch, ev("postback", source=src, eid="p1", postback={"data": "al:3:ok"}),
                ev(eid="s1", message={"type": "sticker", "id": "st", "packageId": "1", "stickerId": "2"})))
    assert [(c, u, d) for c, u, d, _ in core.buttons] == [("Cgrp", "U222", "al:3:ok")]
    assert core.buttons[0][3].extra["reply_token"] == "rt-p1" and not core.received


def test_quota_refusal_then_free_replies_recover(ln):
    _, ch = ln
    ch._quota_at = 10 ** 12

    def h(req):
        if req.url.path.endswith("/push"):
            return httpx.Response(429, json={"message": "You have reached your monthly limit."})
        return httpx.Response(200, json={"sentMessages": [{"id": "r1"}]})
    mock(ch, h)
    try:
        run(ch.send("U111", "late answer"))
    except line.ChannelError as e:
        assert e.code == "quota"
    assert not ch.health()["ok"] and "monthly" in ch.health()["error"]
    from maxxing.messaging.base import Incoming
    inc = Incoming(chat="U111", user="U111", msg_id="m1", extra={"reply_token": "rt", "reply_at": 10 ** 10})
    run(ch.send("U111", "free reply", incoming=inc))
    assert ch.health()["ok"]


def test_real_core_answer_uses_reply_then_push(ln, monkeypatch):
    """Through the real core: the refusal to a stranger is a free reply; the owner's long answer = 1 reply + pushes."""
    core0, ch = ln
    store.update("line", owners=["U111"], home="U111")
    svc = FakeService()
    svc.ended_turn_text = lambda sid, at=None, died=False: ("para one\n\n" * 800).strip()
    monkeypatch.setattr(mcore, "_service", lambda: svc)
    core = mcore.Core()
    ch.core = core
    core.channels["line"] = ch
    ch._quota_at = 10 ** 12
    mock(ch, lambda req: httpx.Response(200, json={"sentMessages": [{"id": "x"}]} if "message" in req.url.path
                                       else {"displayName": "Ann"}))

    async def go():
        raw = json.dumps({"events": [ev(eid="z", source={"type": "user", "userId": "U999"},
                                        message=text("hi", mid="mz"))]}).encode()
        await ch.on_webhook("POST", {"x-line-signature": line.signature(SECRET, raw)}, {}, raw)
        raw = json.dumps({"events": [ev(eid="o", message=text("hello", mid="mo"))]}).encode()
        await ch.on_webhook("POST", {"x-line-signature": line.signature(SECRET, raw)}, {}, raw)
        for _ in range(300):
            if svc.messages:
                break
            await asyncio.sleep(0.01)
        sid = svc.messages[0][0]
        await core.on_turn_end({"id": sid, "state": "idle", "last_turn": {"refs": [svc.messages[0][4]]}}, None)
        await core.stop()
    run(go())
    sends = [(r.url.path.rsplit("/", 1)[-1], body_of(r)) for r in ch.calls if "/message/" in r.url.path]
    assert sends[0][0] == "reply" and sends[0][1]["replyToken"] == "rt-z"                  # the stranger, free
    kinds = [k for k, _ in sends[1:]]
    assert kinds[0] == "reply" and set(kinds[1:]) == {"push"} and len(kinds) >= 2         # 8000 chars: 1 reply + pushes
