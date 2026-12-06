"""Microsoft Teams adapter (maxxing/messaging/channels/teams.py): Bot Framework JWT checks with a pure-Python RSA key,
activity mapping, card buttons, sends / edits, token cache, the app package. No real network: httpx.MockTransport."""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import random
import struct
import time
import zipfile
import zlib
from pathlib import Path

import httpx
import pytest

from maxxing.messaging import store
from maxxing.messaging.base import Button, ChannelError, FileIn, Sent
from maxxing.messaging.channels import teams

APP = "11111111-2222-3333-4444-555555555555"
SVC = "https://smba.trafficmanager.net/emea/t1/"
CHAN = "19:abc@thread.tacv2"


# ---- a small but real RSA key (deterministic, Miller-Rabin) --------------------------------------
def _probable_prime(n: int, rnd: random.Random) -> bool:
    if n < 4:
        return n in (2, 3)
    for p in (2, 3, 5, 7, 11, 13, 17, 19, 23, 29, 31, 37):
        if n % p == 0:
            return n == p
    d, r = n - 1, 0
    while d % 2 == 0:
        d, r = d // 2, r + 1
    for _ in range(24):
        x = pow(rnd.randrange(2, n - 2), d, n)
        if x in (1, n - 1):
            continue
        for _ in range(r - 1):
            x = pow(x, 2, n)
            if x == n - 1:
                break
        else:
            return False
    return True


def _prime(bits: int, rnd: random.Random) -> int:
    while True:
        c = rnd.getrandbits(bits) | (1 << (bits - 1)) | (1 << (bits - 2)) | 1
        if _probable_prime(c, rnd) and (c - 1) % 65537:
            return c


def _keypair(seed: int) -> tuple[int, int, int]:
    rnd = random.Random(seed)
    p, q = _prime(512, rnd), _prime(512, rnd)
    n, e = p * q, 65537
    return n, e, pow(e, -1, (p - 1) * (q - 1))


N, E, D = _keypair(7)
N2, E2, D2 = _keypair(11)       # another key: a forged signature


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _uint(i: int) -> str:
    return _b64(i.to_bytes((i.bit_length() + 7) // 8, "big"))


def sign(claims: dict, *, kid: str = "k1", d: int = D, n: int = N, alg: str = "RS256") -> str:
    head = _b64(json.dumps({"alg": alg, "kid": kid, "typ": "JWT"}).encode())
    body = _b64(json.dumps(claims).encode())
    k = (n.bit_length() + 7) // 8
    t = bytes.fromhex("3031300d060960864801650304020105000420") + hashlib.sha256(f"{head}.{body}".encode()).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    sig = pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")
    return f"{head}.{body}.{_b64(sig)}"


def claims(**over) -> dict:
    now = time.time()
    c = {"iss": "https://api.botframework.com", "aud": APP, "exp": now + 600, "nbf": now - 10, "serviceUrl": SVC}
    c.update(over)
    return {k: v for k, v in c.items() if v is not None}


# ---- fakes -----------------------------------------------------------------------------------------
class Net:
    """The fake Microsoft: login, OpenID keys, Bot Connector, file hosts."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.tokens = 0
        self.token_error: dict | None = None

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        url = str(req.url)
        if req.url.host == "login.test":
            if self.token_error:
                return httpx.Response(400, json=self.token_error)
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"tok{self.tokens}", "expires_in": 3599})
        if url == "https://openid.test/conf":
            return httpx.Response(200, json={"jwks_uri": "https://openid.test/keys"})
        if url == "https://openid.test/keys":
            return httpx.Response(200, json={"keys": [
                {"kty": "RSA", "kid": "k1", "n": _uint(N), "e": _uint(E), "endorsements": ["msteams"]}]})
        if req.url.host == "smba.trafficmanager.net":
            return httpx.Response(200, json={"id": f"m{len(self.calls)}"})
        if req.url.host == "files.sharepoint.test":
            return httpx.Response(200, content=b"PDFDATA")
        return httpx.Response(404)


class FakeCore:
    def __init__(self):
        self.received = []
        self.buttons = []
        self.tasks = []

    def spawn(self, coro, name="x"):
        t = asyncio.ensure_future(coro)
        self.tasks.append(t)
        return t

    async def receive(self, ch, inc):
        self.received.append(inc)

    async def button(self, ch, chat, user, data, sent=None, incoming=None):
        self.buttons.append((chat, user, data, sent))
        return "✓"


@pytest.fixture
def tm(mx, monkeypatch):
    net = Net()
    monkeypatch.setenv("MAXXING_TEAMS_LOGIN", "https://login.test")
    monkeypatch.setenv("MAXXING_TEAMS_OPENID", "https://openid.test/conf")
    monkeypatch.setattr(teams, "_tokens", {})
    monkeypatch.setattr(teams, "_keys", {"at": 0.0, "tried": 0.0, "keys": {}})
    monkeypatch.setattr(teams.TeamsChannel, "transport", httpx.MockTransport(net))
    store.update("teams", enabled=True, options={"app_id": APP, "tenant_id": "t1"})
    store.set_secret("teams", "app_password", "s3cret")
    core = FakeCore()
    return teams.TeamsChannel(core), core, net


def activity(**over) -> dict:
    a = {"type": "message", "id": "1700000000001", "channelId": "msteams", "serviceUrl": SVC, "text": "hello",
         "from": {"id": "29:user", "aadObjectId": "aad-user", "name": "Ada"},
         "recipient": {"id": f"28:{APP}", "name": "Harness"},
         "conversation": {"id": "a:personal1", "conversationType": "personal", "tenantId": "t1"}, "locale": "fr-FR"}
    a.update(over)
    return a


async def hook(ch, core, act, token=None):
    tok = token if token is not None else sign(claims())
    status, out = await ch.on_webhook("POST", {"authorization": f"Bearer {tok}"}, {}, json.dumps(act).encode())
    for t in core.tasks:
        await t
    return status, out


# ---- JWT -------------------------------------------------------------------------------------------
def test_valid_token_is_accepted(tm):
    ch, core, _ = tm
    status, _ = asyncio.run(hook(ch, core, activity()))
    assert status == 200 and len(core.received) == 1


@pytest.mark.parametrize("make", [
    lambda: sign(claims(), d=D2, n=N2),                     # signed by another key
    lambda: sign(claims(aud="99999999-0000-0000-0000-000000000000")),
    lambda: sign(claims(exp=time.time() - 400)),            # past the 5 min leeway
    lambda: sign(claims(nbf=time.time() + 400)),
    lambda: sign(claims(iss="https://sts.windows.net/x/")),
    lambda: sign(claims(serviceUrl="https://evil.example/")),
    lambda: sign(claims(), kid="unknown"),
    lambda: sign(claims(), alg="HS256"),
    lambda: "not.a.jwt",
    lambda: "",
])
def test_bad_tokens_are_refused(tm, make):
    ch, core, _ = tm
    status, _ = asyncio.run(hook(ch, core, activity(), token=make()))
    assert status == 401 and not core.received


def test_tampered_payload_is_refused(tm):
    ch, core, _ = tm
    h, _, s = sign(claims()).split(".")
    forged = f"{h}.{_b64(json.dumps(claims(aud=APP, exp=time.time() + 99999)).encode())}.{s}"
    assert asyncio.run(hook(ch, core, activity(), token=forged))[0] == 401


def test_expiry_leeway_and_endorsement(tm):
    ch, core, _ = tm
    assert asyncio.run(hook(ch, core, activity(), token=sign(claims(exp=time.time() - 100))))[0] == 200
    # the key is endorsed for msteams only
    assert asyncio.run(hook(ch, core, activity(channelId="skype")))[0] == 401


def test_keys_are_cached(tm):
    ch, core, net = tm
    asyncio.run(hook(ch, core, activity()))
    asyncio.run(hook(ch, core, activity(id="2")))
    assert sum(1 for r in net.calls if r.url.host == "openid.test") == 2      # conf + keys, once


def test_rsa_verify_rejects_wrong_length():
    msg = b"x"
    assert not teams.rsa_verify(N, E, msg, b"\x00" * 10)
    assert not teams.rsa_verify(N, E, msg, ((N + 1).to_bytes(128, "big")))


# ---- activities ------------------------------------------------------------------------------------
def test_personal_message_mapping(tm):
    ch, core, _ = tm
    asyncio.run(hook(ch, core, activity()))
    inc = core.received[0]
    assert (inc.chat, inc.user, inc.user_name, inc.text) == ("a:personal1", "aad-user", "Ada", "hello")
    assert inc.private and inc.mentioned and inc.thread is None and inc.lang == "fr"
    conv = store.load("teams")["conv"]["a:personal1"]
    assert conv["url"] == SVC and conv["type"] == "personal"


def test_channel_thread_and_mention(tm):
    ch, core, _ = tm
    act = activity(text="<at>Harness</at>&nbsp;run the tests", replyToId="1699",
                   conversation={"id": f"{CHAN};messageid=1699", "conversationType": "channel"},
                   entities=[{"type": "mention", "text": "<at>Harness</at>",
                              "mentioned": {"id": f"28:{APP}", "name": "Harness"}}])
    asyncio.run(hook(ch, core, act))
    inc = core.received[0]
    assert inc.chat == CHAN and inc.thread == "1699" and inc.reply_to == "1699"
    assert inc.text == "run the tests" and inc.mentioned and not inc.private
    assert store.load("teams")["conv"][CHAN]["type"] == "channel"


def test_group_without_mention(tm):
    ch, core, _ = tm
    act = activity(text="<at>Bob</at> lunch?", conversation={"id": "19:g@thread.v2", "conversationType": "groupChat"},
                   entities=[{"type": "mention", "text": "<at>Bob</at>", "mentioned": {"id": "29:bob"}}])
    asyncio.run(hook(ch, core, act))
    inc = core.received[0]
    assert not inc.mentioned and not inc.private and inc.text == "Bob lunch?" and inc.thread is None


def test_files_and_download(tm, tmp_path):
    ch, core, net = tm
    act = activity(text="", attachments=[
        {"contentType": teams.FILE_INFO, "name": "a.pdf",
         "content": {"downloadUrl": "https://files.sharepoint.test/dl/a.pdf", "fileType": "pdf"}},
        {"contentType": "image/png", "contentUrl": "https://smba.trafficmanager.net/emea/img/1", "name": "img.png"},
        {"contentType": "text/html", "content": "<p>x</p>"}])
    asyncio.run(hook(ch, core, act))
    files = core.received[0].files
    assert [f.name for f in files] == ["a.pdf", "img.png"]

    async def go():
        p = await ch.download(files[0], tmp_path / "a.pdf")
        await ch.download(files[1], tmp_path / "img.png")
        return p
    assert asyncio.run(go()).read_bytes() == b"PDFDATA"
    sp = [r for r in net.calls if r.url.host == "files.sharepoint.test"][0]
    img = [r for r in net.calls if "/img/" in r.url.path][0]
    assert "authorization" not in sp.headers                  # never the bot token to a file host
    assert img.headers["authorization"].startswith("Bearer tok")
    with pytest.raises(ChannelError):
        asyncio.run(ch.download(FileIn(ref="http://files.sharepoint.test/x"), tmp_path / "x"))


def test_card_submit_goes_to_core_button(tm):
    ch, core, _ = tm
    act = activity(text="", value={"hm": "al:5:allow"}, replyToId="card1")
    asyncio.run(hook(ch, core, act))
    assert core.buttons == [("a:personal1", "aad-user", "al:5:allow", Sent("card1", "a:personal1", None))]
    assert not core.received


def test_invoke_card_action(tm):
    ch, core, _ = tm
    act = activity(type="invoke", name="adaptiveCard/action", replyToId="card2",
                   value={"action": {"type": "Action.Execute", "data": {"hm": "open:s1"}}})
    status, out = asyncio.run(hook(ch, core, act))
    assert status == 200 and out["statusCode"] == 200
    assert core.buttons[0][2] == "open:s1"


# ---- sending ---------------------------------------------------------------------------------------
def _remember(ch, core, conv_id="a:personal1", kind="personal"):
    asyncio.run(hook(ch, core, activity(conversation={"id": conv_id, "conversationType": kind})))


def test_send_without_service_url_fails(tm):
    ch, _, _ = tm
    with pytest.raises(ChannelError):
        asyncio.run(ch.send("a:never", "hi"))


def test_send_reply_and_thread(tm):
    ch, core, net = tm
    _remember(ch, core)
    _remember(ch, core, f"{CHAN};messageid=root1", "channel")

    async def go():
        a = await ch.send("a:personal1", "**hi**", reply_to="m9")
        b = await ch.send(CHAN, "in thread", thread="root1")
        return a, b
    a, b = asyncio.run(go())
    posts = [r for r in net.calls if r.url.host == "smba.trafficmanager.net"]
    p1, p2 = posts
    assert p1.url.raw_path.decode().endswith("/v3/conversations/a%3Apersonal1/activities/m9")
    body = json.loads(p1.content)
    assert body["text"] == "**hi**" and body["textFormat"] == "markdown" and body["replyToId"] == "m9"
    assert p1.headers["authorization"] == "Bearer tok1"
    assert "19%3Aabc%40thread.tacv2%3Bmessageid%3Droot1/activities/root1" in p2.url.raw_path.decode()
    assert a.chat == "a:personal1" and a.msg_id and b.thread == "root1"


def test_send_buttons_as_adaptive_card(tm):
    ch, core, net = tm
    _remember(ch, core)
    asyncio.run(ch.send("a:personal1", "Allow?", buttons=[[Button("Allow", "al:1:allow", style="primary"),
                                                           Button("Deny", "al:1:deny", style="danger"),
                                                           Button("Open", url="https://x.example/s")]]))
    body = json.loads(net.calls[-1].content)
    card = body["attachments"][0]
    assert card["contentType"] == teams.CARD
    tb, actions = card["content"]["body"]
    assert tb == {"type": "TextBlock", "text": "Allow?", "wrap": True}
    acts = actions["actions"]
    assert acts[0] == {"type": "Action.Submit", "title": "Allow", "data": {"hm": "al:1:allow"}, "style": "positive"}
    assert acts[1]["style"] == "destructive" and acts[2]["type"] == "Action.OpenUrl"


def test_edit_removes_buttons_and_typing(tm):
    ch, core, net = tm
    _remember(ch, core)
    assert asyncio.run(ch.edit(Sent("m5", "a:personal1"), "done"))
    req = net.calls[-1]
    body = json.loads(req.content)
    assert req.method == "PUT" and req.url.path.endswith("/activities/m5")
    assert body["text"] == "done" and body["attachments"] == [] and body["id"] == "m5"
    asyncio.run(ch.typing("a:personal1"))
    assert json.loads(net.calls[-1].content) == {"type": "typing"}


def test_new_thread_only_in_channels(tm):
    ch, core, _ = tm
    _remember(ch, core)
    _remember(ch, core, f"{CHAN};messageid=r", "channel")
    assert asyncio.run(ch.new_thread(CHAN, "t", Sent("post1", CHAN))) == "post1"
    assert asyncio.run(ch.new_thread("a:personal1", "t", Sent("x", "a:personal1"))) is None
    assert asyncio.run(ch.send_file("a:personal1", Path("/nope"))) is None


# ---- tokens / setup --------------------------------------------------------------------------------
def test_token_is_cached(tm):
    ch, core, net = tm
    _remember(ch, core)

    async def go():
        for _ in range(3):
            await ch.send("a:personal1", "x")
    asyncio.run(go())
    assert net.tokens == 1
    req = [r for r in net.calls if r.url.host == "login.test"][0]
    assert req.url.path == "/t1/oauth2/v2.0/token"
    form = dict(x.split("=", 1) for x in req.content.decode().split("&"))
    assert form["grant_type"] == "client_credentials" and form["client_id"] == APP
    assert "api.botframework.com" in form["scope"].replace("%3A", ":").replace("%2F", "/")
    # near expiry: renewed
    key = next(iter(teams._tokens))
    teams._tokens[key] = ("old", time.time() + 60)
    asyncio.run(ch.send("a:personal1", "y"))
    assert net.tokens == 2


@pytest.mark.parametrize("err,code", [
    ({"error": "invalid_client", "error_description": "AADSTS7000215: Invalid client secret provided."}, "bad_secret"),
    ({"error": "invalid_request", "error_description": "AADSTS90002: Tenant 'x' not found."}, "bad_tenant"),
    ({"error": "unauthorized_client", "error_description": "AADSTS700016: Application not found"}, "bad_app"),
])
def test_check_explains_errors(tm, err, code):
    ch, _, net = tm
    net.token_error = err
    with pytest.raises(ChannelError) as e:
        asyncio.run(ch.check({"app_id": APP, "app_password": "bad", "tenant_id": "t1"}))
    assert e.value.code == code and "AADSTS" not in str(e.value)


def test_check_ok_and_setup_info(tm):
    ch, _, _ = tm
    out = asyncio.run(ch.check({"app_id": APP, "app_password": "s3cret", "tenant_id": "t1"}))
    assert out["app_id"] == APP and "warning" in out              # no public URL in tests
    info = ch.setup_info()
    assert info["webhook_url"] == "" and info["webhook_error"] and json.loads(info["manifest"])["bots"][0]["botId"] == APP
    with pytest.raises(ChannelError):
        asyncio.run(ch.check({"app_id": "nope", "app_password": "x", "tenant_id": "t1"}))


def _png_ok(data: bytes, size: int) -> None:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    w, h = struct.unpack(">II", data[16:24])
    assert (w, h) == (size, size)
    pos, idat = 8, b""
    while pos < len(data):
        ln, = struct.unpack(">I", data[pos:pos + 4])
        kind, body = data[pos + 4:pos + 8], data[pos + 8:pos + 8 + ln]
        assert struct.unpack(">I", data[pos + 8 + ln:pos + 12 + ln])[0] == zlib.crc32(kind + body) & 0xFFFFFFFF
        if kind == b"IDAT":
            idat += body
        pos += 12 + ln
    assert len(zlib.decompress(idat)) == size * (1 + 4 * size)


def test_manifest_zip(tm):
    ch, _, _ = tm
    z = zipfile.ZipFile(io.BytesIO(ch.manifest_zip()))
    assert sorted(z.namelist()) == ["color.png", "manifest.json", "outline.png"]
    m = json.loads(z.read("manifest.json"))
    bot = m["bots"][0]
    assert m["manifestVersion"] == "1.17" and m["id"] == APP and bot["botId"] == APP
    assert bot["scopes"] == ["personal", "team", "groupChat"] and bot["supportsFiles"] is True
    assert [c["title"] for c in bot["commandLists"][0]["commands"]] == ["new", "sessions", "open", "stop", "status", "help"]
    _png_ok(z.read("color.png"), 192)
    _png_ok(z.read("outline.png"), 32)


def test_get_is_refused_and_secret_never_logged(tm, caplog):
    ch, core, net = tm
    assert asyncio.run(ch.on_webhook("GET", {}, {}, b""))[0] == 405
    net.token_error = {"error": "invalid_client", "error_description": "AADSTS7000215: bad"}
    caplog.set_level("DEBUG", logger="maxxing.messaging")
    _remember(ch, core)
    with pytest.raises(ChannelError):
        asyncio.run(ch.send("a:personal1", "x"))
    assert "s3cret" not in caplog.text
