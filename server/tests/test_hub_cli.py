"""`maxxing hub` CLI (cmd_hub.py) with a stand-in hub module: no Incus, no account."""
from __future__ import annotations

import argparse
import types

from maxxing import cmd_hub


def test_keys_and_claude_say_when_an_account_did_not_get_them(mx, capsys):
    hub = types.SimpleNamespace(enabled=lambda: True, set_org=lambda ch: None, set_org_claude=lambda *a: None,
                                sync_all=lambda: {"acc1": "boom", "acc2": ""})
    assert cmd_hub._run(argparse.Namespace(names=["ACME_KEY"]), "keys", None, hub) == 1
    assert cmd_hub._run(argparse.Namespace(kind="none"), "claude", None, hub) == 1
    assert capsys.readouterr().err.count("acc1: boom") == 2


def test_hub_alone_shows_the_status(mx, capsys):
    st = {"host": {"cpus": 4, "memory": 8 << 30, "disk_free": 50 << 30}, "accounts": [],
          "org": {"features": {}}}
    hub = types.SimpleNamespace(enabled=lambda: True, status=lambda: st)
    p = argparse.ArgumentParser()
    cmd_hub._configure(p)
    a = p.parse_args([])
    assert cmd_hub._run(a, a.cmd or "status", None, hub) == 0
    assert "This server: 4 CPU" in capsys.readouterr().out


def test_an_incus_that_does_not_answer_is_not_a_missing_device(monkeypatch):
    import pytest
    from maxxing.hub import incus
    monkeypatch.setattr(incus, "run", lambda args, **kw: (124, "", "incus config: no answer after 30 s"))
    with pytest.raises(incus.IncusError):
        incus.remove_device("hm-alice", "share")
    monkeypatch.setattr(incus, "run", lambda args, **kw: (1, "", "Error: Device doesn't exist"))
    assert incus.remove_device("hm-alice", "share") is False


def test_a_disk_limit_incus_did_not_set_is_an_error(monkeypatch):
    import pytest
    from maxxing.hub import incus

    def run(args, **kw):
        if args[:2] == ["storage", "list"]:
            return 0, '[{"name": "default", "driver": "btrfs"}]', ""
        return (124, "", "no answer") if "size=50GiB" in args else (0, "", "")
    monkeypatch.setattr(incus, "run", run)
    with pytest.raises(incus.IncusError):
        incus.set_root_size("hm-alice", "50GiB")
    monkeypatch.setattr(incus, "run", lambda args, **kw: (0, '[{"name": "default", "driver": "dir"}]', "")
                        if args[:2] == ["storage", "list"] else (1, "", "Error: not supported"))
    assert incus.set_root_size("hm-alice", "50GiB") is False
