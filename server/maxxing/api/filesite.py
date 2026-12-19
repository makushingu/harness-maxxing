"""HTML pages rendered with their relative assets: GET /api/files/site/<token>/<relative path>.

/api/files/site-url (signed in) hands out a token valid SITE_TTL_S. This router has no cookie check: the token is
the permission. Its scope:
- by default the folder of the HTML file, but ONLY static web assets in that folder tree (`ASSETS`: pages, styles,
  scripts, wasm, pictures, fonts, audio/video) - never notes, data, documents, code or settings (.md, .json, .txt,
  .csv, .pdf, .yaml, .py, .env...): a page's scripts can read whatever its link serves, and anyone the page hands its
  own link to can too. From a topic's `attachments/` folder, pictures and media only;
- the HTML file alone when that folder is too broad - the files root, the home directory, `/`, a folder that is itself
  under a dot folder, the workspace root, `projects/`, a project or its `topics/` folder, a topic's uploads;
- never a dotfile or anything under a dot folder (.ssh, .claude, .env...), never outside files_root.
A token carries its issue time and the id of the session that asked for it: it dies when that session signs out,
when every session is signed out (`sessions_not_before`, also set when the revocation list overflows) and when the
password changes (new signing key). Every response carries `Content-Security-Policy: sandbox`
without allow-same-origin, so the page and its scripts run in an opaque origin: they cannot use the
UI session, read API responses (no CORS) or send the CSRF header.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, Response

from .. import config, security
from .files import SITE_TTL_S, _err, _inside, _mime, _root

router = APIRouter(prefix="/api/files/site", tags=["files"])

SANDBOX = ("sandbox allow-scripts allow-popups allow-forms allow-modals "
           "allow-downloads; frame-ancestors 'self'")


# A file received from someone else (an e-mail attachment, a file sent in Team): shown, but its scripts do not run
# and it loads nothing from the network (no opening tracker, no form posted elsewhere).
RECEIVED = ("sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; form-action 'none'; "
            "frame-ancestors 'self'")


def _received(p: Path) -> bool:
    ws = config.workspace().resolve()
    return any(_inside(p, ws / d / "attachments") for d in ("mail", "team"))


def _sign(payload: bytes) -> str:
    return hmac.new(security._cookie_key(), b"site|" + payload, hashlib.sha256).hexdigest()[:32]


# What a page may load next to it (folder tokens): static web assets only. Data and documents (.json, .csv, .txt, .md,
# .pdf, .xml...) are left out on purpose: a folder holding a page often holds private notes or exports too, and a
# page's scripts (or whoever it sends its link to) can read whatever the link serves.
MEDIA = frozenset("""svg png jpg jpeg gif webp avif ico bmp heic mp4 webm mov m4v ogv mkv mp3 wav ogg oga opus m4a
aac flac""".split())
ASSETS = MEDIA | frozenset("html htm css js mjs wasm woff woff2 ttf otf eot".split())

def _workspace_roots() -> set[Path]:
    """Workspace folders that hold everything of a project / of all projects: a page there gets its file alone."""
    ws = config.workspace().resolve()
    out = {ws, ws / "projects", ws / "extensions"}
    try:
        for proj in (ws / "projects").iterdir():
            out |= {proj.resolve(), (proj / "topics").resolve()}
    except OSError:
        pass
    return out


def _single_file(folder: Path) -> bool:
    """A page whose folder is this broad only gets its own file (see the module docstring)."""
    f = folder.resolve()
    if f in (_root(), Path.home().resolve(), Path("/")) or f in _workspace_roots():
        return True
    if "attachments" in f.parts and config.workspace().resolve() in f.parents:
        return True                                       # a page among a topic's uploads: one file, no neighbours
    return _hidden(f)


def make_token(folder: Path, ttl: int = SITE_TTL_S, file: str | None = None, session: str | None = None,
               device: str | None = None) -> str:
    data: dict = {"d": str(folder), "e": int(time.time()) + ttl, "i": int(time.time())}
    if file:
        data["f"] = file
    if session:
        data["s"] = session                       # signing out (that cookie revoked) ends the link too
        data["v"] = device or ""                  # disconnecting that browser (Settings) ends it as well
    payload = base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")
    return f"{payload}.{_sign(payload.encode())}"


def read_token(token: str) -> tuple[Path, str | None] | None:
    """-> (folder, single file name or None) of a valid token."""
    payload, _, sig = token.partition(".")
    try:
        if not payload or not hmac.compare_digest(sig.encode(), _sign(payload.encode()).encode()):
            return None
        data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    except (ValueError, UnicodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("d"), str) or data.get("e", 0) < time.time():
        return None
    if data.get("s") and security.session_revoked(str(data["s"])):
        return None
    if isinstance(data.get("v"), str) and not security.signin_alive(data["v"] or None):
        return None
    if not _issued_after_sign_out(data.get("i")):
        return None
    return Path(data["d"]), (data.get("f") or None)


def _issued_after_sign_out(issued: object) -> bool:
    """A token minted before `sessions_not_before` (every browser signed out, or the revocation list overflowed)
    is dead, like the cookies of that time. Tokens without an issue time (before 2.0.0a70) are refused."""
    if not isinstance(issued, int):
        return False
    return issued >= security.cutoff(config.load_secrets().get("sessions_not_before"), "sessions_not_before")


def url_for(p: Path, cookie: str | None = None) -> str:
    tok = make_token(p.parent, file=p.name if _single_file(p.parent) else None,
                     session=security.session_id(cookie) if cookie else None,
                     device=security.device_id(cookie) if cookie else None)
    return f"/api/files/site/{tok}/{quote(p.name)}"


def _hidden(rel: Path) -> bool:
    return any(part.startswith(".") for part in rel.parts)


# what a page loads to run: from the interface's own origin, it would run with the interface's rights (its CSP
# counts this origin as 'self', and the sandbox CSP of the response does not apply to a script another page loads)
_RUNS = frozenset({"script", "worker", "sharedworker", "serviceworker", "audioworklet", "paintworklet"})


@router.get("/{token}/{rel:path}")
async def site(token: str, rel: str, request: Request):
    tok = read_token(token)
    if tok is None:
        raise _err(403, "expired", "This preview link expired - reopen the file")
    # the sandboxed page has an opaque origin: its own scripts come "cross-site"; "same-origin" is the interface
    if request.headers.get("sec-fetch-site") == "same-origin" and request.headers.get("sec-fetch-dest") in _RUNS:
        raise _err(403, "forbidden", "A preview's scripts run in its sandboxed page only")
    folder, only = tok
    base = folder.resolve()
    root = _root()
    if "\x00" in rel:                                # resolve() raises ValueError on a NUL byte: a 500
        raise _err(404, "not_found", "File not found")
    if _hidden(Path(rel)):
        raise _err(403, "forbidden", "Hidden files are not served")
    if only is not None:                           # single-file token: that file, nothing else
        try:
            p = (folder / only).resolve()
        except (OSError, RuntimeError):            # RuntimeError: a symlink loop (Python 3.12), was a 500
            raise _err(404, "not_found", "File not found") from None
        if rel != only or p.parent != base or not _inside(p, root):
            raise _err(403, "forbidden", "Outside the page folder")
        if _hidden(p.relative_to(root)) or p.suffix.lower().lstrip(".") not in ASSETS:
            raise _err(403, "forbidden", "Hidden files and documents are not served in a preview")
    else:
        try:
            p = (folder / rel).resolve()
            if p.is_dir():
                p = (p / "index.html").resolve()
        except (OSError, RuntimeError):            # ENAMETOOLONG, or a symlink loop (RuntimeError): was a 500
            raise _err(404, "not_found", "File not found") from None
        if not _inside(p, base) or not _inside(p, root) or _hidden(p.relative_to(base)):
            raise _err(403, "forbidden", "Outside the page folder")
        ext = p.suffix.lower().lstrip(".")
        if ext not in ASSETS:
            raise _err(403, "forbidden", "Only pages and their static assets (styles, scripts, pictures, fonts, "
                                         "media) are served in a preview")
        ws = config.workspace().resolve()
        if "attachments" in p.relative_to(base).parts and (base == ws or ws in base.parents) and ext not in MEDIA:
            # a page in a topic folder may show the pictures and videos sent in its chats, not the other files
            raise _err(403, "forbidden", "A topic's attachments are served to a page as pictures and media only")
    try:
        found = p.is_file()
    except OSError:
        found = False
    if not found:
        raise _err(404, "not_found", "File not found")
    headers = {
        "Content-Security-Policy": RECEIVED if _received(p) else SANDBOX, "X-Content-Type-Options": "nosniff",
        # no-cache: every view asks again (ETag keeps it cheap), so a sign-out or a revoked link takes effect at once
        "Cache-Control": "private, no-cache", "Referrer-Policy": "no-referrer"}
    if request.query_params.get("quote") == "1" and p.suffix.lower() in (".html", ".htm") and not _received(p):
        page = _with_quote_bridge(p)
        if page is not None:
            return Response(page, media_type="text/html; charset=utf-8", headers=headers)
    return FileResponse(p, media_type=_mime(p), headers=headers)


# A page shown in a session's thread (`?quote=1`) tells the interface what text is selected in it, so the "Quote"
# pill of the replies works on it too. Only the selected text and where it sits go out, to the parent window; the
# interface checks the message comes from its own frame and puts nothing back but "clear the selection".
QUOTE_BRIDGE = b"""<script>(()=>{if(window.parent===window)return;let t=0,down=false;
const say=(text,r)=>window.parent.postMessage({mx:'quote-selection',text,rect:r},'*');
const send=()=>{const s=getSelection();const x=s&&!s.isCollapsed&&s.rangeCount?s.toString().trim().slice(0,20000):'';
if(!x)return say('',null);const b=s.getRangeAt(0).getBoundingClientRect();say(x,{x:b.left,y:b.top,w:b.width,h:b.height})};
addEventListener('pointerdown',()=>{down=true;clearTimeout(t);say('',null)},true);
addEventListener('pointerup',()=>{down=false;clearTimeout(t);t=setTimeout(send,10)},true);
document.addEventListener('selectionchange',()=>{if(down)return;clearTimeout(t);t=setTimeout(send,250)});
addEventListener('scroll',()=>say('',null),true);
addEventListener('message',e=>{if(e.source===window.parent&&e.data&&e.data.mx==='quote-clear')getSelection().removeAllRanges()})})()</script>"""
QUOTE_MAX_BYTES = 5 * 1024 * 1024


def _with_quote_bridge(p: Path) -> bytes | None:
    """The page with the selection bridge at its end (after </body> is fine for every browser), None when too big
    or UTF-16 (the ASCII script would be read as UTF-16 garbage: that page is served as it is, without the bridge)."""
    try:
        if p.stat().st_size > QUOTE_MAX_BYTES:
            return None
        page = p.read_bytes()
        if page[:2] in (b"\xff\xfe", b"\xfe\xff"):
            return None
        return page + b"\n" + QUOTE_BRIDGE
    except OSError:
        return None
