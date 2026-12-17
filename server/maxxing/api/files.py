"""File browser API, confined to config `files_root`. See docs/dev/API.md#files.

Every path is absolute and must resolve (symlinks followed) inside files_root, else 403.
Mutations act on the entry itself (a symlink is moved/deleted, never its target).
"""
from __future__ import annotations

import asyncio
import bz2
import contextlib
import gzip
import hashlib
import hmac
import lzma
import mimetypes
import os
import secrets
import shutil
import stat
import struct
import subprocess
import tarfile
import tempfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from .. import config, documents, downloads, security, videos, workspace
from ..security import require_auth
from .sessions import save_uploads

router = APIRouter(prefix="/api/files", tags=["files"], dependencies=[Depends(require_auth)])

READ_MAX = 2 * 1024 * 1024
THUMB_TIMEOUT_S = 30
# Thumbnails (ffmpeg / pdftoppm, up to 30 s each) run in their own small pool: a grid of 100 new photos queues
# here instead of filling the shared worker threads every other request (health, lists, settings) needs.
THUMB_JOBS = 3
_thumb_pool = ThreadPoolExecutor(max_workers=THUMB_JOBS, thread_name_prefix="mx-thumb")
_thumb_jobs: dict[tuple, asyncio.Future] = {}   # (file, mtime, width...) -> its render in flight (shared)
SEARCH_MAX = 50
SEARCH_SCAN_MAX = 200_000
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".cache", ".next", "dist",
             "build", ".mypy_cache", ".pytest_cache", "attachments"}
VIDEO_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".m4v"}
# demuxers allowed for an image thumbnail (mov: AVIF / HEIC); see videos.VIDEO_FORMATS
IMAGE_FORMATS = "image2,png_pipe,apng,jpeg_pipe,jpegxl_pipe,gif,webp_pipe,bmp_pipe,tiff_pipe,ico,mov"
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".tif", ".tiff", ".avif", ".heic", ".heif"}
CONVERT_EXT = {".tif", ".tiff", ".heic", ".heif"}    # browsers cannot show them: the viewer always gets a WebP
PDF_EXT = {".pdf"}
MOV_IMAGE_EXT = {".avif", ".heic", ".heif"}         # still images in an ISO media (mov) container
ARCHIVE_MAX = 5000                                   # entries listed by /archive
ARCHIVE_READ_MAX = 256 << 20                         # a tar is read (decompressed) this far at most, then truncated
ARCHIVE_TIME_S = 3.0                                 # and for this long at most (a zip's directory too)
SITE_TTL_S = 2 * 3600


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"error": code, "message": message})


# ---- path confinement ----------------------------------------------------------------------
def _root() -> Path:
    return config.files_root().resolve()


def _inside(p: Path, root: Path) -> bool:
    return p == root or root in p.parents


def resolve(path: str | None, *, follow: bool = True, new: bool = False) -> Path:
    """Absolute path inside files_root. follow=False keeps a final symlink itself (for mutations); new=True: the
    last part is a name to create, taken as typed."""
    root = _root()
    raw = Path(path) if path else root
    if not raw.is_absolute():
        raise _err(400, "bad_path", "Paths must be absolute")
    raw = _unshow(raw.parent) / raw.name if new and raw.name else _unshow(raw)
    try:
        too_long = any(len(os.fsencode(part)) > 255 for part in raw.parts)   # ENAMETOOLONG in mkdir/write/move
    except UnicodeEncodeError:                       # a lone surrogate that is no escaped byte (`\ud800`)
        raise _err(400, "bad_path", "Invalid path") from None
    if too_long:
        raise _err(400, "bad_path", "A name is longer than 255 bytes")
    # follow=False / new=True never resolve the last part: refuse a NUL here
    if "\x00" in raw.name:
        raise _err(400, "bad_path", "Invalid path")
    try:
        p = raw.resolve() if follow else raw.parent.resolve() / raw.name
        if raw.name in ("", ".", ".."):
            p = raw.resolve()
    except (ValueError, RuntimeError, OSError):      # NUL byte, symlink loop (OSError from Python 3.13)
        raise _err(400, "bad_path", "Invalid path") from None
    if not _inside(p, root):
        raise _err(403, "forbidden", "Outside the files root")
    return p


def confined(path: str, within: list[str]) -> Path:
    """resolve(path), and with `within` (folders of the files root, e.g. an agent's own: what its answers may show)
    the real path must also be inside the real path of one of them (a link that leads out is refused) and the path
    as written may hold no `.` / `..` part. No `within`: resolve() alone."""
    p = resolve(path)
    if not within:
        return p
    if any(part in (".", "..") for part in path.split("/")):
        raise _err(403, "forbidden", "Outside the allowed folders")
    for w in within[:20]:
        if _inside(p, resolve(w)):
            return p
    raise _err(403, "forbidden", "Outside the allowed folders")


def _unshow(raw: Path) -> Path:
    """Undo _shown() for a path the UI sends back: a part with U+FFFD is the one name of its folder shown that way
    (else unchanged, so a 404). Two names shown the same (a Latin-1 `caf\xe9` next to a literal `caf\ufffd`): 409,
    never a guess."""
    if "\ufffd" not in str(raw):
        return raw
    cur = Path(raw.anchor)
    for part in raw.parts[1:]:
        if "\ufffd" in part:
            try:
                hits = [n for n in os.listdir(cur) if not n.isascii() and _shown(n) == part]
            except (OSError, ValueError):
                return raw
            if len(hits) > 1:
                raise _err(409, "ambiguous", "Two names in this folder look the same: rename one in a terminal")
            if len(hits) != 1:
                return raw
            part = hits[0]
        cur = cur / part
    return cur


def _mime(p: Path) -> str:
    return mimetypes.guess_type(p.name)[0] or ("inode/directory" if p.is_dir() else "application/octet-stream")


async def _t(fn: Callable[..., Any], *a: Any) -> Any:
    return await asyncio.to_thread(fn, *a)


# ---- read ----------------------------------------------------------------------------------
def _shown(s: str) -> str:
    """A name the JSON answer can carry: bytes that are not UTF-8 (a Latin-1 name from a zip or an SMB copy)
    come out of os.* as lone surrogates, which UTF-8 refuses (500): shown as U+FFFD instead."""
    return s if s.isascii() else s.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def _scan_entry(d: os.DirEntry) -> dict | None:
    """One listing entry from a scandir entry (one stat per entry; symlinks followed, a broken one shown as itself
    so it can still be renamed or deleted)."""
    try:
        st = d.stat()
    except OSError:
        try:
            st = d.stat(follow_symlinks=False)
        except OSError:
            return None
    is_dir = stat.S_ISDIR(st.st_mode)
    return {"name": _shown(d.name), "path": _shown(d.path), "type": "dir" if is_dir else "file",
            "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime,
            "mime": "inode/directory" if is_dir else (mimetypes.guess_type(d.name)[0] or "application/octet-stream")}


def _list(p: Path) -> dict:
    if not p.is_dir():
        raise _err(404, "not_found", "Not a folder")
    try:
        with os.scandir(p) as it:
            entries = [e for e in (_scan_entry(d) for d in it) if e]
    except PermissionError:
        raise _err(403, "forbidden", "Permission denied") from None
    entries.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
    root = _root()
    return {"path": _shown(str(p)), "parent": _shown(str(p.parent)) if p != root else None, "root": str(root),
            "entries": entries, "shared": _shared(root)}


def _shared(root: Path) -> str | None:
    """The folder shared between the accounts of an organization and its administrator (managed.share_path), when it
    is on and inside files_root: the Files page shows a shortcut to it."""
    from .. import managed
    try:
        s = managed.share_path()
        return str(s) if s and s.is_dir() and _inside(s.resolve(), root) else None
    except OSError:
        return None


@router.get("/list")
async def list_dir(path: str = ""):
    return JSONResponse(await _t(_list, resolve(path or None)))   # plain JSON: skips jsonable_encoder


def _read(p: Path) -> dict:
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    st = p.stat()
    if st.st_size > READ_MAX:
        raise _err(413, "too_large", "File larger than 2 MB - download it instead")
    data = p.read_bytes()
    if b"\x00" in data[:8192]:
        raise _err(415, "binary", "Binary file")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise _err(415, "binary", "Not a UTF-8 text file") from None
    return {"path": _shown(str(p)), "content": text, "mtime": st.st_mtime, "size": st.st_size,
            "mime": mimetypes.guess_type(p.name)[0] or "text/plain", "editable": os.access(p, os.W_OK)}


@router.get("/read")
async def read(path: str):
    return await _t(_read, resolve(path))


def _cache(v: str) -> str:
    """`v` (the file's mtime, added by the UI when it knows it) makes the URL unique per version: the
    browser keeps it for good. Without it, every load revalidates (ETag -> 304)."""
    return "private, max-age=31536000, immutable" if v else "private, no-cache"


_FILE_CSP = "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'"


def _file_headers(mime: str, cache: str) -> dict[str, str]:
    """Headers of a user file served from our own origin: it must never run script with the UI
    session, whatever its type (html, svg, any xml flavour...). Only passive types that cannot
    script are left without the sandbox CSP: images (not SVG), audio, video, and PDF (Chrome's PDF
    viewer does not load under `sandbox`)."""
    headers = {"Cache-Control": cache, "X-Content-Type-Options": "nosniff"}
    base = mime.split(";")[0].strip().lower()
    passive = (base.startswith(("image/", "audio/", "video/")) and base != "image/svg+xml") or base == "application/pdf"
    if not passive:
        headers["Content-Security-Policy"] = _FILE_CSP
    return headers


# A script served from our own origin would count as 'self' for the UI's script-src: shown as text, never as code
_SCRIPT_TYPES = frozenset({"text/javascript", "application/javascript", "application/x-javascript", "text/ecmascript",
                           "application/ecmascript", "application/wasm", "text/jscript"})


def _serve(p: Path, v: str, download: bool = False) -> FileResponse:
    mime = _mime(p)
    if mime.split(";")[0].strip().lower() in _SCRIPT_TYPES:
        mime = "text/plain; charset=utf-8" if not mime.endswith("wasm") else "application/octet-stream"
    headers = _file_headers(mime, _cache(v))
    if download:
        headers["Content-Disposition"] = downloads.content_disposition(p.name)
    return FileResponse(p, media_type=mime, headers=headers)


# `within` (raw, preview, thumb, stat): the automatic previews of an agent's answers stay in its folders (confined)
Within = Query([], max_length=20)


@router.get("/raw")
async def raw(path: str, download: int = 0, v: str = "", within: list[str] = Within):
    p = await _t(confined, path, within)
    if not await _t(p.is_file):
        raise _err(404, "not_found", "File not found")
    return _serve(p, v, bool(download))


async def _zip_call(what: str, fn: Callable[..., Any], *a: Any) -> Any:
    """fn(*a) in a thread; a zip too large is a 413 that says `what` holds too much."""
    try:
        return await _t(fn, *a)
    except downloads.ZipTooLarge as e:
        much = (f"more than {downloads.ZIP_MAX_FILES:,} files" if e.what == "count"
                else f"more than {downloads.ZIP_MAX_BYTES >> 30} GB")
        raise _err(413, "too_large", f"{what} {much}: too much for one zip") from None
    except PermissionError:
        raise _err(403, "forbidden", "Permission denied") from None


def _zip_size(plan: list) -> dict:
    files = [st for _, _, st in plan if st is not None]
    return {"count": len(files), "size": sum(st.st_size for st in files)}


def _zip_response(plan: list, name: str) -> StreamingResponse:
    return StreamingResponse(downloads.zip_stream(plan), media_type="application/zip", headers={
        "Content-Disposition": downloads.content_disposition(name + ".zip"),
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@router.get("/zip")
async def zip_folder(request: Request, path: str = "", check: int = 0, token: str = ""):
    """A folder as a zip, streamed while it is made (downloads.zip_plan for what goes in). `check=1`: only what it
    would hold, or its 413 (the UI asks first: a refused link download shows no reason). `token=`: the entries
    of a POST /zip (several files and folders), planned again from their paths."""
    if token:
        held = _zip_tokens.get(token)
        if not held or held[0] < time.monotonic() or not hmac.compare_digest(held[1], _cookie_tag(request)):
            raise _err(404, "not_found", "This download link expired")
        plan, name = await _zip_call("These files hold", _zip_plan_many, held[2])
        return _zip_response(plan, name)
    p = resolve(path)
    if not await _t(p.is_dir):
        raise _err(404, "not_found", "Not a folder")
    plan = await _zip_call("This folder holds", downloads.zip_plan, p, _root())
    if check:
        return _zip_size(plan)
    return _zip_response(plan, p.name or "files")


# Several entries in one zip: POST checks them and answers a token, the browser downloads GET /zip?token= (a link
# download cannot POST). The token is a handle, not a credential: the GET still needs the same session cookie.
ZIP_PATHS_MAX = 1000
ZIP_TOKEN_TTL_S = 120
_zip_tokens: dict[str, tuple[float, str, list[str]]] = {}


class ZipIn(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=ZIP_PATHS_MAX)


def _cookie_tag(request: Request) -> str:
    return hashlib.sha256((request.cookies.get(security.COOKIE) or "").encode()).hexdigest()


def _zip_items(paths: list[str]) -> tuple[list[tuple[Path, str]], str]:
    """(resolved path, name in the zip) of each entry, in the order given, duplicates and entries inside another
    one left out; and the zip's name (their folder when they share one). 404 when one is missing."""
    seen: dict[Path, str] = {}
    parents: set[Path] = set()
    for raw in paths:
        p = resolve(raw)
        if not p.exists():
            raise _err(404, "not_found", "Not found")
        name = Path(raw).name or p.name
        seen.setdefault(p, name)
        parents.add(Path(raw).parent)
    items = [(p, n) for p, n in seen.items() if not any(q in seen for q in p.parents)]
    root = _root()
    folder = parents.pop() if len(parents) == 1 else None
    name = folder.name if folder and folder != root and folder.name else "files"
    return items, name


def _zip_plan_many(paths: list[str]) -> tuple[list, str]:
    items, name = _zip_items(paths)
    return downloads.zip_plan_many(items, _root()), name


@router.post("/zip")
async def zip_many(body: ZipIn, request: Request):
    """Several files and folders as one zip: checked here (paths, caps), then downloaded by GET /zip?token=."""
    plan, name = await _zip_call("These files hold", _zip_plan_many, body.paths)
    now = time.monotonic()
    for k in [k for k, v in _zip_tokens.items() if v[0] < now]:
        del _zip_tokens[k]
    while len(_zip_tokens) >= 200:                       # a burst of requests: the oldest go first
        del _zip_tokens[next(iter(_zip_tokens))]
    token = secrets.token_urlsafe(24)
    _zip_tokens[token] = (now + ZIP_TOKEN_TTL_S, _cookie_tag(request), list(body.paths))
    return {**_zip_size(plan), "name": name + ".zip", "token": token, "expires_in": ZIP_TOKEN_TTL_S}


PREVIEW_MIN_BYTES = 300 * 1024            # smaller images are shown as they are
PREVIEW_W = 2048                          # the viewer asks for this width (web: PREVIEW_W)
PREVIEW_ORIGINAL_EXT = {".gif", ".svg"}   # animated / vector: never flattened into a still WebP


@router.get("/preview")
async def preview(path: str, w: int = Query(2048, ge=64, le=4096), v: str = "", within: list[str] = Within):
    """An image for the viewer: a WebP at most `w` px wide when the original is heavy, else the original."""
    p = await _t(confined, path, within)
    if not await _t(p.is_file):
        raise _err(404, "not_found", "File not found")
    ext = p.suffix.lower()
    if ext not in IMAGE_EXT and not _mime(p).startswith("image/"):
        raise _err(415, "unsupported", "Not an image")
    size = (await _t(p.stat)).st_size
    convert = ext in CONVERT_EXT
    if not convert and (size <= PREVIEW_MIN_BYTES or ext in PREVIEW_ORIGINAL_EXT):
        return _serve(p, v)
    f, mime = await _render(p, w)
    if f == p:                                # no ffmpeg: the original (or nothing the browser can show)
        if convert:
            raise _err(415, "unsupported", "This image format cannot be converted on this server")
        return _serve(p, v)
    return FileResponse(f, media_type=mime, headers=_file_headers(mime, _cache(v)))


def _video(path: str) -> Path:
    p = resolve(path)
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    if p.suffix.lower() not in VIDEO_EXT and not _mime(p).startswith("video/"):
        raise _err(415, "unsupported", "Not a video")
    return p


_video_threads = ThreadPoolExecutor(max_workers=4, thread_name_prefix="mx-video-api")


async def _video_call(fn: Callable[..., Any], *a: Any) -> Any:
    """Video work (ffprobe up to 15 s) on threads of its own: slow probes never hold up the other file routes."""
    try:
        return await asyncio.get_running_loop().run_in_executor(_video_threads, fn, *a)
    except videos.VideoError as e:
        raise _err(422, "video_unavailable", str(e)) from e
    except subprocess.TimeoutExpired as e:
        raise _err(504, "timeout", "The video took too long to read") from e


@router.get("/video")
async def video_info(path: str):
    """Size, codec and bitrate of a video, the lighter copies it offers and their state, and the copy "Auto" plays."""
    p = await _t(_video, path)
    return await _video_call(videos.status, p)


class VideoPrepareIn(BaseModel):
    path: str
    q: int


@router.post("/video/prepare")
async def video_prepare(body: VideoPrepareIn):
    """Start making the lighter copy at height `q` (one at a time, low priority); poll GET /video for progress."""
    p = await _t(_video, body.path)
    return await _video_call(videos.prepare, p, body.q)


@router.get("/video/stream")
async def video_stream(path: str, q: int, v: str = ""):
    """The ready copy at height `q` (H.264 + AAC, fast start; Range requests supported)."""
    p = await _t(_video, path)
    f = await _video_call(videos.variant_path, p, q)
    if not await _t(f.is_file):
        raise _err(404, "not_ready", "This quality is not ready yet")
    # the cache drops the least recently played copies first: the access time only. A new mtime would change the
    # ETag / Last-Modified of each response, and the browser's next Range request (If-Range) would get the whole
    # file again (200) instead of its range (206): the playback restarts or stalls.
    st = await _t(f.stat)
    await _t(lambda: os.utime(f, ns=(time.time_ns(), st.st_mtime_ns)))
    return FileResponse(f, media_type="video/mp4", stat_result=st, headers=_file_headers("video/mp4", _cache(v)))


# ---- thumbnails ----------------------------------------------------------------------------
def _nice() -> list[str]:
    """Renders run below the server and the sessions (like video copies)."""
    nice = shutil.which("nice")
    return [nice, "-n", "10"] if nice else []


THUMB_MEM = 4 << 30     # bytes of address space for one ffmpeg: a picture of huge dimensions fails instead of
                        # taking the server's memory (a 4K video needs well over 1 GB of it, mostly unused)


def _capped() -> list[str]:
    prlimit = shutil.which("prlimit")
    return [prlimit, f"--as={THUMB_MEM}"] if prlimit else []


def _ffmpeg_thumb(src: Path, dest: Path, w: int, video: bool, h: int = 0) -> bool | None:
    """True: dest written; False: ffmpeg cannot read the file; None: no ffmpeg or it timed out (worth another try).
    `h`: at least this height too (a wide picture shown in a box of fixed height is not stretched)."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    scale = f"scale='min(iw,min(4096,max({w},{h}*iw/ih)))':-2" if h else f"scale='min({w},iw)':-2"
    # a temp file of its own, renamed once complete: a timeout, a crash or a parallel request for the same
    # thumbnail never sees (nor keeps in the cache) a half-written WebP; .webp: _trim_thumbs sweeps crash leftovers
    tmp = dest.with_name(f"{dest.stem}.{secrets.token_hex(4)}.part.webp")
    try:
        for seek in (["-ss", "1"] if video else []), []:
            # file protocol and media demuxers only: a playlist-like input (m3u8, ffconcat...) whatever its name cannot
            # make ffmpeg fetch URLs or pipes, nor open another file (a link out of the files root) and draw it
            # a "%" in the path: image2 would read it as a sequence pattern (a%d.png -> a1.png, maybe a link out of
            # the root); force image2 with no pattern (its private option: refused by the other demuxers)
            # (AVIF/HEIC/HEIF are mov containers image2 cannot read: name the mov demuxer, which reads no pattern)
            single = ([] if video or "%" not in str(src) else ["-f", "mov"] if src.suffix.lower() in MOV_IMAGE_EXT
                      else ["-f", "image2", "-pattern_type", "none"])
            cmd = [*_nice(), *_capped(), ffmpeg, "-v", "error", "-y", "-protocol_whitelist", "file",
                   "-format_whitelist", videos.VIDEO_FORMATS if video else IMAGE_FORMATS, *seek, *single, "-i", str(src),
                   "-frames:v", "1", "-vf", scale, "-c:v", "libwebp", "-quality", "78", "-f", "webp", str(tmp)]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=THUMB_TIMEOUT_S)
            except (subprocess.TimeoutExpired, OSError):
                return None
            if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                os.replace(tmp, dest)
                return True
            if not video:
                break
        return False
    finally:
        tmp.unlink(missing_ok=True)


PDF_PAGE_MAX_H = 8192                              # px: the height of a rendered page, beyond it the page is cut


def _pdf_thumb(src: Path, dest: Path, w: int, page: int = 1, wide: bool = False) -> bool | None:
    """A page of a PDF (the first: its thumbnail) -> WebP (pdftoppm renders it, ffmpeg encodes it); False/None as
    _ffmpeg_thumb. `w` bounds its longer side, or its width with `wide` (a page to read)."""
    pdftoppm = shutil.which("pdftoppm")
    if not pdftoppm:
        return None
    with tempfile.TemporaryDirectory(prefix="mx-pdf-") as tmp:
        out = Path(tmp) / "page"
        try:
            # a page to read is cut at PDF_PAGE_MAX_H px: a 10 x 5000 pt page made a TIFF of 600 MB in /tmp (memory)
            scale = (["-scale-to-x", str(w), "-scale-to-y", "-1", "-H", str(PDF_PAGE_MAX_H)] if wide
                     else ["-scale-to", str(w)])
            # an uncompressed TIFF: written at once, when the PNG of a page costs 0.3 s of compression for nothing
            r = subprocess.run([*_nice(), *_capped(), pdftoppm, "-f", str(page), "-l", str(page), "-singlefile", "-tiff", *scale,
                                str(src), str(out)], capture_output=True, timeout=THUMB_TIMEOUT_S)
        except (subprocess.TimeoutExpired, OSError):
            return None
        tif = out.with_suffix(".tif")
        if r.returncode != 0 or not tif.exists():
            return False
        return _ffmpeg_thumb(tif, dest, w, False)


THUMB_WIDTHS = (160, 320, 640, 1280, 2048, 4096)   # a few sizes per file (any width asked maps up to one)
THUMBS_MAX = 512 * 1024**2                         # the thumbnail cache, oldest first beyond it
_thumbs_trimmed = 0.0


def _trim_thumbs() -> None:
    """Keep state/thumbs under THUMBS_MAX (checked at most every 10 min, after a new thumbnail)."""
    global _thumbs_trimmed
    now = time.time()
    if now - _thumbs_trimmed < 600:
        return
    _thumbs_trimmed = now
    files = []
    for f in config.state_dir("thumbs").glob("*.webp"):
        try:
            st = f.stat()
        except OSError:
            continue
        files.append((st.st_mtime, st.st_size, f))
    total = sum(x[1] for x in files)
    for _, size, f in sorted(files, key=lambda x: x[0]):
        if total <= THUMBS_MAX * 0.8:
            break
        f.unlink(missing_ok=True)
        total -= size


THUMB_FAIL_TTL = 600                               # a file ffmpeg/pdftoppm could not read is not tried again before
_thumb_failed: dict[str, float] = {}               # key of the thumbnail -> when it failed


def _failed_recently(key: str) -> bool:
    at = _thumb_failed.get(key)
    return at is not None and time.time() - at < THUMB_FAIL_TTL


def _remember_failure(key: str, ok: bool | None) -> None:
    """A broken video ran 2 ffmpeg (a broken PDF a pdftoppm) at every display of its folder: remember the failure
    (not a timeout nor a missing tool) for this version of the file."""
    if ok is False:
        if len(_thumb_failed) >= 4096:
            _thumb_failed.clear()
        _thumb_failed[key] = time.time()


def _cached(key: str, size: int, make: Callable[[Path], bool | None]) -> Path | None:
    """The render cached under `key` in state/thumbs, else made by make(dest) (not tried again for a while after a
    failure, see _remember_failure); None when it could not be made."""
    key = hashlib.sha1(key.encode()).hexdigest()
    dest = config.state_dir("thumbs") / f"{key}.webp"
    if dest.exists():
        return dest
    failed = f"{key}|{size}"
    ok = None if _failed_recently(failed) else make(dest)
    if ok:
        _trim_thumbs()
        return dest
    _remember_failure(failed, ok)
    return None


async def _mtime_ns(p: Path) -> int:
    try:
        return (await _t(p.stat)).st_mtime_ns
    except OSError:
        return 0


def _bucket(n: int) -> int:
    return next((b for b in THUMB_WIDTHS if b >= n), THUMB_WIDTHS[-1]) if n else 0


def _thumb(p: Path, w: int, h: int = 0) -> tuple[Path, str]:
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    w, h = _bucket(w), _bucket(h)
    ext = p.suffix.lower()
    pdf, video = ext in PDF_EXT, ext in VIDEO_EXT
    if not pdf and not video and ext not in IMAGE_EXT and not _mime(p).startswith("image/"):
        raise _err(415, "unsupported", "No thumbnail for this file type")
    st = p.stat()
    f = _cached(f"{p}|{st.st_mtime_ns}|{w}|pdf" if pdf else f"{p}|{st.st_mtime_ns}|{w}{f'x{h}' if h else ''}",
                st.st_size, lambda dest: _pdf_thumb(p, dest, w) if pdf else _ffmpeg_thumb(p, dest, w, video, h))
    if f:
        return f, "image/webp"
    if pdf:
        raise _err(415, "unsupported", "Thumbnail unavailable (pdftoppm missing or failed)")
    if video:
        raise _err(415, "unsupported", "Thumbnail unavailable (ffmpeg missing or failed)")
    return p, _mime(p)                        # fallback: the original image


async def _render(p: Path, w: int, h: int = 0) -> tuple[Path, str]:
    """_thumb in the thumbnail pool (previews too: up to 30 s of ffmpeg each, never in the shared worker threads);
    requests for the same version of a file and width wait for one render instead of running ffmpeg each (a file
    rewritten meanwhile - a video still being written - gets its own render, never the old one's result)."""
    return await _pooled((str(p), await _mtime_ns(p), _bucket(w), _bucket(h)), _thumb, p, w, h)


async def _pooled(key: tuple, fn: Callable[..., Any], *a: Any) -> Any:
    """fn(*a) in the thumbnail pool, once for every request that asks for the same `key` meanwhile."""
    loop = asyncio.get_running_loop()
    fut = _thumb_jobs.get(key)
    if fut is None or fut.get_loop() is not loop:
        fut = loop.run_in_executor(_thumb_pool, fn, *a)
        _thumb_jobs[key] = fut

        def done(f: asyncio.Future) -> None:
            if _thumb_jobs.get(key) is f:
                del _thumb_jobs[key]
            if not f.cancelled():
                f.exception()                 # retrieved: no "never retrieved" warning when every waiter left
        fut.add_done_callback(done)
    return await asyncio.shield(fut)


GIF_ANIM_MAX = 8 * 1024**2                # anim=1: a GIF up to this size is served as it is (it moves), else a still


@router.get("/thumb")
async def thumb(path: str, w: int = Query(320, ge=16, le=4096), v: str = "", anim: int = 0,
                within: list[str] = Within, h: int = Query(0, ge=0, le=4096)):
    p = await _t(confined, path, within)
    if anim and p.suffix.lower() == ".gif" and await _t(p.is_file) and (await _t(p.stat)).st_size <= GIF_ANIM_MAX:
        return _serve(p, v)
    f, mime = await _render(p, w, h)
    return FileResponse(f, media_type=mime, headers=_file_headers(mime, _cache(v)))


# ---- archives ------------------------------------------------------------------------------
class _ReadCap(Exception):
    pass


class _Capped:
    """Decompressed stream of a tar: listing its members reads through their data, so a small "bomb" would keep a
    thread busy for minutes. Raises _ReadCap past ARCHIVE_READ_MAX bytes or ARCHIVE_TIME_S."""

    def __init__(self, f, deadline: float):
        self.f, self.n, self.deadline = f, 0, deadline

    def read(self, size: int = -1) -> bytes:
        if self.n > ARCHIVE_READ_MAX or time.monotonic() > self.deadline:
            raise _ReadCap
        data = self.f.read(min(size, 1 << 20) if size and size > 0 else 1 << 20)
        self.n += len(data)
        return data


def _decompressed(f):
    head = f.read(6)
    f.seek(0)
    if head[:2] == b"\x1f\x8b":
        return gzip.GzipFile(fileobj=f)
    if head[:3] == b"BZh":
        return bz2.BZ2File(f)
    if head == b"\xfd7zXZ\x00":
        return lzma.LZMAFile(f)
    return f


def _zip_directory(f, deadline: float):
    """Entries of a zip's central directory, read one by one (zipfile.ZipFile loads all of them first: 400k entries
    cost seconds and hundreds of MB). Yields (name, size, is_dir, date_time); raises zipfile.BadZipFile."""
    size = f.seek(0, os.SEEK_END)
    f.seek(max(0, size - 65558))
    tail = f.read()
    i = tail.rfind(b"PK\x05\x06")
    if i < 0 or len(tail) - i < 22:
        raise zipfile.BadZipFile("no end of central directory")
    eocd = size - len(tail) + i
    _, _, _, _, n, cd_size, cd_off, _ = struct.unpack("<4s4H2LH", tail[i:i + 22])
    if n == 0xFFFF or cd_size == 0xFFFFFFFF or cd_off == 0xFFFFFFFF:      # zip64: the real values are elsewhere
        loc = tail[i - 20:i] if i >= 20 else b""
        if loc[:4] != b"PK\x06\x07":
            raise zipfile.BadZipFile("zip64 locator missing")
        f.seek(struct.unpack("<Q", loc[8:16])[0])
        rec = f.read(56)
        if rec[:4] != b"PK\x06\x06":
            raise zipfile.BadZipFile("zip64 end record missing")
        n, cd_size, cd_off = struct.unpack("<QQQ", rec[32:56])
        eocd = struct.unpack("<Q", loc[8:16])[0]
    f.seek(max(0, eocd - cd_size))                  # like zipfile: data prepended to the archive is allowed
    for _ in range(n):
        if time.monotonic() > deadline:
            raise _ReadCap
        h = f.read(46)
        if len(h) < 46 or h[:4] != b"PK\x01\x02":
            raise zipfile.BadZipFile("bad central directory entry")
        flags, tm, dt, usize, nlen, xlen, clen = struct.unpack("<8xH2x2H8xL3H", h[:34])
        raw = f.read(nlen)
        extra = f.read(xlen)
        f.seek(clen, os.SEEK_CUR)
        if usize == 0xFFFFFFFF:                     # zip64 extra field: original size first
            j = 0
            while j + 4 <= len(extra):
                tag, ln = struct.unpack("<HH", extra[j:j + 4])
                if tag == 1 and ln >= 8:
                    usize = struct.unpack("<Q", extra[j + 4:j + 12])[0]
                    break
                j += 4 + ln
        name = raw.decode("utf-8" if flags & 0x800 else "cp437", "replace")
        yield name, usize, name.endswith("/"), ((dt >> 9) + 1980, (dt >> 5) & 15, dt & 31, tm >> 11, (tm >> 5) & 63, (tm & 31) * 2)


_archive_cache: dict[tuple, dict] = {}


def _archive(p: Path) -> dict:
    """List an archive without extracting anything (zip, tar, tar.gz/bz2/xz, single .gz). Bounded: at most
    ARCHIVE_MAX entries, ARCHIVE_READ_MAX decompressed bytes and ARCHIVE_TIME_S (then `truncated`); cached per file
    version, unless the time cap cut it."""
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    if key in _archive_cache:
        return _archive_cache[key]
    name = p.name.lower()
    entries: list[dict] = []
    truncated = timed_out = False
    count = 0
    total = 0
    deadline = time.monotonic() + ARCHIVE_TIME_S
    try:
        if zipfile.is_zipfile(p):
            fmt = "zip"
            with p.open("rb") as f:
                try:
                    for fname, size, is_dir, dt in _zip_directory(f, deadline):
                        count += 1
                        total += size
                        if len(entries) < ARCHIVE_MAX:
                            entries.append({"name": fname, "size": size, "dir": is_dir,
                                            "mtime": time.mktime(dt + (0, 0, -1)) if dt[0] > 1980 else None})
                        else:
                            truncated = True
                except _ReadCap:
                    truncated = True
                    timed_out = time.monotonic() > deadline
        elif tarfile.is_tarfile(p):
            fmt = "tar"
            with p.open("rb") as raw, _decompressed(raw) as f, tarfile.open(fileobj=_Capped(f, deadline), mode="r|") as tf:
                try:
                    for m in tf:
                        count += 1
                        total += m.size
                        if count > ARCHIVE_MAX:
                            truncated = True
                            break
                        entries.append({"name": _shown(m.name) + ("/" if m.isdir() else ""), "size": m.size,
                                        "dir": m.isdir(), "mtime": m.mtime or None})
                except _ReadCap:
                    truncated = True
                    timed_out = time.monotonic() > deadline
        elif name.endswith(".gz"):
            fmt = "gzip"
            with p.open("rb") as f:
                f.seek(-4, os.SEEK_END)
                size = int.from_bytes(f.read(4), "little")
            entries.append({"name": _shown(p.name[:-3]), "size": size, "dir": False, "mtime": None})
            count, total = 1, size
        else:
            raise _err(415, "unsupported", "This archive format cannot be listed (zip, tar and gz can)")
    except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError, lzma.LZMAError, struct.error, ValueError) as e:
        raise _err(415, "unsupported", f"Unreadable archive: {type(e).__name__}") from None
    out = {"path": _shown(str(p)), "format": fmt, "entries": entries, "count": count, "total_size": total,
           "truncated": truncated, "size": st.st_size}
    if timed_out:                                     # a slow moment, not the file: list it again next time
        return out
    if len(_archive_cache) >= 32:
        _archive_cache.pop(next(iter(_archive_cache), None), None)
    _archive_cache[key] = out
    return out


@router.get("/archive")
async def archive(path: str):
    return await _t(_archive, resolve(path))


# ---- PDF pages and office documents --------------------------------------------------------
PDF_PAGE_WIDTHS = (640, 1280, 2048)


def _pdf_info(p: Path) -> dict:
    """Pages of a PDF and the shape of the first one (height / width), from pdfinfo."""
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    tools = [shutil.which(x) for x in ("pdfinfo", "pdftoppm", "ffmpeg")]
    if not all(tools):
        raise _err(415, "unsupported", "PDF pages unavailable (poppler-utils or ffmpeg missing)")
    try:
        r = subprocess.run([*_capped(), tools[0], str(p)], capture_output=True, timeout=THUMB_TIMEOUT_S)
    except (subprocess.TimeoutExpired, OSError):
        raise _err(415, "unsupported", "This PDF could not be read") from None
    info = dict(line.split(":", 1) for line in r.stdout.decode("utf-8", "replace").splitlines() if ":" in line)
    try:
        pages = int(info["Pages"])
        w, h = (float(x) for x in info["Page size"].split("pts")[0].split("x"))
    except (KeyError, ValueError):
        raise _err(415, "unsupported", "This PDF could not be read") from None
    if r.returncode != 0 or pages < 1 or w <= 0 or h <= 0:
        raise _err(415, "unsupported", "This PDF could not be read")
    if info.get("Page rot", "0").strip() in ("90", "270"):
        w, h = h, w
    return {"pages": pages, "ratio": round(h / w, 4), "mtime": p.stat().st_mtime}


@router.get("/pdf")
async def pdf_info(path: str):
    """What the page-by-page PDF reader needs (browsers that cannot show a PDF in the page: most phones)."""
    return await _t(_pdf_info, resolve(path))


def _pdf_page(p: Path, n: int, w: int) -> Path:
    st = p.stat()
    f = _cached(f"{p}|{st.st_mtime_ns}|{w}|pdf|{n}", st.st_size, lambda dest: _pdf_thumb(p, dest, w, n, True))
    if f:
        return f
    raise _err(415, "unsupported", "This page could not be rendered")


@router.get("/pdf/page")
async def pdf_page(path: str, n: int = Query(1, ge=1, le=100_000), w: int = Query(1280, ge=64, le=2048), v: str = ""):
    """Page `n` of a PDF as a WebP `w` px wide (640, 1280 or 2048), kept with the thumbnails."""
    p = await _t(resolve, path)
    if not await _t(p.is_file) or p.suffix.lower() not in PDF_EXT:
        raise _err(404, "not_found", "File not found")
    w = next((b for b in PDF_PAGE_WIDTHS if b >= w), PDF_PAGE_WIDTHS[-1])
    f = await _pooled((str(p), await _mtime_ns(p), w, n), _pdf_page, p, n, w)
    return FileResponse(f, media_type="image/webp", headers=_file_headers("image/webp", _cache(v)))


PDF_TEXT_MAX = 2_000_000                           # bytes of text sent for "Copy the text": then `truncated`


def _pdf_text(p: Path) -> dict:
    """The words of a PDF in reading order (pdftotext), for the viewer's "Copy the text". A scan has none."""
    if not p.is_file() or p.suffix.lower() not in PDF_EXT:
        raise _err(404, "not_found", "File not found")
    pdftotext = shutil.which("pdftotext")
    if not pdftotext:
        raise _err(415, "unsupported", "PDF text unavailable (poppler-utils missing)")
    # read from its output and stopped past PDF_TEXT_MAX: the whole text of a crafted PDF is never written to /tmp
    try:
        proc = subprocess.Popen([*_nice(), *_capped(), pdftotext, "-enc", "UTF-8", str(p), "-"],
                                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    except OSError:
        raise _err(415, "unsupported", "This PDF could not be read") from None
    timer = threading.Timer(THUMB_TIMEOUT_S, proc.kill)
    timer.daemon = True
    timer.start()
    try:
        raw = proc.stdout.read(PDF_TEXT_MAX + 1)
        cut = len(raw) > PDF_TEXT_MAX
        if cut:
            proc.kill()
        code = proc.wait()
        late = not timer.is_alive()
    finally:
        timer.cancel()
        proc.stdout.close()
    if late or (code != 0 and not cut):
        raise _err(415, "unsupported", "This PDF could not be read")
    # pdftotext ends every page with a form feed
    text = raw[:PDF_TEXT_MAX].decode("utf-8", "ignore").replace("\f", "\n").strip()
    return {"text": text, "truncated": len(raw) > PDF_TEXT_MAX}


@router.get("/pdf/text")
async def pdf_text(path: str):
    """The text of a PDF (the page-by-page reader shows pictures: nothing to select there)."""
    p = await _t(resolve, path)
    return await _pooled((str(p), "pdf-text"), _pdf_text, p)


# the last documents read, by (path, mtime_ns, size): reopening an unchanged file does not parse it again
DOC_CACHE_ENTRIES = 8
DOC_CACHE_CHARS = 8_000_000            # characters of all the cached results together (a bigger one is not kept)
_doc_cache: dict[tuple, tuple[dict, int]] = {}
_doc_cache_lock = threading.Lock()


def _weight(v: Any) -> int:
    """Rough size of a document result in characters (its strings), to bound the cache."""
    if isinstance(v, str):
        return len(v)
    if isinstance(v, dict):
        return sum(_weight(x) for x in v.values()) + len(v)
    if isinstance(v, (list, tuple)):
        return sum(_weight(x) for x in v) + len(v)
    return 1


def _doc(p: Path) -> dict:
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    st = p.stat()
    key = (str(p), st.st_mtime_ns, st.st_size)
    with _doc_cache_lock:
        hit = _doc_cache.pop(key, None)
        if hit is not None:
            _doc_cache[key] = hit                  # most recently used last
    if hit is not None:
        out = hit[0]
    else:
        try:
            out = documents.read(p)
        except documents.Unreadable as e:
            raise _err(413 if e.code == "too_large" else 415, e.code, str(e)) from None
        w = _weight(out)
        if w <= DOC_CACHE_CHARS:
            with _doc_cache_lock:
                for k in [k for k in _doc_cache if k[0] == key[0]]:
                    del _doc_cache[k]          # an older version of the same file
                _doc_cache[key] = (out, w)
                while len(_doc_cache) > DOC_CACHE_ENTRIES or sum(x[1] for x in _doc_cache.values()) > DOC_CACHE_CHARS:
                    del _doc_cache[next(iter(_doc_cache))]
    return {"path": _shown(str(p)), "mtime": st.st_mtime, "size": st.st_size, **out}


@router.get("/doc")
async def doc(path: str):
    """A Word / PowerPoint / OpenDocument file as Markdown, a spreadsheet as the rows of its sheets (documents.py)."""
    p = await _t(resolve, path)
    return await _pooled((str(p), await _mtime_ns(p), "doc"), _doc, p)      # up to a few seconds of parsing: not in the shared threads


def _doc_media(p: Path, name: str) -> tuple[bytes, str]:
    if not p.is_file():
        raise _err(404, "not_found", "File not found")
    try:
        return documents.media(p, name)
    except documents.Unreadable as e:
        raise _err(413 if e.code == "too_large" else 404, e.code, str(e)) from None


@router.get("/doc/media")
async def doc_media(path: str, name: str, v: str = ""):
    """A picture inside a document, by the name its Markdown gives (png, jpeg, gif, webp, bmp only)."""
    data, mime = await _t(_doc_media, await _t(resolve, path), name)
    return Response(data, media_type=mime, headers=_file_headers(mime, _cache(v)))


# ---- HTML pages ----------------------------------------------------------------------------
@router.get("/site-url")
async def site_url(path: str, request: Request):
    """A short-lived URL rendering an HTML file with its relative assets (images, CSS, scripts next to
    it). The page runs sandboxed in an opaque origin: no access to the UI session (see filesite.py)."""
    from . import filesite

    p = resolve(path)
    if not await _t(p.is_file):
        raise _err(404, "not_found", "File not found")
    if p.suffix.lower() not in (".html", ".htm"):
        raise _err(415, "unsupported", "Only an HTML page can be opened as a site")
    url = await _t(filesite.url_for, p, request.cookies.get(security.COOKIE))
    return {"url": url, "expires_in": SITE_TTL_S}


class StatIn(BaseModel):
    paths: list[str] = Field(max_length=500)
    within: list[str] = Field(default_factory=list, max_length=20)   # see confined()


def _stat(paths: list[str], within: list[str] | None = None) -> dict:
    out: dict[str, float | None] = {}
    for raw in paths:
        try:
            os.fsencode(raw)
        except UnicodeEncodeError:                  # a lone surrogate: no such file, and no JSON key for it
            continue
        try:
            out[raw] = confined(raw, within or []).stat().st_mtime
        except (HTTPException, OSError, ValueError, RuntimeError):     # RuntimeError: a symlink loop (< 3.13)
            out[raw] = None
    return {"mtimes": out}


@router.post("/stat")
async def stat_paths(body: StatIn):
    """Current mtime of the files shown as previews (null = missing / outside): the UI puts it in their URLs, so
    a file rewritten under the same name shows its new version."""
    return await _t(_stat, body.paths, body.within)


# ---- mutations -----------------------------------------------------------------------------
class WriteIn(BaseModel):
    path: str
    content: str
    expected_mtime: float | None = None
    create_only: bool = False                           # a new file only: an existing one is never replaced (409)


class PathIn(BaseModel):
    path: str


class MoveIn(BaseModel):
    from_: str = Field(alias="from")
    to: str


_write_lock = threading.Lock()         # the mtime check and the replace together: two tabs saving at once, one 409


def _write(p: Path, content: str, expected: float | None, create_only: bool = False) -> dict:
    with _write_lock:
        return _write_locked(p, content, expected, create_only)


def _write_locked(p: Path, content: str, expected: float | None, create_only: bool = False) -> dict:
    if p.is_dir():
        raise _err(400, "is_dir", "Path is a folder")
    if not p.parent.is_dir():
        raise _err(404, "not_found", "Parent folder not found")
    if expected is not None and (not p.exists() or abs(p.stat().st_mtime - expected) > 1e-3):
        raise _err(409, "conflict", "The file changed on disk since it was opened")   # or was deleted meanwhile
    mode = p.stat().st_mode & 0o7777 if p.exists() else None
    # a fresh temp file next to it (never an existing name: a link planted there would send the text elsewhere)
    # short and fixed prefix: a long file name plus the suffix would pass the 255-byte limit
    fd, name = tempfile.mkstemp(prefix=".mx-", suffix=".mx-tmp", dir=p.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            try:
                f.write(content)
            except UnicodeEncodeError:                  # a lone surrogate (\ud800) passes JSON, not UTF-8
                raise _err(400, "bad_content", "The text holds a character that cannot be saved") from None
        os.chmod(tmp, mode if mode is not None else 0o666 & ~config._UMASK)   # noqa: SLF001 (umask read once)
        if create_only:
            try:                                        # atomic: a file made there meanwhile is never replaced
                os.link(tmp, p)
            except FileExistsError:
                raise _err(409, "exists", "A file with this name already exists") from None
        else:
            os.replace(tmp, p)
    finally:
        tmp.unlink(missing_ok=True)
    return {"ok": True, "mtime": p.stat().st_mtime}


@router.put("/write")
async def write(body: WriteIn):
    return await _t(_write, resolve(body.path, follow=True), body.content, body.expected_mtime, body.create_only)


def _mkdir(p: Path) -> dict:
    if p.exists() or p.is_symlink():
        raise _err(409, "exists", "Already exists")
    try:
        p.mkdir(parents=True)
    except (FileExistsError, NotADirectoryError):
        raise _err(409, "exists", "A file is in the way") from None
    return {"ok": True}


@router.post("/mkdir")
async def mkdir(body: PathIn):
    return await _t(_mkdir, resolve(body.path, follow=False, new=True))


def _guard_workspace(p: Path) -> None:
    """The workspace (or a folder holding it) is never moved/deleted here; a folder under a running session is
    refused like the workspace API does (409 has_running_sessions)."""
    ws = workspace.root().resolve()
    if p == ws or p in ws.parents:
        raise _err(403, "forbidden", "Cannot move or delete the workspace")
    from .. import managed
    share = managed.share_path()
    if share is not None:
        with contextlib.suppress(OSError):
            share = share.resolve()
        if p == share or p in share.parents:
            # every account sees it (a mount point in an account): emptying it here would empty it for everyone
            raise _err(403, "forbidden", "The shared folder of the organization cannot be moved or deleted here "
                                         "(its files can; the administrator switches it off in Accounts)")
    if p.is_dir() and not p.is_symlink() and os.path.ismount(p):
        raise _err(403, "forbidden", "A mounted folder cannot be moved or deleted here (its files can)")
    if ws in p.parents:
        try:
            workspace._ensure_idle(str(p.relative_to(ws)))      # noqa: SLF001
        except workspace.WorkspaceError as e:
            raise _err(e.status, e.code, e.message) from None


_move_lock = threading.Lock()          # the "destination is free" check and the move, one move at a time


def _move(src: Path, dst: Path) -> dict:
    with _move_lock:                    # two moves to the same name at once: the second gets the 409
        return _move_locked(src, dst)


def _move_locked(src: Path, dst: Path) -> dict:
    if not src.exists() and not src.is_symlink():
        raise _err(404, "not_found", "Source not found")
    if src == _root():
        raise _err(403, "forbidden", "Cannot move the files root")
    _guard_workspace(src)
    if dst.exists() or dst.is_symlink():
        raise _err(409, "exists", "Destination already exists")
    if src.is_dir() and _inside(dst, src):
        raise _err(400, "bad_path", "Cannot move a folder into itself")
    if not dst.parent.is_dir():
        raise _err(404, "not_found", "Destination folder not found")
    kind = _level_kind(src) if workspace.SLUG_RE.match(src.name) else None
    if kind:                                      # a project or a topic: renamed by the workspace (sessions, agents...)
        ws = workspace.root().resolve()
        a, b = src.relative_to(ws).parts, dst.parent.resolve().relative_to(ws).parts if _inside(dst, ws) else ()
        if b != a[:-1]:
            raise _err(400, "bad_path", f"A {kind} can only be renamed here, not moved to another folder")
        try:
            if kind == "project":
                workspace.update_project(a[1], name=dst.name)
            else:
                workspace.update_topic(a[1], a[3], name=dst.name)
        except workspace.WorkspaceError as e:
            raise _err(e.status, e.code, e.message) from None
        return {"ok": True}
    shutil.move(str(src), str(dst))
    return {"ok": True}


@router.post("/move")
async def move(body: MoveIn):
    return await _t(_move, resolve(body.from_, follow=False), resolve(body.to, follow=False, new=True))


def _level_kind(p: Path) -> str | None:
    """"project" / "topic" for projects/<p> and projects/<p>/topics/<t> (a restore then keeps a slug name when the
    name is taken again), else None."""
    if p.is_symlink() or not p.is_dir():
        return None
    try:
        parts = p.relative_to(workspace.root().resolve()).parts
    except ValueError:
        return None
    if len(parts) == 2 and parts[0] == "projects":
        return "project"
    if len(parts) == 4 and parts[0] == "projects" and parts[2] == "topics":
        return "topic"
    return None


def _delete(p: Path) -> dict:
    if p == _root():
        raise _err(403, "forbidden", "Cannot delete the files root")
    if not p.exists() and not p.is_symlink():
        raise _err(404, "not_found", "Not found")
    _guard_workspace(p)
    kind = _level_kind(p)
    if kind and workspace.SLUG_RE.match(p.name):  # its sessions, agents, hooks and jobs go with it, as from the sidebar
        parts = p.relative_to(workspace.root().resolve()).parts
        try:
            if kind == "project":
                workspace.delete_project(parts[1])
            else:
                workspace.delete_topic(parts[1], parts[3])
        except workspace.WorkspaceError as e:
            raise _err(e.status, e.code, e.message) from None
        return {"ok": True}
    workspace.move_to_trash(p, kind=kind)
    return {"ok": True}


@router.post("/delete")
async def delete(body: PathIn):
    return await _t(_delete, resolve(body.path, follow=False))


@router.post("/upload")
async def upload(dir: str, file: list[UploadFile] = File(...)):
    folder = resolve(dir)
    if not await _t(folder.is_dir):
        raise _err(404, "not_found", "Folder not found")
    return {"files": await _t(save_uploads, file, folder)}


# ---- search --------------------------------------------------------------------------------
def _search(q: str) -> list[dict]:
    term = q.strip().lower()
    if len(term) < 2:
        return []
    out: list[dict] = []
    scanned = 0
    base = workspace.root()
    for cur, dirs, files in os.walk(base):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not d.startswith(".cache"))
        for name in dirs + sorted(files):
            scanned += 1
            if term in name.lower():
                kind = "dir" if name in dirs else "file"
                out.append({"path": _shown(os.path.join(cur, name)), "name": _shown(name), "type": kind})
                if len(out) >= SEARCH_MAX:
                    return out
        if scanned > SEARCH_SCAN_MAX:
            break
    return out


@router.get("/search")
async def search(q: str = ""):
    return await _t(_search, q)
