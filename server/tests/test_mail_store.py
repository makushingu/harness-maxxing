"""The mail cache (mail.db) recovers from a file damaged or deleted while the server runs."""
from __future__ import annotations

from pathlib import Path

from maxxing.mail import store


def test_a_mail_db_damaged_after_the_first_open_is_set_aside_and_started_again(mx):
    store.set_position("a", "INBOX", last_uid=5, ok=True)
    p = store.path()
    for suffix in ("-wal", "-shm"):
        Path(f"{p}{suffix}").unlink(missing_ok=True)
    p.write_bytes(b"garbage" * 1000)
    assert store.position("a", "INBOX") is None
    assert Path(f"{p}.damaged").exists()
    store.set_position("a", "INBOX", last_uid=6, ok=True)
    assert store.position("a", "INBOX")["last_uid"] == 6


def test_a_mail_db_deleted_while_running_is_created_again_with_its_tables(mx):
    store.set_position("a", "INBOX", last_uid=5, ok=True)
    p = store.path()
    for suffix in ("", "-wal", "-shm"):
        Path(f"{p}{suffix}").unlink(missing_ok=True)
    assert store.position("a", "INBOX") is None
    store.set_position("a", "INBOX", last_uid=7, ok=True)
    assert store.position("a", "INBOX")["last_uid"] == 7
