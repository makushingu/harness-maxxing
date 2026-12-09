"""Lighter copies of videos for the player (see docs/dev/API.md#files).

A 1440p screen recording at 11 Mbit/s, an AV1 rush or a 500 MB export can play badly over a phone connection, and
some browsers do not decode every format (AV1 or HEVC on some, ProRes anywhere). The player plays the original
whenever the browser can decode it and asks for a lighter copy - H.264 + AAC at 1080p, 720p or 480p, "fast start"
(index first, it plays before the end has arrived) - only when the original cannot be decoded or struggles. Copies
are made here with ffmpeg, one at a time, at low priority, and kept in STATE/videos (the least recently played are
removed past VIDEO_CACHE_MAX, never one played in the last COPY_KEEP_S).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import config

log = logging.getLogger("maxxing.videos")

QUALITIES = (1080, 720, 480)
# Sharp enough for screen recordings (text stays readable): crf 20 with a ceiling per height, buffer 2x the ceiling
MAXRATE = {1080: "8M", 720: "4M", 480: "1500k"}
BUFSIZE = {1080: "16M", 720: "8M", 480: "3M"}
ENCODE_PRESET = "faster"
ENCODE_CRF = "20"
COPY_REV = "r2"                        # in the copy's name: copies made with older settings are never served again
# The copy "Auto" falls back on: 1080p for an original above 1080p, else 720p for a heavy one (a codec not every
# browser plays, or more than 6 Mbit/s). Auto still plays the original first when the browser decodes it.
AUTO_TOP = 1080
LIGHT_CODECS = {"h264", "vp9", "vp8"}
LIGHT_HEIGHT = 1080
LIGHT_BITRATE = 6_000_000
VIDEO_CACHE_MAX = 4 * 1024**3
COPY_KEEP_S = 30 * 60                  # a copy played this recently is never removed (it may be playing right now)
PROBE_TIMEOUT_S = 15
SLOW_PROBE_KEEP_S = 10 * 60
ENCODE_TIMEOUT_S = 3 * 3600
PART_STALE_S = 3600                    # a copy in progress writes all the time: older is a dead one
MAX_QUEUED = 20                        # copies waiting behind the running one (one encode at a time)

_lock = threading.Lock()
_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mx-video")   # one encode at a time
_jobs: dict[str, dict] = {}            # cache key -> {state: queued|running|error, progress: 0-1, error}
_probes: OrderedDict[str, dict | VideoError] = OrderedDict()   # file version -> its probe, or why it cannot be read
PROBES_MAX = 500
_probe_slots = threading.BoundedSemaphore(2)   # ffprobes at once: a folder of videos never takes every thread
_probing: dict[str, threading.Lock] = {}


class VideoError(Exception):
    pass


def _ident(p: Path) -> str:
    st = p.stat()
    return hashlib.sha1(f"{p}|{st.st_mtime_ns}|{st.st_size}".encode()).hexdigest()


def cache_dir() -> Path:
    d = config.state_dir("videos")
    d.chmod(0o700)
    return d


def short_side(info: dict) -> int:
    """What "1080p" means: the short side, so a vertical 1080x1920 video is 1080p (its height is 1920)."""
    return min(info["width"], info["height"]) if info.get("width") else info["height"]


def copy_rev(info: dict) -> str:
    """The revision in a copy's name (and its URL). Vertical copies were scaled by height until r2 (a "1080p" copy of
    a 9:16 video was 608 px wide): they get their own names. Vertical as shown: a phone video coded 1920x1080 and
    rotated 90 degrees is vertical too."""
    w, h = info.get("width", 0), info["height"]
    if info.get("rotation") in (90, 270):
        w, h = h, w
    return f"{COPY_REV}-v" if 0 < w < h else COPY_REV


def _copy_key(ident: str, q: int, info: dict) -> str:
    return f"{ident}-{q}-{copy_rev(info)}"


def variant_path(p: Path, q: int) -> Path:
    return cache_dir() / f"{_copy_key(_ident(p), q, probe(p))}.mp4"


# Demuxers ffmpeg/ffprobe may pick for a video (-format_whitelist): never concat, hls or tty, which open other files
# named in the content (a link to a file outside the files root included) or draw a text file as a picture
VIDEO_FORMATS = "mov,matroska,avi"


def _rotation(s: dict) -> int:
    """Quarter turns a player applies (phone videos are often stored sideways with a rotation flag)."""
    rot = 0
    for d in s.get("side_data_list") or []:
        if "rotation" in d:
            rot = d["rotation"]
    rot = rot or (s.get("tags") or {}).get("rotate") or 0
    try:
        return int(round(float(rot))) % 360
    except (TypeError, ValueError):
        return 0


def probe(p: Path) -> dict:
    """{width, height, codec, bitrate, duration, fps, has_audio, audio_bitrate, rotation} of the first video stream
    (cached per file version; `audio_bitrate` 0 = unknown; `width` / `height` as coded, `rotation` 90 / 270 = shown sideways)."""
    key = _ident(p)
    with _lock:
        hit = _fresh(key)
        one = _probing.setdefault(key, threading.Lock()) if hit is None else None
    if one is not None:
        try:
            with one:                               # one ffprobe per file version: the other callers wait for it
                with _lock:
                    hit = _fresh(key)
                if hit is None:
                    try:
                        with _probe_slots:
                            hit = _probe(p)
                    except _NoProbe:                # not cached: installing ffmpeg works without a restart
                        raise
                    except subprocess.TimeoutExpired:   # a huge or broken file: not probed again by every caller
                        hit = _SlowProbe("the video took too long to read")
                    except VideoError as e:         # an unreadable file is not probed again at every opening
                        hit = e
                    with _lock:
                        _probes[key] = hit
                        while len(_probes) > PROBES_MAX:   # the least recently used go first
                            _probes.popitem(last=False)
        finally:
            with _lock:
                _probing.pop(key, None)
    if isinstance(hit, VideoError):
        raise VideoError(str(hit))
    return hit


class _SlowProbe(VideoError):
    """ffprobe passed PROBE_TIMEOUT_S: tried again only after SLOW_PROBE_KEEP_S."""
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.at = time.monotonic()


def _fresh(key: str) -> dict | VideoError | None:
    hit = _probes.get(key)
    if isinstance(hit, _SlowProbe) and time.monotonic() - hit.at > SLOW_PROBE_KEEP_S:
        return None
    if hit is not None:
        _probes.move_to_end(key)
    return hit


class _NoProbe(VideoError):
    pass


def _probe(p: Path) -> dict:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise _NoProbe("ffprobe is not installed")
    # every stream (not only v:0): an audio stream tells a short silent clip (played like a GIF) from a video
    r = subprocess.run([ffprobe, "-v", "error", "-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMATS,
                        "-show_entries", "stream=codec_type,codec_name,width,height,avg_frame_rate,bit_rate:"
                        "stream_tags=rotate,BPS,BPS-eng:stream_side_data=rotation:stream_disposition=attached_pic:format=duration,bit_rate",
                        "-of", "json", str(p)], capture_output=True, text=True, timeout=PROBE_TIMEOUT_S)
    try:
        data = json.loads(r.stdout or "{}")
    except ValueError:
        data = {}
    streams = data.get("streams") or []
    # the cover of an audio file (attached_pic) is a "video" stream of one picture: never the video
    s = next((x for x in streams if x.get("codec_type") == "video" and x.get("height")
              and not (x.get("disposition") or {}).get("attached_pic")), {})
    if not s.get("height"):
        raise VideoError("no video stream")
    fmt = data.get("format") or {}
    a = next((x for x in streams if x.get("codec_type") == "audio"), {})
    num, _, den = str(s.get("avg_frame_rate") or "0/1").partition("/")
    try:
        fps = round(float(num) / float(den or 1), 2)
    except (ValueError, ZeroDivisionError):
        fps = 0.0
    bitrate = int(fmt.get("bit_rate") or s.get("bit_rate") or 0)
    info = {"width": int(s.get("width") or 0), "height": int(s["height"]), "codec": s.get("codec_name") or "",
            "bitrate": bitrate, "duration": float(fmt.get("duration") or 0), "fps": fps,
            "has_audio": bool(a), "audio_bitrate": _audio_bps(a, bitrate), "rotation": _rotation(s)}
    return info


def _audio_bps(a: dict, total: int) -> int:
    """The sound's bitrate (0 = no sound or unknown). MKV / WebM give none per stream: the BPS tag mkvmerge writes,
    else an estimate (half the file's, at most 128k) - unknown, the copy gave the sound 128k and counted it in the
    picture's budget, so a light recording came out heavier than its original and was refused."""
    if not a:
        return 0
    tags = a.get("tags") or {}
    for v in (a.get("bit_rate"), tags.get("BPS"), tags.get("BPS-eng")):
        try:
            if int(v or 0) > 0:
                return int(v)
        except (TypeError, ValueError):
            pass
    return min(128_000, total // 2) if total > 0 else 0


def offered(info: dict) -> list[int]:
    """Lighter qualities worth offering: below the original's short side."""
    return [q for q in QUALITIES if q < short_side(info)]


def auto_quality(info: dict) -> int | None:
    """The copy "Auto" falls back on when the browser cannot decode the original or it struggles: 1080p above 1080p,
    720p for a heavy original at most 1080p, None when the original is light enough for any browser (or nothing
    lighter exists)."""
    qs = offered(info)
    if short_side(info) > LIGHT_HEIGHT:
        return AUTO_TOP if AUTO_TOP in qs else (qs[0] if qs else None)
    if info["codec"] in LIGHT_CODECS and info["bitrate"] <= LIGHT_BITRATE:
        return None
    return 720 if 720 in qs else (qs[0] if qs else None)


def status(p: Path) -> dict:
    info = probe(p)
    ident = _ident(p)
    rev = copy_rev(info)
    qualities = []
    for q in offered(info):
        key = _copy_key(ident, q, info)
        try:
            size = (cache_dir() / f"{key}.mp4").stat().st_size
        except OSError:
            size = None
        if size is not None:
            # its real bitrate: the player compares it with the connection's speed
            rate = int(size * 8 / info["duration"]) if info["duration"] else 0
            qualities.append({"q": q, "state": "ready", "progress": 1.0, "rev": rev, "bitrate": rate})
            continue
        with _lock:
            job = dict(_jobs.get(key) or {})
        qualities.append({"q": q, "state": job.get("state", "none"), "progress": round(job.get("progress", 0.0), 3),
                          "rev": rev, **({"error": job["error"]} if job.get("error") else {})})
    return {**info, "qualities": qualities, "auto": auto_quality(info)}


def prepare(p: Path, q: int) -> dict:
    """Queue the copy at height `q` (no-op when it exists or is already queued)."""
    info = probe(p)
    if q not in offered(info):
        raise VideoError(f"no {q}p copy for a {short_side(info)}p video")
    if not shutil.which("ffmpeg"):
        raise VideoError("ffmpeg is not installed")
    key = _copy_key(_ident(p), q, info)
    dest = cache_dir() / f"{key}.mp4"
    with _lock:
        if not dest.exists() and _jobs.get(key, {}).get("state") not in ("queued", "running"):
            if sum(j.get("state") == "queued" for j in _jobs.values()) >= MAX_QUEUED:
                raise VideoError("Too many video copies are waiting - try again in a moment")
            _jobs[key] = {"state": "queued", "progress": 0.0}
            _pool.submit(_encode, p, q, dest, key, info["duration"], info.get("bitrate") or 0, short_side(info),
                         info.get("audio_bitrate") or 0)
    return status(p)


def _rate_cap(q: int, src_bps: int, src_short: int, audio_bps: int = 0) -> tuple[str, str]:
    """-maxrate and -bufsize of the copy at `q`: never above the source's video bitrate (`src_bps` counts the sound
    too, -maxrate only the picture) scaled by area (a copy heavier than its original saves nothing, and Auto stepping
    down after a stall would skip it), at least 300 kbit/s - or half the source's video bitrate when that is lower."""
    if src_bps <= 0 or src_short <= 0:
        return MAXRATE[q], BUFSIZE[q]
    video = src_bps - audio_bps if 0 < audio_bps < src_bps else src_bps
    top = int(float(MAXRATE[q].rstrip("kM")) * (1e6 if MAXRATE[q].endswith("M") else 1e3))
    k = max(1, max(min(300_000, video // 2), min(top, int(video * (q / src_short) ** 2))) // 1000)
    return (MAXRATE[q], BUFSIZE[q]) if k * 1000 >= top else (f"{k}k", f"{2 * k}k")


def encode_args(src: Path, q: int, part: Path, src_bps: int = 0, src_short: int = 0, audio_bps: int = 0) -> list[str]:
    """The ffmpeg command making the copy whose short side is `q` into `part` (ffmpeg rotates the frames first, so
    `iw` / `ih` are as shown). `src_bps` / `src_short` / `audio_bps`: the source's bitrate, short side and sound
    bitrate (0 = unknown): the sound is never given more than it had."""
    maxrate, bufsize = _rate_cap(q, src_bps, src_short, audio_bps)
    abr = f"{max(16, min(128, audio_bps // 1000))}k" if audio_bps > 0 else "128k"
    nice = shutil.which("nice")
    return [*([nice, "-n", "10"] if nice else []), shutil.which("ffmpeg") or "ffmpeg", "-v", "error", "-y",
            "-protocol_whitelist", "file", "-format_whitelist", VIDEO_FORMATS, "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", f"scale='if(gt(iw,ih),-2,{q})':'if(gt(iw,ih),{q},-2)'", "-c:v", "libx264", "-preset", ENCODE_PRESET,
            "-crf", ENCODE_CRF, "-maxrate", maxrate, "-bufsize", bufsize, "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", abr, "-ac", "2", "-movflags", "+faststart", "-threads", "2",
            "-progress", "pipe:1", "-nostats", str(part)]


def _kill(proc: subprocess.Popen) -> None:
    """Kill ffmpeg's whole group (nice + ffmpeg, started in a session of their own) and reap it."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        pass


def _encode(src: Path, q: int, dest: Path, key: str, duration: float, src_bps: int = 0, src_short: int = 0,
            audio_bps: int = 0) -> None:
    with _lock:
        _jobs[key] = {"state": "running", "progress": 0.0}
    part = dest.with_suffix(".part.mp4")
    cmd = encode_args(src, q, part, src_bps, src_short, audio_bps)
    err = ""
    # stderr to a file, not a pipe: a broken source can print more than a pipe holds while we read stdout, and
    # ffmpeg would then wait for us forever (the one encode slot taken for hours)
    errf = tempfile.TemporaryFile(mode="w+")
    proc: subprocess.Popen | None = None
    timer: threading.Timer | None = None
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=errf, text=True,
                                start_new_session=True)
        # the deadline runs from the start: a hung ffmpeg that keeps stdout open would block the loop below
        timer = threading.Timer(ENCODE_TIMEOUT_S, _kill, (proc,))
        timer.daemon = True
        timer.start()
        assert proc.stdout is not None
        for line in proc.stdout:                       # out_time_us=12345678 every ~0.5 s
            if line.startswith("out_time_us=") and duration > 0:
                try:
                    done = int(line.split("=", 1)[1]) / 1e6 / duration
                except ValueError:
                    continue
                with _lock:
                    _jobs[key]["progress"] = max(0.0, min(0.99, done))
        proc.wait(timeout=ENCODE_TIMEOUT_S)
        errf.seek(0)
        err = errf.read()[-300:]
        if proc.returncode == -signal.SIGKILL:
            err = f"ffmpeg took longer than {ENCODE_TIMEOUT_S} s"
        if proc.returncode == 0 and part.exists() and part.stat().st_size > 0:
            if part.stat().st_size >= src.stat().st_size:
                # a copy as heavy as its original saves nothing: the player keeps the original (state error)
                raise VideoError("the copy is not lighter than the original")
            part.replace(dest)
            dest.chmod(0o600)
            with _lock:
                _jobs.pop(key, None)
            _trim_cache()
            return
    except Exception as e:                               # noqa: BLE001 - reported on the job
        err = str(e)
    finally:
        if timer is not None:
            timer.cancel()
        if proc is not None and proc.poll() is None:     # never leave it holding the encode slot's CPU
            _kill(proc)
        errf.close()
    part.unlink(missing_ok=True)
    log.warning("video copy %sp of %s failed: %s", q, src, err.strip())
    with _lock:
        _jobs[key] = {"state": "error", "progress": 0.0, "error": err.strip() or "ffmpeg failed"}


def _trim_cache() -> None:
    with _lock:
        running = {k for k, j in _jobs.items() if j.get("state") == "running"}
    for f in cache_dir().glob("*.part.mp4"):             # left by a restart in the middle of an encode
        try:
            if f.name[:-len(".part.mp4")] not in running and time.time() - f.stat().st_mtime > PART_STALE_S:
                f.unlink(missing_ok=True)
        except OSError:
            pass
    files = []
    for f in cache_dir().glob("*.mp4"):
        if f.name.endswith(".part.mp4"):
            continue
        try:
            files.append((f.stat(), f))
        except OSError:
            pass
    files.sort(key=lambda x: x[0].st_atime)              # GET /video/stream sets the atime (only): least recently played first
    total = sum(st.st_size for st, _ in files)
    recent = time.time() - COPY_KEEP_S
    for st, f in files:
        if total <= VIDEO_CACHE_MAX:
            break
        if st.st_atime > recent:                         # may be playing right now: over the cap for a while instead
            continue
        total -= st.st_size
        f.unlink(missing_ok=True)
