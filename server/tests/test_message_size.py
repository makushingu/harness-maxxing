"""A message, and the messages waiting behind a turn, have a size limit: the queue lives in the session's meta, read
and written again by every change of the session (8 queued messages of 5 MB made a 42 MB meta, every write slow)."""
from __future__ import annotations

import time

from maxxing.sessions import service, store


def test_a_huge_message_is_refused_and_the_queue_stays_bounded(client, topic, monkeypatch):
    monkeypatch.setattr(service, "MESSAGE_MAX", 1000)
    monkeypatch.setattr(service, "QUEUE_MAX", 2500)
    r = client.post("/api/sessions", json={"path": topic, "message": "a" * 1001})
    assert r.status_code == 413 and "too_long" in r.text
    sid = client.post("/api/sessions", json={"path": topic, "message": "SLOW please"}).json()["id"]
    time.sleep(0.5)
    big = client.post(f"/api/sessions/{sid}/messages", json={"text": "b" * 1001})
    assert big.status_code == 413 and "too_long" in big.text
    codes = [client.post(f"/api/sessions/{sid}/messages", json={"text": "c" * 1000}).status_code for _ in range(4)]
    client.post(f"/api/sessions/{sid}/stop")
    assert codes[:2] == [200, 200] and 413 in codes
    waiting = sum(len(i.get("text") or "") for i in store.read(sid).get("queue") or [])
    assert waiting <= 2500


def test_two_messages_sent_at_once_cannot_overfill_the_queue(client, topic, monkeypatch):
    import threading
    monkeypatch.setattr(service, "QUEUE_MAX", 2500)
    sid = client.post("/api/sessions", json={"path": topic, "message": "SLOW please"}).json()["id"]
    time.sleep(0.5)
    gate, check = threading.Barrier(2, timeout=10), service._check_attachments

    def both_checked(paths):            # both senders passed the size check before either is queued
        gate.wait()
        return check(paths)
    monkeypatch.setattr(service, "_check_attachments", both_checked)
    results: list = []

    def send():
        try:
            service.send_message(sid, "x" * 1300)
            results.append(200)
        except service.SessionError as e:
            results.append(e.status)
    threads = [threading.Thread(target=send) for _ in range(2)]
    [t.start() for t in threads]
    [t.join(15) for t in threads]
    waiting = sum(len(i.get("text") or "") for i in store.read(sid).get("queue") or [])
    client.post(f"/api/sessions/{sid}/stop")
    assert waiting <= 2500 and sorted(results) == [200, 413], (waiting, results)
