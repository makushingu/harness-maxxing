"""The turn-end watcher reads only the sessions whose meta changed (inotify) and the running ones, not every meta file
on every pass: its cost no longer grows with the number of sessions kept."""
from __future__ import annotations

import asyncio
import time

from maxxing.sessions import service, store, wake


def _session(state: str = "idle") -> str:
    meta = store.new_meta("projects/acme/topics/blog", "t")
    meta.update(state=state, turns=0)
    store.create(meta)
    return meta["id"]


def _reads(monkeypatch) -> list[str]:
    seen: list[str] = []
    real = store.read

    def spy(sid, *a, **k):
        seen.append(sid)
        return real(sid, *a, **k)
    monkeypatch.setattr(store, "read", spy)
    return seen


def test_a_pass_reads_only_the_changed_and_running_sessions(mx, monkeypatch):
    service._known.clear()
    monkeypatch.setattr(store, "runner_alive", lambda *a, **k: True)
    idle = [_session() for _ in range(20)]
    run = _session("running")
    service._scan(False)                                              # baseline
    store.update(idle[3], state="idle", turns=1, finished_at=time.time())
    seen = _reads(monkeypatch)
    ends, changed, _ = service._scan(True, {idle[3]})
    assert changed and [s["id"] for s, _ in ends] == [idle[3]]       # its turn end is reported
    assert set(seen) <= {idle[3], run}                                # the 19 others are not read
    service._known.clear()


def test_a_running_session_is_checked_without_a_change(mx, monkeypatch):
    """A runner that died leaves its meta unchanged: the running sessions are rechecked by every pass."""
    service._known.clear()
    monkeypatch.setattr(store, "runner_alive", lambda *a, **k: True)
    sid = _session("running")
    service._scan(False)
    monkeypatch.setattr(service, "RUNNING_RECHECK_S", 0.0)
    seen = _reads(monkeypatch)
    service._scan(True, set())
    assert seen == [sid]
    service._known.clear()


def test_a_deleted_session_is_noticed_by_a_changed_only_pass(mx):
    service._known.clear()
    sid = _session()
    service._scan(False)
    store.meta_path(sid).unlink()
    _, changed, ws = service._scan(True, {sid})                       # inotify reports the deleted file too
    assert changed and ws and sid not in service._known
    service._known.clear()


def test_a_changed_only_pass_does_not_list_the_folder(mx, monkeypatch):
    """Every atomic meta write changes the folder, so a listing would read all its entries again on each pass."""
    service._known.clear()
    sid = _session()
    service._scan(False)
    monkeypatch.setattr(store, "list_ids", lambda: (_ for _ in ()).throw(AssertionError("listed")))
    store.update(sid, title="renamed")
    _, changed, _ = service._scan(True, {sid})
    assert changed
    service._known.clear()


def test_without_a_set_every_session_is_read(mx, monkeypatch):
    """No inotify (or the first take after the watch started): the pass reads every meta file, as before."""
    service._known.clear()
    ids = [_session() for _ in range(3)]
    service._scan(False)
    for sid in ids:
        store.update(sid, title="renamed")
    seen = _reads(monkeypatch)
    service._scan(True, None)
    assert set(seen) == set(ids)
    service._known.clear()


def test_take_changed_names_the_sessions_whose_meta_changed(mx):
    a, b = _session(), _session()

    async def run():
        assert wake.start()
        for _ in range(100):
            if wake.active():
                break
            await asyncio.sleep(0.02)
        assert wake.active()
        first = wake.take_changed()                                   # changes before the watch: unknown
        ev = wake.mark(wake.ANY)
        store.update(a, title="renamed")
        assert await wake.wait(ev, 3.0)
        got = wake.take_changed()
        again = wake.take_changed()
        wake.stop()
        return first, got, again
    first, got, again = asyncio.run(run())
    assert first is None
    assert got == {a} and b not in got
    assert again == set()


def test_take_changed_is_none_without_inotify(mx, monkeypatch):
    monkeypatch.setattr(wake, "ENABLED", False)

    async def run():
        assert not wake.start()
        return wake.take_changed()
    assert asyncio.run(run()) is None


def test_a_turn_end_written_during_the_read_is_not_missed(mx, monkeypatch):
    """The turn end is written right after the pass read the meta (still running): the identity kept is the one seen
    before the read, so the next pass reads the file again and reports the end."""
    service._known.clear()
    monkeypatch.setattr(store, "runner_alive", lambda *a, **k: True)
    monkeypatch.setattr(service, "RUNNING_RECHECK_S", 3600.0)
    sid = _session("running")
    service._scan(False)                                              # baseline (running)
    store.update(sid, title="x")                                      # a change seen by the next pass
    real, done = store.read, []

    def racing(s, *a, **k):
        m = real(s, *a, **k)
        if s == sid and not done:
            done.append(1)
            store.update(sid, state="idle", turns=1, finished_at=time.time())
        return m
    monkeypatch.setattr(store, "read", racing)
    service._scan(True, {sid})
    ends, _, _ = service._scan(True, {sid})
    assert [s["id"] for s, _ in ends] == [sid]
    service._known.clear()


def test_a_failed_turn_ends_once(mx, monkeypatch):
    """A failed turn is recorded (turns + 1, still running), then the runner sets the error: one turn end only."""
    service._known.clear()
    monkeypatch.setattr(store, "runner_alive", lambda *a, **k: True)
    sid = _session("running")
    service._scan(False)
    store.update(sid, turns=1, error="boom", finished_at=time.time())    # _record: still running
    ends, _, _ = service._scan(True, {sid})
    assert [s["id"] for s, _ in ends] == [sid]
    store.update(sid, state="error")                                     # _pop(failed)
    ends, _, _ = service._scan(True, {sid})
    assert ends == []
    store.update(sid, state="running")                                   # the next turn fails to start
    service._scan(True, {sid})
    store.update(sid, state="error")
    ends, _, _ = service._scan(True, {sid})
    assert [s["turn_died"] for s, _ in ends] == [True]
    service._known.clear()
