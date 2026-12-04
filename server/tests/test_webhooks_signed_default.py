"""A new generic webhook is signed by default: a secret is made (given back once) unless the caller says it
cannot sign; a generic hook without a secret is listed as `open`."""
import hashlib
import hmac
import json

from maxxing import feedhooks, webhooks


def _tok(url: str) -> str:
    return url.rsplit("/", 1)[1]


def _sig(secret: str, body: bytes) -> dict:
    return {"X-Signature": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}


def test_a_new_generic_webhook_gets_a_secret_and_refuses_unsigned_calls(mx):
    h = webhooks.create({"name": "form", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    sec = h["new_secret"]
    assert len(sec) >= 30 and h["has_secret"] and not h["open"]
    assert "new_secret" not in webhooks.public(webhooks.get(h["id"]))          # shown once, never again
    body = json.dumps({"a": 1}).encode()
    assert webhooks.receive(_tok(h["url"]), "POST", {}, {}, body)["status"] == 401
    ok = webhooks.receive(_tok(h["url"]), "POST", {"Content-Type": "application/json", **_sig(sec, body)}, {}, body)
    assert ok["status"] in (200, 202)


def test_a_given_secret_is_kept_and_not_given_back(mx):
    h = webhooks.create({"name": "mine", "trigger": {"kind": "in"}, "action": {"kind": "store"}}, secret="s3cr3t")
    assert h["has_secret"] and "new_secret" not in h


def test_unsigned_is_a_choice_and_is_not_warned_about(mx):
    h = webhooks.create({"name": "ifttt", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    assert "new_secret" not in h and h["open"] and h["trigger"]["unsigned"] is True
    assert webhooks.receive(_tok(h["url"]), "POST", {}, {}, b"{}")["status"] in (200, 202)


def test_an_older_generic_hook_without_secret_still_works_and_is_open(mx):
    h = webhooks.create({"name": "old", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    hooks = webhooks._load()
    hooks[0]["trigger"].pop("unsigned")                     # as written before this version
    webhooks._save(hooks)
    p = webhooks.public(webhooks.get(h["id"]))
    assert p["open"] and not p["trigger"].get("unsigned")
    assert webhooks.receive(_tok(h["url"]), "POST", {}, {}, b"{}")["status"] in (200, 202)


def test_unsigned_only_applies_to_generic_hooks(mx):
    h = webhooks.create({"name": "st", "trigger": {"kind": "in", "source": "stripe", "unsigned": True},
                         "action": {"kind": "store"}})
    assert "unsigned" not in h["trigger"] and h["needs_secret"] and "new_secret" not in h


def test_a_feed_generic_hook_is_signed_by_default(mx):
    h = feedhooks.create("forms", "generic")
    assert h["new_secret"] and h["has_secret"] and not h["open"]
    status, _ = feedhooks.deliver(_tok(h["url"]), {}, b'{"title": "x"}')
    assert status == 401
    u = feedhooks.create("uptime", "generic", unsigned=True)
    assert "new_secret" not in u and u["open"] and u["unsigned"]
    assert feedhooks.create("st", "stripe").get("new_secret") is None




def test_a_hook_that_becomes_generic_gets_a_secret_as_a_new_one(mx):
    phone = webhooks.create({"name": "ph", "trigger": {"kind": "in", "source": "phone"}, "action": {"kind": "store"}},
                            secret="k" * 30)
    u = webhooks.update(phone["id"], {"name": "ph", "trigger": {"kind": "in", "source": "generic"},
                                      "action": {"kind": "store"}})
    sec = u["new_secret"]
    assert u["has_secret"] and not u["open"]
    body = json.dumps({"x": 1}).encode()
    assert webhooks.receive(_tok(u["url"]), "POST", {"Content-Type": "application/json"}, {}, body)["status"] == 401
    ok = webhooks.receive(_tok(u["url"]), "POST", {"Content-Type": "application/json", **_sig(sec, body)}, {}, body)
    assert ok["status"] in (200, 202)
    ev = webhooks.create({"name": "ev", "trigger": {"kind": "event", "on": "feed"}, "action": {"kind": "store"}})
    u = webhooks.update(ev["id"], {"name": "ev", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    assert u["new_secret"] and not u["open"]
    # the caller says it cannot sign: left open on purpose, no secret made
    ev2 = webhooks.create({"name": "ev2", "trigger": {"kind": "event", "on": "feed"}, "action": {"kind": "store"}})
    u = webhooks.update(ev2["id"], {"name": "ev2", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    assert "new_secret" not in u and u["open"]


def test_editing_a_generic_hook_keeps_its_secret_state(mx):
    h = webhooks.create({"name": "g", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    u = webhooks.update(h["id"], {"name": "g2", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    assert "new_secret" not in u and u["open"]
    h = webhooks.create({"name": "s", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    u = webhooks.update(h["id"], {"name": "s", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    assert "new_secret" not in u and u["has_secret"]


def test_cli_edit_to_generic_prints_the_secret(mx, capsys):
    from maxxing import cli
    h = webhooks.create({"name": "e2", "trigger": {"kind": "event", "on": "feed"}, "action": {"kind": "store"}})
    capsys.readouterr()
    assert cli.main(["webhooks", "edit", h["id"], "--spec", json.dumps({"trigger": {"kind": "in"}})]) == 0
    out = capsys.readouterr().out
    assert webhooks.public(webhooks.get(h["id"]))["has_secret"]
    sec = webhooks._store()[h["id"]]["secret"]
    assert f"Signing secret (shown once): {sec}" in out
    # an edit that makes no secret prints none
    assert cli.main(["webhooks", "edit", h["id"], "--spec", json.dumps({"name": "e3"})]) == 0
    assert "secret" not in capsys.readouterr().out.lower()


def test_generic_unsigned_to_signed_gets_a_secret(mx):
    h = webhooks.create({"name": "u", "trigger": {"kind": "in", "unsigned": True}, "action": {"kind": "store"}})
    assert h["open"] and "new_secret" not in h
    u = webhooks.update(h["id"], {"trigger": {"kind": "in"}})
    assert "unsigned" not in u["trigger"]
    assert u["new_secret"] and u["has_secret"] and not u["open"]
    assert webhooks.receive(_tok(u["url"]), "POST", {}, {}, b"{}")["status"] == 401
    # editing it again keeps that secret, no new one
    again = webhooks.update(h["id"], {"name": "u2"})
    assert "new_secret" not in again and not again["open"]


def test_a_generic_hook_moved_to_another_source_drops_its_secret(mx):
    h = webhooks.create({"name": "g", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    assert h["new_secret"]
    u = webhooks.update(h["id"], {"trigger": {"kind": "in", "source": "stripe"}})
    assert u["needs_secret"] and not u["has_secret"]          # Stripe signs with its own secret, asked for
    assert not webhooks._store()[h["id"]].get("secret")
    u = webhooks.update(h["id"], {"trigger": {"kind": "in", "source": "generic"}})
    assert u["new_secret"] and u["new_secret"] != h["new_secret"] and u["has_secret"]


def test_ticking_unsigned_on_a_signed_generic_hook_drops_its_secret(mx):
    h = webhooks.create({"name": "s", "trigger": {"kind": "in"}, "action": {"kind": "store"}})
    assert webhooks.receive(_tok(h["url"]), "POST", {}, {}, b"{}")["status"] == 401
    u = webhooks.update(h["id"], {"trigger": {"kind": "in", "unsigned": True}})
    assert u["trigger"]["unsigned"] and not u["has_secret"] and "new_secret" not in u
    assert webhooks.receive(_tok(u["url"]), "POST", {}, {}, b"{}")["status"] in (200, 202)
    # a secret set later on that unsigned hook is kept by the next edits
    webhooks.set_secret(h["id"], "later-secret-0123456789")
    assert webhooks.update(h["id"], {"name": "s2"})["has_secret"]
