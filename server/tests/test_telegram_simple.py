"""Telegram modes: the simple mode (one chat, replies continue a session), the bell and alerts,
choosing a mode (fake Bot API, fake sessions service)."""
from __future__ import annotations

import asyncio

from _conn_helpers import TG_TOKEN, mx_state, wait_for  # noqa: F401  (fixture)
from maxxing import config
from maxxing.telegram import gateway
from test_telegram import TOPIC, _link, api, svc, tg, ws  # noqa: F401  (fixtures)


def _simple() -> None:
    config.update_config(telegram={"mode": "simple"})


async def _link_simple(api, tg) -> None:
    _simple()
    r = await api.post("/api/telegram/token", json={"token": TG_TOKEN})
    assert r.status_code == 200, r.text
    code = (await api.post("/api/telegram/link")).json()["code"]
    tg.message(f"/start {code}")
    await wait_for(lambda: gateway.link_status()["linked"], what="link")


def _bot(text_part: str, tg) -> dict:
    return next(p for p in tg.sent() if text_part in (p.get("text") or ""))


def _reply_to(p: dict, mid: int) -> dict:
    return {"reply_to_message": {"message_id": mid, "from": {"id": 1, "is_bot": True}, "text": p.get("text", "")}}


async def _start(tg, svc, text: str = "Plan the launch") -> tuple[str, int]:
    """A message, "where?", the topic tapped -> (session id, message id of the user's message)."""
    tg.message(text)
    mid = tg.next_msg
    await wait_for(lambda: any("Where should" in (p.get("text") or "") for p in tg.sent()), what="where?")
    tg.callback(f"w:0:{gateway._path_hash(TOPIC)}")
    await wait_for(lambda: any(m["text"] == text for m in svc.sent), what="sent")
    return next(m["sid"] for m in svc.sent if m["text"] == text), mid


async def test_simple_mode_no_threads_and_replies_continue(api, tg, svc):
    await _link_simple(api, tg)
    assert gateway.mode() == "simple" and gateway.status()["mode"] == "simple"
    await asyncio.sleep(0.3)
    assert not tg.sent("createForumTopic")                       # no Crons / Alerts / Notifications either
    assert "reply to a message" in _bot("Linked to Harness", tg)["text"]
    sid, mid = await _start(tg, svc)
    assert svc.sessions[sid]["path"] == TOPIC and svc.sessions[sid]["source"] == "telegram"
    assert not tg.sent("createForumTopic")
    svc.finish(sid, "Here is the plan")
    await wait_for(lambda: any(p.get("text") == "Here is the plan" for p in tg.sent()), what="answer")
    ans = _bot("Here is the plan", tg)
    assert ans["reply_parameters"]["message_id"] == mid and ans.get("message_thread_id") is None
    # the answer's message id (bound to the session)
    bound = gateway._msgs_all()
    answer_mid = max(int(k.split(":")[1]) for k, v in bound.items() if v.get("sid") == sid)
    tg.message("and the budget?", **_reply_to(ans, answer_mid))
    await wait_for(lambda: len(svc.sent) == 2, what="continued")
    assert svc.sent[1]["sid"] == sid
    assert "Replying to" not in svc.sent[1]["text"]               # the bot's own answer is not quoted back
    # replying to my own first message continues it too
    svc.finish(sid, "Budget: 1k")
    await wait_for(lambda: any(p.get("text") == "Budget: 1k" for p in tg.sent()), what="second answer")
    tg.message("one more", reply_to_message={"message_id": mid, "from": {"id": 555, "is_bot": False}, "text": "x"})
    await wait_for(lambda: len(svc.sent) == 3, what="reply to own message")
    assert svc.sent[2]["sid"] == sid


async def test_simple_mode_continue_button_and_commands(api, tg, svc):
    await _link_simple(api, tg)
    sid, _ = await _start(tg, svc)
    svc.finish(sid, "done")
    await wait_for(lambda: any(p.get("text") == "done" for p in tg.sent()), what="answer")
    # a new message (not a reply): "↩ Continue" the last session is offered first
    n = len(tg.sent())
    tg.message("also this")
    await wait_for(lambda: any("Where should" in (p.get("text") or "") for p in tg.sent()[n:]), what="where? 2")
    where = next(p for p in tg.sent()[n:] if "Where should" in (p.get("text") or ""))
    first = where["reply_markup"]["inline_keyboard"][0][0]
    assert first["callback_data"] == "w:0:s" and "Continue" in first["text"]
    tg.callback("w:0:s")
    await wait_for(lambda: len(svc.sent) == 2, what="continued")
    assert svc.sent[1]["sid"] == sid and svc.sent[1]["text"] == "also this"
    # /stop without a reply: the last session
    tg.message("/stop")
    await wait_for(lambda: sid in svc.stopped, what="/stop")
    # /status replying to nothing still knows the session; /sessions lists it and a tap posts a card to reply to
    tg.message("/sessions")
    await wait_for(lambda: any(p.get("reply_markup") and "Recent sessions" in (p.get("text") or "")
                               for p in tg.sent()), what="/sessions")
    tg.callback(f"o:{sid}")
    await wait_for(lambda: any("Reply to this message" in (p.get("text") or "") for p in tg.sent()), what="card")
    # /help is the simple one
    tg.message("/help")
    await wait_for(lambda: any("continue a recent session" in (p.get("text") or "") for p in tg.sent()), what="/help")


async def test_bell_follows_the_turn_not_the_session(api, tg, svc):
    await _link_simple(api, tg)
    config.update_config(public_url="https://ui.example.com")
    sid, _ = await _start(tg, svc)
    svc.update_session(sid, notify=True)
    svc.finish(sid, "phone answer")                              # a Telegram turn: answered, no bell
    await wait_for(lambda: any(p.get("text") == "phone answer" for p in tg.sent()), what="answer")
    await asyncio.sleep(0.3)
    assert not any("✅ <b>" in (p.get("text") or "") for p in tg.sent())
    # the same session continued in the web UI: the bell rings in the main chat (it used to stay silent)
    svc.send_message(sid, "from the browser", source="web")
    svc.finish(sid, "web answer")
    await wait_for(lambda: any("✅ <b>" in (p.get("text") or "") for p in tg.sent()), what="bell")
    bell = next(p for p in tg.sent() if "✅ <b>" in (p.get("text") or ""))
    assert bell.get("message_thread_id") is None and not bell.get("disable_notification")
    bound = gateway._msgs_all()
    assert sum(1 for v in bound.values() if v.get("sid") == sid) >= 3    # message, answer, bell…
    # a job's turn never rings
    job = svc.create_session(TOPIC, title="Nightly", source="cron", cron=True, notify=True)["id"]
    svc.send_message(job, "run", source="cron")
    n = len(tg.sent())
    svc.finish(job, "ok")
    await asyncio.sleep(0.3)
    assert len(tg.sent()) == n


def test_mode_of_older_installs(mx_state):
    def set_tg(**kw) -> None:
        def fn(t: dict) -> None:
            t.pop("mode", None)
            t.update(kw)
        gateway.mutate_tg(fn)
    set_tg(session_threads={}, threads={})
    assert gateway.mode() == "simple"                              # nothing yet: a new install
    set_tg(threads={"#crons": 5, "#alerts": 6})
    assert gateway.mode() == "threads"                             # it had threads: kept
    set_tg(mirror_web=True, mirror_web_chosen=True)
    assert gateway.mode() == "mirror"
    gateway.mutate_tg(lambda t: t.__setitem__("chat_id", 555))
    gateway._settle_mode()
    assert config.read_json(config.config_path(), {})["telegram"]["mode"] == "mirror"
    gateway.update_settings(mirror_web=False)                      # older clients
    assert gateway.mode() == "threads"


async def test_threads_to_simple_deletes_the_threads(api, tg, svc):
    await _link(api, tg)                                           # threads mode (test default)
    web = svc.create_session(TOPIC, title="Plan", source="web")["id"]
    await api.post("/api/telegram/sync")
    tid = gateway.thread_of(web)
    agent_tid = tg.next_thread + 100
    tg.topics[agent_tid] = "🤖 Writer · acme/blog"
    gateway.mutate_tg(lambda t: t.__setitem__("agent_threads", {"projects/acme/topics/blog/agents/writer":
                                                                  {"tid": agent_tid, "name": "x"}}))
    r = await api.put("/api/telegram/settings", json={"mode": "simple"})
    assert r.json()["mode"] == "simple" and r.json()["deleting"] == 4  # the session + Crons, Alerts, Notifications
    await wait_for(lambda: gateway.tg_config()["session_threads"] == {} and gateway.tg_config()["threads"] == {},
                   what="purged")
    assert tid not in tg.topics and agent_tid in tg.topics         # agents keep their thread
    # back to threads: the sync makes them again
    await api.put("/api/telegram/settings", json={"mode": "threads"})
    await api.post("/api/telegram/sync")
    assert gateway.thread_of(web) and set(gateway.tg_config()["threads"]) == {"#crons", "#alerts", "#feed"}


async def test_feed_alerts_buttons_call_feed_act(api, tg, svc, monkeypatch):
    await _link_simple(api, tg)
    from maxxing import feed, health
    acted: list = []
    ev = {"id": 7, "source": "agents", "level": "warning", "title": "Writer asks", "body": "rm -rf build",
          "url": "/agents/acme/blog/writer", "count": 1, "read": False, "ref": "approval:r1", "agent": None,
          "actions": [{"id": "allow", "label": "Allow", "style": "primary"},
                      {"id": "deny", "label": "Deny", "style": "danger"},
                      {"id": "open", "label": "Open", "style": "link"}],
          "resolved": None, "resolution": None, "telegram": "off"}

    def act(eid, action, by="web"):
        acted.append((eid, action, by))
        return {**ev, "actions": [], "resolved": 1.0, "resolution": "Allowed on Telegram"}
    monkeypatch.setattr(feed, "act", act, raising=False)
    gateway.post_alert(ev)                                         # an approval goes even with "off"
    await wait_for(lambda: any("Writer asks" in (p.get("text") or "") for p in tg.sent()), what="alert")
    p = _bot("Writer asks", tg)
    assert [b["callback_data"] for b in p["reply_markup"]["inline_keyboard"][0]] == ["al:7:allow", "al:7:deny"]
    assert not p.get("disable_notification") and p.get("message_thread_id") is None
    mid = gateway._notes()["al:7"][1]
    # an older message with the same event id (feed.db recreated) decides nothing, and loses its buttons
    tg.callback("al:7:allow", message_id=mid + 100)
    await wait_for(lambda: any(q.get("message_id") == mid + 100 for q in tg.sent("editMessageReplyMarkup")),
                   what="stale buttons cleared")
    assert acted == []
    tg.callback("al:7:allow", message_id=mid)
    await wait_for(lambda: acted == [(7, "allow", "telegram")], what="act")
    await wait_for(lambda: any("Allowed on Telegram" in (q.get("text") or "") for q in tg.sent("editMessageText")),
                   what="edited")
    await wait_for(lambda: "al:7" not in gateway._notes(), what="forgotten")   # resolved: forgotten
    # "off" sends nothing else; "silent" is silent
    gateway.post_alert({**ev, "id": 8, "ref": "agent:x#failed", "title": "Quiet one", "actions": []})
    gateway.post_alert({**ev, "id": 9, "ref": "agent:x#failed", "title": "Soft one", "actions": [],
                        "telegram": "silent", "level": "error", "count": 3})
    await wait_for(lambda: any("Soft one" in (q.get("text") or "") for q in tg.sent()), what="silent")
    assert _bot("Soft one", tg).get("disable_notification") and "×3" in _bot("Soft one", tg)["text"]
    assert not any("Quiet one" in (q.get("text") or "") for q in tg.sent())


async def test_an_alert_answered_while_it_was_sent_loses_its_buttons(api, tg, svc):
    await _link_simple(api, tg)
    from maxxing import feed
    ev = feed.post("Writer asks", "git push", "warning", "agents", "/agents/acme/blog/writer", notify=False,
                   ref="approval:r2", actions=[{"id": "allow", "label": "Allow", "style": "primary"},
                                               {"id": "deny", "label": "Deny", "style": "danger"}])
    feed.update(ev["id"], resolve=True, resolution="Allowed", notify=False)   # answered on the web meanwhile
    gateway.post_alert({**ev, "telegram": "loud"})                           # the send that was under way
    assert _bot("Writer asks", tg)["reply_markup"]["inline_keyboard"][0]
    edit = next(e for e in tg.sent("editMessageText") if "Writer asks" in e["text"])
    assert "Allowed" in edit["text"] and edit["reply_markup"] == {"inline_keyboard": []}
    assert f"al:{ev['id']}" not in gateway._notes()


async def test_an_alert_cut_on_telegram_says_so_and_cannot_be_sent_from_there(api, tg, svc, monkeypatch):
    await _link_simple(api, tg)
    from maxxing import feed
    acted: list = []
    real = feed.act
    monkeypatch.setattr(feed, "act", lambda eid, action, by="web": acted.append(action) or real(eid, action, by))
    body = "From: me@x\nTo: you@y\nSubject: Contract\n\n" + "word " * 400 + "the end [...]"
    ev = feed.post("Writer wants to send an e-mail", body, "warning", "mail", "/mail", notify=False, ref="mailsend:o_1",
                   actions=[{"id": "allow", "label": "Send", "style": "primary"},
                            {"id": "deny", "label": "Refuse", "style": "danger"},
                            {"id": "open", "label": "Open", "style": "link"}])
    gateway.post_alert({**ev, "telegram": "loud", "attachments": [{"name": "contract.pdf"}, "id-scan.jpg"]})
    p = _bot("Writer wants to send", tg)
    assert "(cut, open it to see all)" in p["text"] and "📎 contract.pdf, id-scan.jpg" in p["text"]
    assert [b["callback_data"] for b in p["reply_markup"]["inline_keyboard"][0]] == [f"al:{ev['id']}:deny"]
    # a Send button of a message posted before: refused, nothing sent
    tg.callback(f"al:{ev['id']}:allow", message_id=gateway._notes()[f"al:{ev['id']}"][1])
    await wait_for(lambda: any(q.get("text") == "…(cut, open it to see all)" for q in tg.sent("answerCallbackQuery")),
                   what="refused")
    assert acted == [] and feed.get(ev["id"])["resolved"] is None
    # short enough: whole, Send stays
    short = feed.post("Writer wants to send an e-mail", "To: you@y\n\nHello", "warning", "mail", notify=False,
                      ref="mailsend:o_2", actions=[{"id": "allow", "label": "Send", "style": "primary"}])
    assert "cut" not in gateway._alert_html(short) and gateway._alert_markup(short)


def test_message_map_keeps_the_newest_and_takes_in_the_old_file(mx_state, monkeypatch):
    import time
    old = gateway._msgs_path().with_name("messages.json")
    old.parent.mkdir(parents=True, exist_ok=True)
    config.write_json(old, {"555:1": {"sid": "s_old", "at": time.time() - 10},
                            "555:2": {"sid": "s_gone", "at": time.time() - 61 * 86400}})
    assert gateway.bound(555, 1) == {"sid": "s_old"} and not old.exists()
    monkeypatch.setattr(gateway, "MSGS_KEEP", 3)
    gateway.bind_messages(555, [10, 11], {"sid": "s_a"})
    gateway.bind_messages(555, [12], {"agent": "projects/acme/topics/blog/agents/writer"})
    gateway.bind_messages(555, [10], {"sid": "s_b"})                       # bound again: newest
    assert list(gateway._msgs_all()) == ["555:11", "555:12", "555:10"]     # the oldest and the 60-day-old went
    assert gateway.bound(555, 10) == {"sid": "s_b"} and gateway.bound(555, 1) is None and gateway.bound(556, 10) is None


async def test_reply_to_an_agent_message_in_the_main_chat(api, tg, svc, monkeypatch):
    await _link_simple(api, tg)
    got: list = []

    async def fake(self, msgs, path, texts):
        got.append((path, *texts))
    monkeypatch.setattr(gateway.Gateway, "_agent_message", fake)
    gateway.bind_messages(555, [4242], {"agent": "projects/acme/topics/blog/agents/writer"})
    tg.message("do it again", reply_to_message={"message_id": 4242, "from": {"id": 1, "is_bot": True}, "text": "r"})
    await wait_for(lambda: got, what="agent")
    assert got[0] == ("projects/acme/topics/blog/agents/writer", "do it again") and not svc.sent


async def test_a_long_reply_to_an_agent_split_by_telegram_is_one_run(api, tg, svc, monkeypatch):
    """Only the first part of a split text carries the reply: the rest goes to the same agent run."""
    await _link_simple(api, tg)
    got: list = []

    async def fake(self, msgs, path, texts):
        got.append((path, list(texts)))
    monkeypatch.setattr(gateway.Gateway, "_agent_message", fake)
    agent = "projects/acme/topics/blog/agents/writer"
    gateway.bind_messages(555, [4242], {"agent": agent})
    part1, part2, part3 = "a" * 4096, "b" * 4096, "and publish it on Friday"
    tg.message(part1, reply_to_message={"message_id": 4242, "from": {"id": 1, "is_bot": True}, "text": "r"})
    tg.message(part2)
    tg.message(part3)
    await wait_for(lambda: got, what="agent")
    await asyncio.sleep(gateway.AGENT_GATHER + 0.5)
    assert got == [(agent, [part1, part2, part3])]
    assert not svc.sent and not svc.sessions
    assert not [p for p in tg.sent() if "Where should" in (p.get("text") or "")]
    # a new short message a few seconds later is not a part: it asks where it goes, as before
    tg.message("a new idea")
    await wait_for(lambda: any("Where should" in (p.get("text") or "") for p in tg.sent()), what="where?")
    assert len(got) == 1


async def test_a_long_reply_to_a_session_split_by_telegram_is_one_turn(api, tg, svc):
    await _link_simple(api, tg)
    sid, _ = await _start(tg, svc)
    svc.finish(sid, "Here is the plan")
    await wait_for(lambda: any(p.get("text") == "Here is the plan" for p in tg.sent()), what="answer")
    ans = _bot("Here is the plan", tg)
    answer_mid = max(int(k.split(":")[1]) for k, v in gateway._msgs_all().items() if v.get("sid") == sid)
    asked = len([p for p in tg.sent() if "Where should" in (p.get("text") or "")])
    part1, part2 = "a" * 4096, "b" * 900
    tg.message(part1, **_reply_to(ans, answer_mid))
    tg.message(part2)
    await wait_for(lambda: len(svc.sent) == 2, what="merged turn")
    await asyncio.sleep(gateway.PASTE_WAIT + 0.5)
    assert svc.sent[1]["sid"] == sid and svc.sent[1]["text"] == f"{part1}\n{part2}" and len(svc.sent) == 2
    assert len([p for p in tg.sent() if "Where should" in (p.get("text") or "")]) == asked
    # a short text after a short reply is never taken as a part
    svc.finish(sid, "Second answer")
    await wait_for(lambda: any(p.get("text") == "Second answer" for p in tg.sent()), what="answer 2")
    tg.message("ok", **_reply_to(ans, answer_mid))
    tg.message("something else")
    await wait_for(lambda: len([p for p in tg.sent() if "Where should" in (p.get("text") or "")]) == asked + 1,
                   what="where? for the new message")
    await wait_for(lambda: len(svc.sent) == 3, what="short reply")
    assert svc.sent[2]["text"] == "ok"


async def test_an_alert_with_a_lone_surrogate_is_still_sent(api, tg, svc):
    await _link_simple(api, tg)
    for i, ev in enumerate([{"body": "bad \ud83d end"}, {"body": "see", "attachments": ["a\udc80.png"]}]):
        n = len(tg.sent())
        await asyncio.to_thread(gateway.post_alert, {"id": 70 + i, "title": "Job failed", "level": "error",
                                                     "telegram": "loud", **ev})   # valid JSON, not UTF-8
        assert len(tg.sent()) > n, ev
    assert "bad ? end" in _bot("bad", tg)["text"] and "a?.png" in _bot("📎", tg)["text"]


def test_an_alert_in_emoji_fits_in_one_telegram_message():
    import html
    from maxxing.telegram import format as fmt
    ev = {"id": 1, "title": "😀" * 300, "body": "😀" * 1500, "attachments": ["😀" * 100 + str(i) for i in range(5)],
          "resolved": True, "resolution": "😀" * 200, "level": "error"}
    shown = html.unescape(fmt.strip_tags(gateway._alert_html(ev)))
    assert len(shown.encode("utf-16-le")) // 2 <= 4096                  # Telegram counts UTF-16 units: an emoji is 2
    assert "(cut, open it to see all)" in shown and gateway._alert_cut(ev)
    short = {**ev, "title": "Done", "attachments": [], "resolution": "ok", "body": "😀" * 1500}
    assert not gateway._alert_cut(short) and gateway._alert_html(short).count("😀") == 1500


async def _spoken_answer(api, tg, svc, monkeypatch, mode: str, first: str = "Plan the launch", voice_note: bool = False):
    """A session started from Telegram, answered with `mode` in Settings -> Voice: the (fake) voice notes sent."""
    from maxxing import tts, voice
    ogg = config.state_dir("voice") / "note.ogg"
    ogg.write_bytes(b"OggS-fake")
    made: list[str] = []

    def note(text, voice_id=None, speed=1.0, lang=None, limit=1500):
        made.append(text)
        return {"file": "note.ogg", "seconds": 3.4, "voice": "fr_FR-tom-medium", "cut": False}

    monkeypatch.setattr(tts, "voice_note", note)
    monkeypatch.setattr(tts, "out_dir", lambda: ogg.parent)
    voice.update_settings(telegram_reply=mode)
    await _link_simple(api, tg)
    if voice_note:                                   # the user's message was a voice note (it is only transcribed in real life)
        real = gateway.Gateway._track
        monkeypatch.setattr(gateway.Gateway, "_track", lambda self, *a, **k: real(self, *a, **{**k, "heard": True}))
    sid, _ = await _start(tg, svc, first)
    svc.finish(sid, "Here is the plan")
    await wait_for(lambda: any(p.get("text") == "Here is the plan" for p in tg.sent()), what="answer")
    await asyncio.sleep(0.5)
    return made, tg.sent("sendVoice")


async def test_no_voice_note_answer_by_default(api, tg, svc, monkeypatch):
    made, sent = await _spoken_answer(api, tg, svc, monkeypatch, "off")
    assert made == [] and sent == []


async def test_mode_voice_answers_a_voice_note_with_a_voice_note_and_a_typed_message_with_text(api, tg, svc, monkeypatch):
    made, sent = await _spoken_answer(api, tg, svc, monkeypatch, "voice")
    assert made == [] and sent == []                              # a typed message: the text is enough


async def test_mode_voice_after_a_voice_note(api, tg, svc, monkeypatch):
    made, sent = await _spoken_answer(api, tg, svc, monkeypatch, "voice", voice_note=True)
    assert made == ["Here is the plan"] and len(sent) == 1


async def test_the_answer_goes_as_a_voice_note_too(api, tg, svc, monkeypatch):
    made, sent = await _spoken_answer(api, tg, svc, monkeypatch, "all")
    assert made == ["Here is the plan"] and len(sent) == 1
    v = sent[0]
    assert v["voice"] == {"filename": "note.ogg", "size": 9} and v["duration"] == 3 and v["disable_notification"]
    assert not (config.state_dir("voice") / "note.ogg").exists()   # the file is removed once sent
    assert any(p.get("text") == "Here is the plan" for p in tg.sent())   # the text came first, in full


async def test_stop_replying_to_a_deleted_session_never_stops_the_last_one(api, tg, svc):
    """Simple mode: /stop replying to an answer of a session deleted since says so; the last session (another one)
    keeps running and keeps its queue."""
    await _link_simple(api, tg)
    old, _ = await _start(tg, svc, "First thing")
    svc.finish(old, "first answer")
    await wait_for(lambda: any(p.get("text") == "first answer" for p in tg.sent()), what="answer")
    ans = _bot("first answer", tg)
    answer_mid = max(int(k.split(":")[1]) for k, v in gateway._msgs_all().items() if v.get("sid") == old)
    tg.message("Second thing")                         # a second session, the last one written to from Telegram
    await wait_for(lambda: sum("Where should" in (p.get("text") or "") for p in tg.sent()) == 2, what="where? 2")
    tg.callback(f"w:0:{gateway._path_hash(TOPIC)}")
    await wait_for(lambda: any(m["text"] == "Second thing" for m in svc.sent), what="sent 2")
    new = next(m["sid"] for m in svc.sent if m["text"] == "Second thing")
    assert new != old
    svc.sessions.pop(old)                              # the first one is deleted
    tg.message("/stop", **_reply_to(ans, answer_mid))
    await wait_for(lambda: any("no longer exists" in (p.get("text") or "") for p in tg.sent()), what="gone")
    assert svc.stopped == [] and svc.sessions[new]["state"] == "running"


async def test_continue_goes_to_the_session_the_button_named(api, tg, svc):
    """"↩ Continue <A>" offered, then a reply continues session B (now the last one): the tap still sends the waiting
    message to A, the session it named."""
    await _link_simple(api, tg)
    b_sid, _ = await _start(tg, svc, "Thing B")
    svc.finish(b_sid, "answer B")
    await wait_for(lambda: any(p.get("text") == "answer B" for p in tg.sent()), what="answer B")
    ans_b = _bot("answer B", tg)
    b_mid = max(int(k.split(":")[1]) for k, v in gateway._msgs_all().items() if v.get("sid") == b_sid)
    tg.message("Thing A")
    await wait_for(lambda: sum("Where should" in (p.get("text") or "") for p in tg.sent()) == 2, what="where? 2")
    tg.callback(f"w:0:{gateway._path_hash(TOPIC)}")
    await wait_for(lambda: any(m["text"] == "Thing A" for m in svc.sent), what="sent A")
    a_sid = next(m["sid"] for m in svc.sent if m["text"] == "Thing A")
    svc.finish(a_sid, "answer A")
    await wait_for(lambda: any(p.get("text") == "answer A" for p in tg.sent()), what="answer A")
    n = len(tg.sent())
    tg.message("for A")                                 # not a reply: "where?" with "↩ Continue Thing A"
    await wait_for(lambda: any("Where should" in (p.get("text") or "") for p in tg.sent()[n:]), what="where? 3")
    where = next(p for p in tg.sent()[n:] if "Where should" in (p.get("text") or ""))
    first = where["reply_markup"]["inline_keyboard"][0][0]
    assert "Continue" in first["text"]
    tg.message("for B", **_reply_to(ans_b, b_mid))       # B is now the last session written to
    await wait_for(lambda: any(m["text"] == "for B" for m in svc.sent), what="sent B")
    tg.callback(first["callback_data"])
    await wait_for(lambda: any(m["text"] == "for A" for m in svc.sent), what="continued")
    assert next(m["sid"] for m in svc.sent if m["text"] == "for A") == a_sid


async def test_a_message_queued_meanwhile_never_takes_the_quote_and_voice_of_the_running_one(api, tg, svc, monkeypatch):
    """A voice note runs; a typed message is queued behind it. The voice note's answer still quotes the voice note
    and comes as a voice note (Settings -> Voice: voice), not as the typed message's."""
    from maxxing import tts, voice
    ogg = config.state_dir("voice") / "note.ogg"
    ogg.write_bytes(b"OggS-fake")
    made: list[str] = []

    def note(text, voice_id=None, speed=1.0, lang=None, limit=1500):
        made.append(text)
        return {"file": "note.ogg", "seconds": 3.4, "voice": "fr_FR-tom-medium", "cut": False}

    monkeypatch.setattr(tts, "voice_note", note)
    monkeypatch.setattr(tts, "out_dir", lambda: ogg.parent)
    voice.update_settings(telegram_reply="voice")
    await _link_simple(api, tg)
    real, calls = gateway.Gateway._track, []

    def track(self, *a, **k):                         # the first message was a voice note, the next one typed
        calls.append(1)
        return real(self, *a, **{**k, "heard": len(calls) == 1})
    monkeypatch.setattr(gateway.Gateway, "_track", track)
    sid, mid = await _start(tg, svc, "spoken question")
    tg.message("typed follow-up", reply_to_message={"message_id": mid, "from": {"id": 555, "is_bot": False}, "text": "x"})
    await wait_for(lambda: len(svc.sent) == 2, what="queued")
    svc.finish(sid, "spoken answer")
    await wait_for(lambda: any(p.get("text") == "spoken answer" for p in tg.sent()), what="answer")
    await asyncio.sleep(0.5)
    assert _bot("spoken answer", tg)["reply_parameters"]["message_id"] == mid
    assert made == ["spoken answer"] and len(tg.sent("sendVoice")) == 1


def test_the_cli_says_how_many_threads_telegram_really_deleted(mx_state, monkeypatch, capsys):
    from maxxing import cli, cmd_telegram  # noqa: F401
    gateway.mutate_tg(lambda t: t.update(mode="threads", chat_id=555, threads={"#crons": 5, "#alerts": 6}))
    monkeypatch.setattr(gateway, "token", lambda: "tok")
    monkeypatch.setattr(gateway, "session_threads", lambda: {f"s{k}": {} for k in range(3)})

    async def three() -> int:
        return 3
    monkeypatch.setattr(gateway, "_purge_direct", three)
    assert cli.main(["telegram", "mode", "simple"]) == 0
    out = capsys.readouterr()
    assert "3 thread(s) deleted" in out.out and "2 thread(s) could not be deleted" in out.err
