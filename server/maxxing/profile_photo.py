"""The user's profile photo (Settings -> Profile), kept on this server, and the cached photos of Team contacts.

Own photo: `<state>/profile/photo` (JPEG, PNG or WebP, checked by its first bytes, at most PHOTO_MAX; the browser
already crops it square and shrinks it to 256 px). `config.profile.photo` = the first 16 hex characters of its
SHA-256: the version the UI and the contacts see (`?v=`), empty = no photo.
A contact's photo is asked to its server only when its version changes (signed GET /api/team-peer/photo, see
teampeer.fetch_photo) and kept in `<state>/team/photos/<person id>-<version>`. Never SVG (no script in an <img>
we serve).
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path

from . import config

PHOTO_MAX = 512 * 1024
VERSION = re.compile(r"[0-9a-f]{16}")
_busy: set[str] = set()                     # fetches in flight: a second request for the same photo waits for none
_busy_lock = threading.Lock()
_failed: dict[str, float] = {}              # "<pid>-<version>" -> when a fetch failed (asked again after RETRY_S)
RETRY_S = 600
own_lock = threading.Lock()                 # the own photo and its version in config.json change together


def sniff(data: bytes) -> str | None:
    """The image type of these bytes (only the 3 we serve), else None."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


PHOTO_PX_MAX = 4096     # a side: a small file can declare huge dimensions, decoded in full by every browser


def dimensions(data: bytes) -> tuple[int, int] | None:
    """(width, height) declared by a JPEG / PNG / WebP, None when they cannot be read."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
            return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8X":
                return int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
            if kind == b"VP8L" and data[20] == 0x2F:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
            return None
        if data[:3] == b"\xff\xd8\xff":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:                             # a stray byte: skipped, as libjpeg does (browsers
                    i += 1                                      # decode the image anyway)
                    continue
                m = data[i + 1]
                if m == 0xFF:                                   # fill byte
                    i += 1
                elif m in (0x01, *range(0xD0, 0xDA)):           # markers without a length
                    i += 2
                elif 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):     # a frame header
                    return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
                else:
                    i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    except IndexError:
        pass
    return None


def oversized(data: bytes) -> bool:
    return max(dimensions(data) or (0, 0)) > PHOTO_PX_MAX


def own_path() -> Path:
    return config.STATE / "profile" / "photo"


def save(data: bytes) -> str:
    """Store a new own photo -> its version. ValueError if it is not a small JPEG / PNG / WebP."""
    if not data or len(data) > PHOTO_MAX:
        raise ValueError("too_large" if data else "empty")
    if not sniff(data):
        raise ValueError("not_an_image")
    if oversized(data):
        raise ValueError("too_large")
    p = own_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".photo-", suffix=".part")   # one per save: never shared
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return hashlib.sha256(data).hexdigest()[:16]


def remove() -> None:
    own_path().unlink(missing_ok=True)


def _typed(p: Path) -> tuple[Path, str] | None:
    """(path, mime) of the image file p, None when it is missing or not an image."""
    try:
        with open(p, "rb") as f:
            mime = sniff(f.read(16))
    except OSError:
        return None
    return (p, mime) if mime else None


def own() -> tuple[Path, str] | None:
    """(path, mime) of the own photo, or None."""
    return _typed(own_path())


def prune(current: dict[str, str]) -> None:
    """Drop the cached photos that are not the current version of a person still known here (`current`: person
    id -> photo version): a forgotten contact, a member of no shared group any more, an old or removed photo."""
    try:
        files = list(_cache_dir().iterdir())
    except OSError:
        return
    for f in files:
        if f.name.startswith("."):              # a download being written
            continue
        pid, _, version = f.name.rpartition("-")
        if current.get(pid) != version:
            f.unlink(missing_ok=True)


def _remember_failure(key: str) -> None:
    now = time.time()
    for k in [k for k, at in _failed.items() if now - at >= RETRY_S]:   # asked again anyway: forgotten
        _failed.pop(k, None)
    _failed[key] = now


def _cache_dir() -> Path:
    return config.STATE / "team" / "photos"


def cached(pid: str, version: str) -> tuple[Path, str] | None:
    """(path, mime) of a contact's photo at this version, fetched from its server the first time (None if it has
    none, cannot be reached, or sent something that is not an image)."""
    if not VERSION.fullmatch(version or "") or not re.fullmatch(r"p_[0-9a-f]{6,32}", pid or ""):
        return None
    from . import teampeer
    if not teampeer.announces_photo(pid, version):
        return None                             # not (or no longer) someone we know, or not their photo now
    d = _cache_dir()
    p = d / f"{pid}-{version}"
    if not p.is_file():
        key = f"{pid}-{version}"
        if time.time() - _failed.get(key, 0) < RETRY_S:
            return None
        with _busy_lock:
            if key in _busy:                    # another request is fetching it: no second download
                return None
            _busy.add(key)
        try:
            data = teampeer.fetch_photo(pid, version)
            if not data or not sniff(data) or oversized(data) or hashlib.sha256(data).hexdigest()[:16] != version:
                _remember_failure(key)
                return None
            d.mkdir(parents=True, exist_ok=True)
            for old in d.glob(f"{pid}-*"):      # one version per person
                if old.name != p.name:
                    old.unlink(missing_ok=True)
            fd, tmp = tempfile.mkstemp(dir=d, prefix=f".{pid}-", suffix=".part")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                os.replace(tmp, p)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
                return None
        finally:
            with _busy_lock:
                _busy.discard(key)
    return _typed(p)                            # None when replaced by a newer version meanwhile
