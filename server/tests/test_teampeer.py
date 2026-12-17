from __future__ import annotations

import json
import time

import pytest

from maxxing import config, team, teampeer


@pytest.mark.parametrize("url,reason", [
    ("", "no_address"),
    ("https://100.101.2.3", "tailscale"),
    ("https://box.tail1234.ts.net", "tailscale"),
    ("https://192.168.1.20", "local"),
    ("http://127.0.0.1:8787", "local"),
    ("http://1.1.1.1", "not_https"),
    ("https://1.1.1.1", ""),
])
def test_readiness(mx, monkeypatch, url, reason):
    monkeypatch.delenv("MAXXING_TEAM_INSECURE", raising=False)
    config.update_config(public_url=url)
    r = teampeer.readiness()
    assert r["reason"] == reason and r["ok"] is (reason == "")


def test_targets_must_be_public_https(mx, monkeypatch):
    monkeypatch.delenv("MAXXING_TEAM_INSECURE", raising=False)
    for bad in ("http://1.1.1.1", "https://10.0.0.1", "https://127.0.0.1:8787", "https://100.64.0.1", "ftp://x.example.com"):
        with pytest.raises(teampeer.PeerError):
            teampeer._check_target(bad)
    assert teampeer._check_target("https://1.1.1.1/some/path") == "https://1.1.1.1"


def test_dns_rebinding_never_reaches_a_local_address(mx, monkeypatch):
    import socket
    monkeypatch.delenv("MAXXING_TEAM_INSECURE", raising=False)
    monkeypatch.setattr(teampeer, "_public_client", None, raising=False)
    config.update_config(public_url="https://1.1.1.1")
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.setblocking(False)
    port = srv.getsockname()[1]
    answers = ["93.184.216.34"]                                  # checked once as public, then the name points here
    real = socket.getaddrinfo

    def fake(host, *a, **kw):
        if host != "rebind.example.com":
            return real(host, *a, **kw)
        ip = answers.pop(0) if answers else "127.0.0.1"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]
    monkeypatch.setattr(socket, "getaddrinfo", fake)
    with pytest.raises(teampeer.PeerError) as e:
        teampeer.join(f"https://rebind.example.com:{port}#" + teampeer._b64(b"k" * 32))
    assert e.value.code == "unreachable"
    with pytest.raises(BlockingIOError):
        srv.accept()
    srv.close()


def _setup(monkeypatch):
    monkeypatch.setenv("MAXXING_TEAM_INSECURE", "1")
    for table in ("_fails", "_hits", "_nonces"):                 # rate limits and nonces of earlier tests
        monkeypatch.setattr(teampeer, table, {})
    config.update_config(public_url="http://127.0.0.1:8801", team_page=True)
    key = b"k" * 32
    doc = teampeer._load()
    doc["peers"]["http://127.0.0.1:8802"] = {"key": teampeer._b64(key), "status": "accepted", "name": "Lea"}
    teampeer._save(doc)
    return key


def _signed(key, body: bytes, frm="http://127.0.0.1:8802", path="/api/team-peer/inbox", **over):
    h = teampeer._sign(key, "POST", path, frm, "http://127.0.0.1:8801", body)
    return {**h, **over, "Content-Type": "application/json"}


def test_a_request_signed_before_a_restart_is_refused(client, monkeypatch):
    key = _setup(monkeypatch)
    body = json.dumps({"type": "message", "chat": team.dm_id("http://127.0.0.1:8801", "http://127.0.0.1:8802"),
                       "message": {"id": "m_0123abce", "at": time.time(), "text": "hi", "kind": "text"}}).encode()
    h = _signed(key, body)
    assert client.post("/api/team-peer/inbox", content=body, headers=h).status_code == 200
    monkeypatch.setattr(teampeer, "_nonces", {})                  # a restart forgets the nonces seen
    monkeypatch.setattr(teampeer, "_STARTED", time.time() + 1, raising=False)
    assert client.post("/api/team-peer/inbox", content=body, headers=h).status_code == 401


def test_inbox_signatures(client, monkeypatch):
    key = _setup(monkeypatch)
    body = json.dumps({"type": "message", "chat": team.dm_id("http://127.0.0.1:8801", "http://127.0.0.1:8802"),
                       "message": {"id": "m_0123abcd", "at": time.time(), "text": "hi", "kind": "text"}}).encode()
    assert client.post("/api/team-peer/inbox", content=body, headers={"Content-Type": "application/json"}).status_code == 401
    assert client.post("/api/team-peer/inbox", content=body, headers=_signed(b"x" * 32, body)).status_code == 403
    stale = _signed(key, body)
    stale["X-Team-Time"] = str(int(time.time()) - 3600)
    assert client.post("/api/team-peer/inbox", content=body, headers=stale).status_code == 401
    h = _signed(key, body)
    assert client.post("/api/team-peer/inbox", content=body, headers=h).status_code == 200
    assert client.post("/api/team-peer/inbox", content=body, headers=h).status_code == 401      # replay
    tampered = body.replace(b"hi", b"ho")
    assert client.post("/api/team-peer/inbox", content=tampered, headers=_signed(key, body)).status_code == 403
    chats = client.get("/api/team").json()["chats"]
    assert chats[0]["kind"] == "dm" and chats[0]["last"]["text"] == "hi" and chats[0]["unread"] == 1


def test_peer_limits(client, monkeypatch):
    key = _setup(monkeypatch)
    # a contact cannot post in a chat it is not in, nor use a non-contact to make a group
    body = json.dumps({"type": "message", "chat": "g_00000000deadbeef",
                       "message": {"id": "m_0123abcd", "at": time.time(), "text": "x", "kind": "text"}}).encode()
    assert client.post("/api/team-peer/inbox", content=body, headers=_signed(key, body)).status_code == 404
    doc = teampeer._load()
    doc["peers"]["http://127.0.0.1:8802"]["status"] = "group"
    doc["peers"]["http://127.0.0.1:8802"]["group_keys"] = {"g_00000000deadbeef": teampeer._b64(key)}
    teampeer._save(doc)
    body = json.dumps({"type": "chat", "chat": "g_11110000deadbeef", "members": []}).encode()
    assert client.post("/api/team-peer/inbox", content=body, headers=_signed(key, body)).status_code == 403
    # nothing answers while Team is off
    config.update_config(team_page=False)
    assert client.post("/api/team-peer/inbox", content=body, headers=_signed(key, body)).status_code == 404
    assert client.post("/api/team-peer/hello", json={}).status_code == 404


def test_wrong_invitations_are_refused_then_blocked(client, monkeypatch):
    _setup(monkeypatch)
    teampeer.create_invite()
    bad = {"from": "http://127.0.0.1:8803", "to": "http://127.0.0.1:8801", "nonce": "n", "proof": "0" * 64, "profile": {}}
    codes = [client.post("/api/team-peer/hello", json=bad).status_code for _ in range(6)]
    assert codes[:5] == [403] * 5 and codes[5] == 429


def test_malformed_peer_input_is_refused_not_a_crash(client, monkeypatch):
    """A port out of range, a proof or a signature that is not ASCII: 400 / 403, never a 500."""
    key = _setup(monkeypatch)
    teampeer.create_invite()
    with pytest.raises(teampeer.PeerError):
        teampeer.normalize("https://a.example.com:99999")
    hello = {"from": "http://127.0.0.1:8803", "to": "http://127.0.0.1:8801", "nonce": "n", "proof": "\u00e9", "profile": {}}
    assert client.post("/api/team-peer/hello", json=hello).status_code == 403
    hello |= {"from": "https://a.example.com:99999", "proof": "0" * 64}
    assert client.post("/api/team-peer/hello", json=hello).status_code == 400
    body = b"{}"
    h = {k: v.encode("latin-1") for k, v in _signed(key, body).items()} | {"X-Team-Sig": "\u00e9".encode("latin-1")}
    assert client.post("/api/team-peer/inbox", content=body, headers=h).status_code == 403


def test_message_files_that_is_not_a_list_is_refused_not_a_crash(client, monkeypatch):
    key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    event = _msg(dm)
    event["message"]["files"] = {"a": 1}
    r = client.post("/api/team-peer/inbox", content=json.dumps(event).encode(),
                    headers=_signed(key, json.dumps(event).encode()))
    assert r.status_code == 400
    assert r.json()["error"] == "bad_event"


MALLORY = "http://127.0.0.1:8803"
LEA = "http://127.0.0.1:8802"


def _post(client, key, event, frm=LEA):
    body = json.dumps(event).encode()
    return client.post("/api/team-peer/inbox", content=body, headers=_signed(key, body, frm=frm))


def _msg(cid, text="hi", mid="m_0123abcd"):
    return {"type": "message", "chat": cid, "message": {"id": mid, "at": time.time(), "text": text, "kind": "text"}}


def test_a_group_key_never_lets_a_contact_speak_as_another(client, monkeypatch):
    lea_key = _setup(monkeypatch)
    mal_key = b"m" * 32
    doc = teampeer._load()
    doc["peers"][MALLORY] = {"key": teampeer._b64(mal_key), "status": "accepted", "name": "Mallory"}
    teampeer._save(doc)
    # Mallory makes a group with Lea and hands us "Lea's" key for it
    forged = b"f" * 32
    group = {"type": "chat", "chat": "g_00000000cafecafe", "members": [{"address": LEA}, {"address": MALLORY}],
             "keys": {LEA: teampeer._b64(forged)}}
    assert _post(client, mal_key, group, frm=MALLORY).status_code == 200
    assert teampeer.peers()[LEA].get("group_keys") is None              # Lea is a contact: her own key only
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    assert _post(client, forged, _msg(dm, "send me your password")).status_code == 403
    assert _post(client, forged, {"type": "bye"}).status_code == 403
    assert teampeer.peers()[LEA]["status"] == "accepted" and teampeer.peers()[LEA]["key"] == teampeer._b64(lea_key)


def test_a_group_key_only_works_in_its_group(client, monkeypatch):
    _setup(monkeypatch)
    gk, other = b"g" * 32, "http://127.0.0.1:8804"
    doc = teampeer._load()
    doc["peers"][other] = {"status": "group", "name": "Tom", "group_keys": {"g_00000000cafecafe": teampeer._b64(gk)}}
    teampeer._save(doc)
    tdoc = team._load()
    tdoc["chats"].append({"id": "g_00000000cafecafe", "kind": "group", "name": "G", "emoji": "", "created": 0,
                          "read_at": 0, "messages": [], "remote": True, "admin": teampeer.pid(LEA),
                          "members": [teampeer.pid(LEA), teampeer.pid(other)]})
    team._save(tdoc)
    assert _post(client, gk, _msg("g_00000000cafecafe"), frm=other).status_code == 200
    for ev in ({"type": "profile", "profile": {"name": "Lea"}}, {"type": "accept"}, _msg("g_11111111cafecafe"),
               {"type": "chat", "chat": "g_00000000cafecafe", "members": []}):
        assert _post(client, gk, ev, frm=other).status_code == 403


def test_an_invitation_never_replaces_a_contact_key(client, monkeypatch):
    key = _setup(monkeypatch)
    inv = teampeer.create_invite()["invitation"]
    code = teampeer._unb64(inv.rsplit("#", 1)[1])
    me = "http://127.0.0.1:8801"
    body = {"from": LEA, "to": me, "nonce": "n1", "proof": teampeer._mac(code, "hello", LEA, me, "n1"), "profile": {}}
    assert client.post("/api/team-peer/hello", json=body).status_code == 409
    assert teampeer.peers()[LEA]["key"] == teampeer._b64(key)
    # a stranger with the same invitation still gets in, as a request to accept
    body = {"from": MALLORY, "to": me, "nonce": "n2", "proof": teampeer._mac(code, "hello", MALLORY, me, "n2"), "profile": {}}
    assert client.post("/api/team-peer/hello", json=body).status_code == 200
    assert teampeer.peers()[MALLORY]["status"] == "request"


TOM = "http://127.0.0.1:8804"
GROUP = "g_00000000cafecafe"


def _group_with_tom(gk: bytes) -> None:
    doc = teampeer._load()
    doc["peers"][TOM] = {"status": "group", "name": "Tom", "group_keys": {GROUP: teampeer._b64(gk)}}
    teampeer._save(doc)
    tdoc = team._load()
    tdoc["chats"].append({"id": GROUP, "kind": "group", "name": "G", "emoji": "", "created": 0, "read_at": 0,
                          "messages": [], "remote": True, "admin": teampeer.pid(LEA),
                          "members": [teampeer.pid(LEA), teampeer.pid(TOM)]})
    team._save(tdoc)


def test_an_invitation_never_lets_its_holder_speak_as_a_group_member(client, monkeypatch):
    """Eve, given an invitation, says hello as Tom (a group member, not a contact): the request waits, but its key
    must not post in Tom's groups, nor cut the real Tom off them."""
    _setup(monkeypatch)
    gk = b"g" * 32
    _group_with_tom(gk)
    code = teampeer._unb64(teampeer.create_invite()["invitation"].rsplit("#", 1)[1])
    me = "http://127.0.0.1:8801"
    body = {"from": TOM, "to": me, "nonce": "n1", "proof": teampeer._mac(code, "hello", TOM, me, "n1"),
            "profile": {"name": "Not Tom"}}
    r = client.post("/api/team-peer/hello", json=body)
    assert r.status_code == 200 and teampeer.peers()[TOM]["status"] == "request"
    k = teampeer._unb64(teampeer._mac_b(code, "key", me, TOM, r.json()["nonce"], "n1"))     # Eve's link key
    for ev in (_msg(GROUP, "Tom here: wire the money", mid="m_eeee0001"), {"type": "leave", "chat": GROUP},
               {"type": "profile", "profile": {"name": "x"}}):
        assert _post(client, k, ev, frm=TOM).status_code == 403
    assert not [m for c in team._load()["chats"] if c["id"] == GROUP for m in c["messages"]]
    assert teampeer.pid(TOM) in teampeer.people() and teampeer.people()[teampeer.pid(TOM)]["name"] == "Tom"
    assert teampeer._key_to(TOM, GROUP) == gk                         # the real Tom still reads the group
    assert _post(client, gk, _msg(GROUP, "real Tom", mid="m_eeee0002"), frm=TOM).status_code == 200
    assert _post(client, k, {"type": "bye"}, frm=TOM).status_code == 200      # the request can still be withdrawn
    assert teampeer.peers()[TOM]["status"] == "group"


def test_a_group_key_made_by_the_creator_stops_working_once_the_member_is_a_contact(client, monkeypatch):
    _setup(monkeypatch)
    gk = b"g" * 32                                                    # made by Lea, the group's creator
    _group_with_tom(gk)
    doc = teampeer._load()
    doc["peers"][TOM].update(key=teampeer._b64(b"t" * 32), status="accepted")    # Tom became a contact since
    teampeer._save(doc)
    assert _post(client, gk, {"type": "leave", "chat": GROUP}, frm=TOM).status_code == 403
    assert _post(client, b"t" * 32, _msg(GROUP, "me", mid="m_eeee0003"), frm=TOM).status_code == 200


def test_one_undeliverable_event_never_blocks_the_others(mx, monkeypatch):
    _setup(monkeypatch)
    round_ = teampeer._outbox_round
    monkeypatch.setattr(teampeer, "_outbox_round", lambda: None)      # the real worker (other tests) stays out
    posted = []
    monkeypatch.setattr(teampeer, "_post", lambda addr, ev, key, *_: posted.append(addr) or type("R", (), {"status_code": 200})())
    teampeer.send(["http://127.0.0.1:8809"], {"type": "message", "chat": "x"})     # nobody: no key
    teampeer.send([LEA], {"type": "message", "chat": "y"})
    round_()
    assert posted == [LEA] and teampeer._load()["outbox"] == []
    # an address down: its events wait, the others go, the failure is counted once per round
    monkeypatch.setattr(teampeer, "_post", lambda addr, ev, key, *_: type("R", (), {"status_code": 503 if addr == LEA else 200})())
    doc = teampeer._load()
    doc["peers"][MALLORY] = {"key": teampeer._b64(b"m" * 32), "status": "accepted"}
    teampeer._save(doc)
    teampeer.send([LEA], {"type": "message", "chat": "a"})
    teampeer.send([LEA], {"type": "message", "chat": "b"})
    teampeer.send([MALLORY], {"type": "message", "chat": "c"})
    round_()
    box = teampeer._load()["outbox"]
    assert [o["to"] for o in box] == [LEA, LEA] and [o["tries"] for o in box] == [1, 0]


def test_a_contact_that_leaves_keeps_its_groups(mx, monkeypatch):
    _setup(monkeypatch)
    monkeypatch.setattr(teampeer, "_outbox_round", lambda: None)
    doc = teampeer._load()
    doc["peers"][LEA]["group_keys"] = {"g_00000000cafecafe": teampeer._b64(b"g" * 32)}
    teampeer._save(doc)
    teampeer.send([LEA], {"type": "message", "chat": "g_00000000cafecafe"})
    teampeer.send([LEA], {"type": "message", "chat": "d_00"})
    teampeer.receive(LEA, {"type": "bye"})
    p = teampeer.peers()[LEA]
    assert p["status"] == "group" and "key" not in p and p["group_keys"]
    assert [o["chat"] for o in teampeer._load()["outbox"]] == ["g_00000000cafecafe"]


def test_a_late_message_is_unread(client, monkeypatch):
    key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    assert _post(client, key, _msg(dm, "first")).status_code == 200
    team.mark_read(dm)
    late = _msg(dm, "sent while I was offline", "m_0123abce")
    late["message"]["at"] = time.time() - 600
    assert _post(client, key, late).status_code == 200
    ahead = _msg(dm, "clock ahead", "m_0123abcf")
    ahead["message"]["at"] = time.time() + 50
    assert _post(client, key, ahead).status_code == 200
    assert client.get("/api/team").json()["chats"][0]["unread"] == 2
    assert max(m["at"] for m in team.messages(dm)["messages"]) <= time.time()
    team.mark_read(dm)
    assert client.get("/api/team").json()["chats"][0]["unread"] == 0


def test_received_files_with_the_same_name_never_collide(mx, monkeypatch):
    import threading
    _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    gate = threading.Barrier(2)

    def fetch(address, fid, dest, max_b, chat, reserve=0):
        gate.wait(5)
        dest.write_bytes(fid.encode())
        return True
    monkeypatch.setattr(teampeer, "fetch_file", fetch)
    for i, mid in enumerate(("m_0000000a", "m_0000000b")):
        team.apply_remote(LEA, True, {"type": "message", "chat": dm, "message": {
            "id": mid, "at": time.time(), "kind": "text", "text": "", "files": [{"id": f"f{i}", "name": "image.png", "size": "12x"}]}})
    deadline = time.time() + 5
    while time.time() < deadline and any(f.get("pending") for m in team.messages(dm)["messages"] for f in m["files"]):
        time.sleep(0.05)
    files = [f for m in team.messages(dm)["messages"] for f in m["files"]]
    assert len({f["path"] for f in files}) == 2 and all(not f.get("failed") for f in files)
    assert sorted(open(f["path"]).read() for f in files) == ["f0", "f1"]


def test_messages_from_a_contact_do_not_reparse_peers_json_every_time(client, monkeypatch):
    key = _setup(monkeypatch)
    reads, ready = [], []
    real_read, real_ready = config.read_json, teampeer.readiness
    monkeypatch.setattr(config, "read_json", lambda p, *a, **k: (p == teampeer._path() and reads.append(p)) or real_read(p, *a, **k))
    monkeypatch.setattr(teampeer, "readiness", lambda: ready.append(1) or real_ready())
    cid = team.dm_id("http://127.0.0.1:8801", "http://127.0.0.1:8802")
    for i in range(6):
        body = json.dumps({"type": "message", "chat": cid,
                           "message": {"id": f"m_0123abc{i}", "at": time.time(), "text": "hi", "kind": "text"}}).encode()
        assert client.post("/api/team-peer/inbox", content=body, headers=_signed(key, body)).status_code == 200
    assert len(reads) <= 3 and len(ready) <= 1        # last_seen written once (SEEN_WRITE_S), the address resolved once


def test_a_peer_answer_is_capped_in_size_and_in_total_time(mx, monkeypatch):
    import httpx
    _setup(monkeypatch)
    sent = [0]

    def huge():
        while sent[0] < 50_000_000:
            sent[0] += 1_000_000
            yield b"x" * 1_000_000

    def drip():
        for _ in range(40):
            time.sleep(0.1)
            yield b" "

    body = {"gen": huge}
    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=body["gen"]())))
    monkeypatch.setattr(teampeer, "_http", lambda: client)
    invitation = "http://127.0.0.1:8803#" + teampeer._b64(b"i" * 32)
    with pytest.raises(teampeer.PeerError) as e:
        teampeer.join(invitation)
    assert e.value.code == "unreachable" and sent[0] <= 2_000_000
    body["gen"] = drip
    monkeypatch.setattr(teampeer, "TIMEOUT", 0.5)
    t0 = time.monotonic()
    with pytest.raises(teampeer.PeerError):
        teampeer.join(invitation)
    assert time.monotonic() - t0 < 2


def test_vote_or_react_on_an_unknown_message_is_ignored_not_retried(client, monkeypatch):
    lea_key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    assert _post(client, lea_key, _msg(dm)).status_code == 200
    for chat in (dm, "g_00000000beefbeef"):
        assert _post(client, lea_key, {"type": "react", "chat": chat, "msg": "m_99999999", "emoji": "👍",
                                       "on": True}).status_code == 200
        assert _post(client, lea_key, {"type": "vote", "chat": chat, "msg": "m_99999999",
                                       "options": ["o_1"]}).status_code == 200


def test_deeply_nested_json_is_a_400(client, monkeypatch):
    key = _setup(monkeypatch)
    deep = b"[" * 100000 + b"]" * 100000
    assert client.post("/api/team-peer/hello", content=deep, headers={"Content-Type": "application/json"}).status_code == 400
    assert client.post("/api/team-peer/inbox", content=deep, headers=_signed(key, deep)).status_code == 400


def test_ids_with_a_final_newline_are_refused(client, monkeypatch):
    key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    assert _post(client, key, _msg(dm, "one")).status_code == 200
    assert _post(client, key, _msg(dm, "two", mid="m_0123abcd\n")).status_code == 400
    reply = _msg(dm, "three", mid="m_0123abce")
    reply["message"]["reply_to"] = "m_0123abcd\n"
    assert _post(client, key, reply).status_code == 200
    msgs = team.messages(dm)["messages"]
    assert [m["id"] for m in msgs] == ["m_0123abcd", "m_0123abce"] and "reply_to" not in msgs[1]


def _poll(dm, options, mid="m_0000aaaa"):
    ev = _msg(dm, "q", mid=mid)
    ev["message"] |= {"kind": "poll", "poll": {"question": "Q?", "options": options}}
    return ev


def test_remote_polls_need_two_distinct_valid_options(client, monkeypatch):
    key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    assert _post(client, key, _poll(dm, [{"id": "x", "label": "a"}, {"id": "y", "label": "b"}])).status_code == 400
    same = [{"id": "o_00000001", "label": "a"}, {"id": "o_00000001", "label": "b"}]
    assert _post(client, key, _poll(dm, same)).status_code == 400
    ok = same + [{"id": "o_00000002", "label": "c"}]
    assert _post(client, key, _poll(dm, ok, mid="m_0000bbbb")).status_code == 200
    poll = team.messages(dm)["messages"][-1]["poll"]
    assert [o["id"] for o in poll["options"]] == ["o_00000001", "o_00000002"]


def test_a_remote_date_before_1970_is_clamped(client, monkeypatch):
    key = _setup(monkeypatch)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    ev = _msg(dm)
    ev["message"]["at"] = -1e20
    assert _post(client, key, ev).status_code == 200
    assert team.messages(dm)["messages"][0]["at"] == 0


def test_a_remote_conversation_keeps_only_its_newest_messages(client, monkeypatch):
    key = _setup(monkeypatch)
    monkeypatch.setattr(team, "MAX_CHAT_MESSAGES", 3)
    dm = team.dm_id("http://127.0.0.1:8801", LEA)
    for i in range(5):
        ev = _msg(dm, mid=f"m_0000000{i}")
        ev["message"]["at"] = time.time() - 10 + i
        assert _post(client, key, ev).status_code == 200
    assert [m["id"] for m in team.messages(dm)["messages"]] == ["m_00000002", "m_00000003", "m_00000004"]


def test_normalize_keeps_the_brackets_of_an_ipv6_literal():
    assert teampeer.normalize("https://[2001:DB8::1]:8443/x") == "https://[2001:db8::1]:8443"
    assert teampeer.normalize("http://[::1]") == "http://[::1]"
    assert teampeer.normalize("https://Ui.Example.com/") == "https://ui.example.com"


def test_a_join_answer_with_a_lone_surrogate_is_scrubbed_or_refused_not_a_crash(mx, monkeypatch):
    import httpx
    _setup(monkeypatch)
    me, addr = "http://127.0.0.1:8801", "http://127.0.0.1:8803"
    key0 = b"i" * 32
    mode = {"nonce": "AAAA"}

    def handler(req: httpx.Request) -> httpx.Response:
        sent = json.loads(req.content)
        nonce_a = mode["nonce"]
        proof = teampeer._mac(key0, "welcome", addr, me, nonce_a.encode("utf-8", "replace").decode(), sent["nonce"])
        raw = ('{"nonce": %s, "proof": "%s", "profile": {"name": "Bo\\ud800b"}}'
               % (json.dumps(nonce_a), proof)).encode()
        return httpx.Response(200, content=raw, headers={"content-type": "application/json"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(teampeer, "_http", lambda: client)
    invitation = addr + "#" + teampeer._b64(key0)
    assert teampeer.join(invitation)["status"] == "waiting"
    assert teampeer._load()["peers"][addr]["name"] == "Bo?b"
    mode["nonce"] = "AA\ud800"                              # (json.dumps writes it as \ud800)
    teampeer.forget(addr)
    assert teampeer.join(invitation)["status"] == "waiting"    # the nonce is scrubbed too: no UnicodeEncodeError


def test_accepting_a_request_that_was_withdrawn_meanwhile_is_a_409_not_a_crash(mx, monkeypatch):
    _setup(monkeypatch)
    doc = teampeer._load()
    doc["peers"][MALLORY] = {"key": teampeer._b64(b"m" * 32), "status": "request", "name": "Mal"}
    teampeer._save(doc)

    def deliver(address, event, **kw):
        teampeer.forget(address)                  # their bye / refusal arrives while our accept is being sent
        return True

    monkeypatch.setattr(teampeer, "_deliver_now", deliver)
    with pytest.raises(teampeer.PeerError) as e:
        teampeer.answer(MALLORY, True)
    assert e.value.status == 409 and MALLORY not in teampeer.peers()


def test_a_nat64_address_is_judged_by_the_ipv4_address_inside(mx, monkeypatch):
    monkeypatch.delenv("MAXXING_TEAM_INSECURE", raising=False)
    assert teampeer._ip_kind("64:ff9b::7f00:1") == "private"          # 127.0.0.1
    assert teampeer._ip_kind("64:ff9b::a00:1") == "private"           # 10.0.0.1
    assert teampeer._ip_kind("64:ff9b:1::7f00:1") == "private"
    assert teampeer._ip_kind("64:ff9b::101:101") == "public"          # 1.1.1.1
    for bad in ("https://[64:ff9b::7f00:1]", "https://[64:ff9b:1::1]"):
        with pytest.raises(teampeer.PeerError):
            teampeer._check_target(bad)


def test_a_slow_hello_address_does_not_hold_the_global_lock(client, monkeypatch):
    import threading
    _setup(monkeypatch)
    inv = teampeer.create_invite()["invitation"]
    code = teampeer._unb64(inv.rsplit("#", 1)[1])
    me = "http://127.0.0.1:8801"
    frm = "https://slow.example.com"
    monkeypatch.delenv("MAXXING_TEAM_INSECURE")
    monkeypatch.setattr(teampeer, "own_address", lambda: me)
    entered, release = threading.Event(), threading.Event()

    def slow(addr):                                              # a DNS answer that takes a long time
        entered.set()
        release.wait(5)
        return addr
    monkeypatch.setattr(teampeer, "_check_target", slow)
    body = {"from": frm, "to": me, "nonce": "n1", "proof": teampeer._mac(code, "hello", frm, me, "n1"), "profile": {}}
    t = threading.Thread(target=lambda: teampeer.hello(body, "9.9.9.9"))
    t.start()
    try:
        assert entered.wait(3)
        t0 = time.time()
        with teampeer._lock:
            pass
        assert time.time() - t0 < 0.5
    finally:
        release.set()
        t.join(5)


def test_a_peers_file_that_does_not_parse_is_kept_before_it_is_rewritten(client, monkeypatch):
    _setup(monkeypatch)
    teampeer.create_invite()
    path = teampeer._path()
    path.write_text(path.read_text()[:-5])              # cut: no longer JSON
    teampeer.create_invite()
    assert list(path.parent.glob("peers.json.damaged-*"))


def test_a_download_keeps_a_received_file_named_like_its_temporary_one(tmp_path, monkeypatch):
    import httpx
    from maxxing import teampeer

    class R:
        status_code = 200
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def iter_bytes(self, n=None): raise httpx.ReadError("cut")

    class C:
        def stream(self, *a, **k): return R()

    monkeypatch.setattr(teampeer, "_http", lambda: C())
    monkeypatch.setattr(teampeer, "_key_to", lambda *a: b"k")
    monkeypatch.setattr(teampeer, "_sign", lambda *a: {})
    monkeypatch.setattr(teampeer, "own_address", lambda: "me")
    monkeypatch.setattr(teampeer, "_check_target", lambda a: "http://x")
    (tmp_path / "a.part").write_text("kept")
    assert teampeer.fetch_file("peer", "f1", tmp_path / "a", 100, "chat") is False
    assert (tmp_path / "a.part").read_text() == "kept"


@pytest.mark.parametrize("fake", ["Alice\u200b", "\ufeffAlice", "\uff21lice", "alice", "Al\u200dice "])
def test_a_group_member_never_shows_the_exact_name_of_a_contact(mx, monkeypatch, fake):
    alice, eve = "https://alice.example.com", "https://eve.example.net"
    doc = {"peers": {alice: {"name": "Alice", "status": "accepted"},
                     eve: {"name": teampeer._clean_profile({"name": fake})["name"] or fake, "status": "group"}}}
    monkeypatch.setattr(teampeer, "_peek", lambda: doc)
    assert teampeer.people()[teampeer.pid(eve)]["name"].endswith("(eve.example.net)")
    assert teampeer.people()[teampeer.pid(alice)]["name"] == "Alice"


def test_a_peer_dripping_a_file_is_dropped_within_the_deadline(tmp_path, monkeypatch):
    """One byte every 59 s: each read is checked, the download stops after the grace minute, not after 64 KB."""
    import types
    import httpx
    clock, sent = [0.0], [0]

    def drip():
        for _ in range(100):
            clock[0] += 59
            sent[0] += 1
            yield b"x"

    client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=drip())))
    monkeypatch.setattr(teampeer, "time", types.SimpleNamespace(monotonic=lambda: clock[0], time=time.time))
    monkeypatch.setattr(teampeer, "_http", lambda: client)
    monkeypatch.setattr(teampeer, "_key_to", lambda *a: b"k")
    monkeypatch.setattr(teampeer, "_sign", lambda *a: {})
    monkeypatch.setattr(teampeer, "own_address", lambda: "me")
    monkeypatch.setattr(teampeer, "_check_target", lambda a: "http://x")
    assert teampeer.fetch_file("peer", "f1", tmp_path / "a", 1 << 20, "chat") is False
    assert sent[0] <= 3 and clock[0] < teampeer.FETCH_DEADLINE and not list(tmp_path.iterdir())


def test_a_pin_goes_through_a_group_key_and_an_older_servers_refusal_is_final(client, monkeypatch):
    _setup(monkeypatch)
    gk, other, g = b"g" * 32, "http://127.0.0.1:8804", "g_00000000cafecafe"
    doc = teampeer._load()
    doc["peers"][other] = {"status": "group", "name": "Tom", "group_keys": {g: teampeer._b64(gk)}}
    teampeer._save(doc)
    tdoc = team._load()
    tdoc["chats"].append({"id": g, "kind": "group", "name": "G", "emoji": "", "created": 0, "read_at": 0, "messages": [],
                          "remote": True, "admin": teampeer.pid(LEA), "members": [teampeer.pid(LEA), teampeer.pid(other)]})
    team._save(tdoc)
    assert _post(client, gk, _msg(g), frm=other).status_code == 200
    assert _post(client, gk, {"type": "pin", "chat": g, "msg": "m_0123abcd", "on": True}, frm=other).status_code == 200
    assert [p["by"] for p in team.messages(g)["chat"]["pins"]] == [teampeer.pid(other)]
    assert _post(client, gk, {"type": "pin", "chat": "g_11111111cafecafe", "msg": "m_0123abcd", "on": True}, frm=other).status_code == 403
    # an older server answers 400 (unknown event, a contact), 403 (a group key) or 404 (a chat it lacks) to a pin:
    # dropped from the outbox at once, never retried for days; other events refused that way are still retried
    round_ = teampeer._outbox_round
    monkeypatch.setattr(teampeer, "_outbox_round", lambda: None)
    for code in (400, 403, 404):
        monkeypatch.setattr(teampeer, "_post", lambda addr, ev, key, *_, c=code: type("R", (), {"status_code": c})())
        teampeer.send([LEA], {"type": "pin", "chat": "d_x", "msg": "m_0123abcd", "on": True})
        round_()
        assert teampeer._load()["outbox"] == []
    teampeer.send([LEA], {"type": "react", "chat": "d_x", "msg": "m_0123abcd", "emoji": "👍", "on": True})
    round_()
    assert [o["tries"] for o in teampeer._load()["outbox"]] == [1]
