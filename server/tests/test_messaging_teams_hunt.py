"""Teams adapter, bug hunt: serviceUrl trust (the bot token must never go to an address the token does not vouch for),
non-Teams channels of the same Azure Bot, redelivered activities, the command menu, token hosts, key refetch."""
from __future__ import annotations

import asyncio
import json
import time

import httpx

from maxxing.messaging import store
from maxxing.messaging.base import FileIn
from maxxing.messaging.channels import teams
from tests.test_messaging_teams import APP, E, N, _uint, activity, claims, hook, sign, tm  # noqa: F401 (fixture)

EVIL = "https://evil.example/"


def test_token_without_service_url_claim_cannot_bring_its_own_service_url(tm):
    """A token without the serviceUrl claim used to accept any serviceUrl of the body: it was stored for the chat and
    the next answer POSTed the bot's access token to the attacker's host."""
    ch, core, net = tm
    status, _ = asyncio.run(hook(ch, core, activity(serviceUrl=EVIL), token=sign(claims(serviceUrl=None))))
    assert status == 401 and not core.received
    assert "a:personal1" not in (store.load("teams").get("conv") or {})
    assert not any(r.url.host == "evil.example" for r in net.calls)


def test_lowercase_service_url_claim_still_matches(tm):
    ch, core, _ = tm
    tok = sign(claims(serviceUrl=None, serviceurl="https://smba.trafficmanager.net/emea/t1"))
    assert asyncio.run(hook(ch, core, activity(), token=tok))[0] == 200 and core.received


def test_web_chat_and_direct_line_activities_are_refused(tm):
    """The keys are endorsed for many channels; Direct Line clients pick their own `from` (the owner's aadObjectId)."""
    ch, core, net = tm
    teams._keys.update(at=time.time(), tried=time.time(), keys={"k1": {
        "kty": "RSA", "kid": "k1", "n": _uint(N), "e": _uint(E), "endorsements": ["msteams", "webchat", "directline"]}})
    for cid in ("webchat", "directline", "emulator", ""):
        act = activity(channelId=cid, **{"from": {"id": "dl_x", "aadObjectId": "aad-user", "name": "Ada"}})
        assert asyncio.run(hook(ch, core, act))[0] == 401
    assert not core.received
    assert asyncio.run(hook(ch, core, activity()))[0] == 200 and len(core.received) == 1


def test_redelivered_activity_is_handled_once(tm):
    ch, core, _ = tm
    asyncio.run(hook(ch, core, activity(id="777")))
    asyncio.run(hook(ch, core, activity(id="777")))
    asyncio.run(hook(ch, core, activity(id="778")))
    assert [i.msg_id for i in core.received] == ["777", "778"]


def test_command_menu_titles_are_commands(tm):
    """manifest commandLists: tapping "sessions" sends the bare word, which the core only knows as /sessions."""
    ch, core, _ = tm
    for k, text in enumerate(["sessions", "Help", "open 2", "new fix the build", "stop", "open the door",
                              "status of the build?", "New ideas please"]):
        asyncio.run(hook(ch, core, activity(id=f"c{k}", text=text)))
    assert [i.text for i in core.received] == ["/sessions", "/help", "/open 2", "/new fix the build", "/stop",
                                               "open the door", "status of the build?", "New ideas please"]


def test_command_after_channel_mention(tm):
    ch, core, _ = tm
    act = activity(text="<at>Harness</at> sessions",
                   conversation={"id": "19:abc@thread.tacv2;messageid=5", "conversationType": "channel"},
                   entities=[{"type": "mention", "text": "<at>Harness</at>", "mentioned": {"id": f"28:{APP}"}}])
    asyncio.run(hook(ch, core, act))
    assert core.received[0].text == "/sessions"


def test_bot_token_never_goes_to_any_trafficmanager_host(tm, tmp_path):
    """<anything>.trafficmanager.net is a name any Azure customer can create: only smba.trafficmanager.net is Teams."""
    ch, core, net = tm
    seen: list[httpx.Request] = []

    def files(req):
        seen.append(req)
        return httpx.Response(200, content=b"IMG")
    ch.transport = httpx.MockTransport(lambda r: files(r) if r.url.host.endswith("trafficmanager.net")
                                       and r.url.host != "smba.trafficmanager.net" else net(r))
    asyncio.run(ch.download(FileIn(ref="https://evil.trafficmanager.net/x.png"), tmp_path / "a.png"))
    assert seen and "authorization" not in seen[0].headers
    ch2 = teams.TeamsChannel(core)
    asyncio.run(ch2.download(FileIn(ref="https://smba.trafficmanager.net/emea/v3/attachments/1/views/original"),
                             tmp_path / "b.png"))
    sent = [r for r in net.calls if r.url.host == "smba.trafficmanager.net"][-1]
    assert sent.headers["authorization"].startswith("Bearer tok")


def test_stale_keys_are_not_refetched_on_every_request(tm):
    """Keys older than a day and Microsoft down: one try per KEYS_RETRY, not two outgoing requests per webhook call."""
    ch, core, net = tm
    old = time.time() - teams.KEYS_TTL - 10
    teams._keys.update(at=old, tried=old, keys={"k1": {"kty": "RSA", "kid": "k1", "n": _uint(N), "e": _uint(E),
                                                       "endorsements": ["msteams"]}})
    tries: list[str] = []

    def down(r):
        if r.url.host == "openid.test":
            tries.append(str(r.url))
            return httpx.Response(503)
        return net(r)
    ch.transport = httpx.MockTransport(down)
    for k in range(5):
        assert asyncio.run(hook(ch, core, activity(id=f"s{k}")))[0] == 200     # the old keys still verify
    assert len(tries) == 1


def test_home_service_url_is_never_evicted(tm, monkeypatch):
    ch, core, _ = tm
    monkeypatch.setattr(teams, "SERVICE_KEEP", 3)
    store.update("teams", home="a:home")
    asyncio.run(hook(ch, core, activity(id="h", conversation={"id": "a:home", "conversationType": "personal"})))
    for k in range(6):
        asyncio.run(hook(ch, core, activity(id=f"o{k}", conversation={"id": f"a:other{k}",
                                                                       "conversationType": "personal"})))
    conv = store.load("teams")["conv"]
    assert "a:home" in conv and len(conv) <= 4


def test_uppercase_app_id_still_matches_the_token(tm):
    ch, core, _ = tm
    store.update("teams", options={"app_id": APP.upper(), "tenant_id": "t1"})
    assert asyncio.run(hook(ch, core, activity()))[0] == 200 and core.received


def test_manifest_zip_is_valid_for_teams(tm):
    import io
    import zipfile
    z = zipfile.ZipFile(io.BytesIO(teams.manifest_zip(APP, "https://hm.example.com")))
    assert sorted(z.namelist()) == ["color.png", "manifest.json", "outline.png"]
    m = json.loads(z.read("manifest.json"))
    assert len(m["name"]["short"]) <= 30 and len(m["description"]["short"]) <= 80
    assert all(len(c["title"]) <= 32 for c in m["bots"][0]["commandLists"][0]["commands"])
    assert m["validDomains"] == ["hm.example.com"] and m["id"] == m["bots"][0]["botId"] == APP
