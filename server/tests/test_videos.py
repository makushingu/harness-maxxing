from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

import pytest

from maxxing import videos

pytestmark = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="ffmpeg not installed")


@pytest.fixture
def clip(mx):
    p = mx["files"] / "clip.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=960x540:r=25:d=1", "-f", "lavfi",
                    "-i", "sine=d=1", "-c:v", "mpeg4", "-shortest", str(p)], check=True)
    return p


def _wait(client, p, q, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        info = client.get("/api/files/video", params={"path": str(p)}).json()
        st = next(x for x in info["qualities"] if x["q"] == q)
        if st["state"] in ("ready", "error"):
            return st
        time.sleep(0.2)
    raise AssertionError("copy not made in time")


def test_info_prepare_and_stream(client, clip, mx):
    info = client.get("/api/files/video", params={"path": str(clip)}).json()
    assert (info["width"], info["height"], info["codec"]) == (960, 540, "mpeg4")
    assert info["has_audio"] is True and info["rotation"] == 0
    assert [q["q"] for q in info["qualities"]] == [480] and info["qualities"][0]["state"] == "none"
    assert info["auto"] == 480                      # not H.264: Auto plays a copy
    assert client.get("/api/files/video/stream", params={"path": str(clip), "q": 480}).status_code == 404
    r = client.post("/api/files/video/prepare", json={"path": str(clip), "q": 480})
    assert r.status_code == 200 and r.json()["qualities"][0]["state"] in ("queued", "running", "ready")
    assert _wait(client, clip, 480)["state"] == "ready"
    r = client.get("/api/files/video/stream", params={"path": str(clip), "q": 480})
    assert r.status_code == 200 and r.headers["content-type"] == "video/mp4"
    assert videos.probe(videos.variant_path(clip, 480))["codec"] == "h264"
    # fast start: the index (moov) comes before the data (mdat)
    assert r.content.find(b"moov") < r.content.find(b"mdat")
    r = client.get("/api/files/video/stream", params={"path": str(clip), "q": 480}, headers={"Range": "bytes=0-9"})
    assert r.status_code == 206 and len(r.content) == 10
    assert (mx["state"] / "videos").stat().st_mode & 0o077 == 0


def test_a_vertical_video_is_measured_by_its_short_side(client, mx):
    # a 9:16 video (540x960) is "540p": its copies keep the short side, not the height (a 480p copy is 480x854)
    tall = mx["files"] / "tall.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=540x960:r=25:d=1", "-c:v", "mpeg4",
                    str(tall)], check=True)
    info = client.get("/api/files/video", params={"path": str(tall)}).json()
    assert [q["q"] for q in info["qualities"]] == [480] and info["auto"] == 480
    assert client.post("/api/files/video/prepare", json={"path": str(tall), "q": 480}).status_code == 200
    assert _wait(client, tall, 480)["state"] == "ready"
    copy = videos.probe(videos.variant_path(tall, 480))
    assert (copy["width"], copy["height"]) == (480, 854)
    assert videos.variant_path(tall, 480).name.endswith("-480-r2-v.mp4")    # never an old height-scaled copy
    ready = client.get("/api/files/video", params={"path": str(tall)}).json()["qualities"][0]
    assert ready["rev"] == "r2-v" and ready["bitrate"] > 0                    # in the copy's URL / for the player
    # a phone video coded sideways (1920x1080, rotated 90 degrees) is vertical too
    assert videos.copy_rev({"width": 1920, "height": 1080, "rotation": 90}) == "r2-v"
    assert videos.copy_rev({"width": 1920, "height": 1080, "rotation": 0}) == "r2"
    assert videos.auto_quality({"codec": "h264", "width": 1080, "height": 1920, "bitrate": 11_000_000}) == 720


def test_stream_keeps_its_etag_so_range_requests_stay_ranges(client, clip, mx):
    """Playing a copy touches its access time only: the ETag / Last-Modified of the next request are the same, so the
    browser's If-Range request gets its range (206), not the whole file again (200 = the playback restarts)."""
    client.post("/api/files/video/prepare", json={"path": str(clip), "q": 480})
    assert _wait(client, clip, 480)["state"] == "ready"
    f = videos.variant_path(clip, 480)
    import os
    os.utime(f, (time.time() - 7200, f.stat().st_mtime))
    params = {"path": str(clip), "q": 480}
    a = client.get("/api/files/video/stream", params=params, headers={"Range": "bytes=0-99"})
    time.sleep(0.02)
    b = client.get("/api/files/video/stream", params=params, headers={"Range": "bytes=100-199"})
    assert a.status_code == b.status_code == 206
    assert a.headers["etag"] == b.headers["etag"] and a.headers["last-modified"] == b.headers["last-modified"]
    c = client.get("/api/files/video/stream", params=params, headers={"Range": "bytes=200-299", "If-Range": a.headers["etag"]})
    assert c.status_code == 206 and len(c.content) == 100
    assert time.time() - f.stat().st_atime < 60              # still marked as recently played


def test_probe_tells_silent_clips(mx):
    p = mx["files"] / "silent.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=1", "-c:v", "libx264",
                    "-pix_fmt", "yuv420p", str(p)], check=True)
    info = videos.probe(p)
    assert info["has_audio"] is False and info["codec"] == "h264" and 0.5 < info["duration"] < 2


def test_rejects_bad_requests(client, clip, mx):
    assert client.post("/api/files/video/prepare", json={"path": str(clip), "q": 1080}).status_code == 422
    txt = mx["files"] / "a.txt"
    txt.write_text("x")
    assert client.get("/api/files/video", params={"path": str(txt)}).status_code == 415
    assert client.get("/api/files/video", params={"path": str(mx["files"] / "none.mp4")}).status_code == 404
    assert client.get("/api/files/video", params={"path": "/etc/passwd.mp4"}).status_code in (403, 404)


def test_auto_fallback_copy():
    light = {"codec": "h264", "height": 1080, "bitrate": 4_000_000}
    assert videos.auto_quality(light) is None
    assert videos.auto_quality({**light, "height": 1440, "bitrate": 11_000_000}) == 1080    # sharp: 1080p, not 720p
    assert videos.auto_quality({**light, "height": 2160, "codec": "hevc"}) == 1080
    assert videos.auto_quality({**light, "codec": "av1"}) == 720
    assert videos.auto_quality({**light, "bitrate": 9_000_000}) == 720
    assert videos.auto_quality({"codec": "hevc", "height": 360, "bitrate": 1}) is None   # nothing lighter
    assert videos.auto_quality({"codec": "hevc", "height": 600, "bitrate": 1}) == 480


def test_encoder_settings(tmp_path):
    cmd = videos.encode_args(tmp_path / "in.mov", 1080, tmp_path / "out.part.mp4")
    arg = lambda k: cmd[cmd.index(k) + 1]                                                   # noqa: E731
    assert (arg("-preset"), arg("-crf"), arg("-maxrate"), arg("-bufsize")) == ("faster", "20", "8M", "16M")
    cmd = videos.encode_args(tmp_path / "in.mov", 720, tmp_path / "out.part.mp4")
    assert (cmd[cmd.index("-maxrate") + 1], cmd[cmd.index("-bufsize") + 1]) == ("4M", "8M")
    cmd = videos.encode_args(tmp_path / "in.mov", 480, tmp_path / "out.part.mp4")
    assert (cmd[cmd.index("-maxrate") + 1], cmd[cmd.index("-bufsize") + 1]) == ("1500k", "3M")
    assert "-protocol_whitelist" in cmd and cmd[-1].endswith("out.part.mp4")


def test_a_copy_is_never_encoded_heavier_than_its_low_rate_original(tmp_path):
    rates = lambda q, bps, short: (lambda c: (c[c.index("-maxrate") + 1], c[c.index("-bufsize") + 1]))(  # noqa: E731
        videos.encode_args(tmp_path / "in.mov", q, tmp_path / "o.mp4", bps, short))
    assert rates(720, 1_350_000, 1080) == ("600k", "1200k")          # 1080p at 1.35 Mbit/s: 720p under 0.6 Mbit/s
    assert rates(480, 1_350_000, 1080) == ("300k", "600k")           # never under 300 kbit/s
    assert rates(720, 40_000_000, 2160) == ("4M", "8M")              # a heavy source keeps the usual ceiling
    assert rates(720, 0, 1080) == ("4M", "8M")                       # bitrate unknown


def test_a_low_rate_original_gets_lighter_copies_and_its_sound_no_more_than_it_had(tmp_path):
    # a 1080p screen recording at 240 kbit/s, 32 of them sound: the copies were capped at 300k + 128k of sound
    cmd = videos.encode_args(tmp_path / "in.mov", 480, tmp_path / "o.mp4", 240_000, 1080, 32_000)
    arg = lambda k: cmd[cmd.index(k) + 1]                                                   # noqa: E731
    assert (arg("-maxrate"), arg("-bufsize"), arg("-b:a")) == ("104k", "208k", "32k")      # half its 208k of picture
    assert videos.encode_args(tmp_path / "in.mov", 720, tmp_path / "o.mp4", 240_000, 1080, 32_000)[
        cmd.index("-maxrate") + 1] == "104k"
    cmd = videos.encode_args(tmp_path / "in.mov", 480, tmp_path / "o.mp4", 1_350_000, 1080, 320_000)
    assert arg("-b:a") == "128k" and videos.encode_args(tmp_path / "in.mov", 480, tmp_path / "o.mp4")[
        cmd.index("-b:a") + 1] == "128k"                                                  # sound bitrate unknown


def test_a_copy_as_heavy_as_its_original_is_not_kept(tmp_path, monkeypatch, mx):
    src, dest = tmp_path / "in.mp4", tmp_path / "out.mp4"
    src.write_bytes(b"x" * 1000)
    monkeypatch.setattr(videos, "encode_args", lambda src, q, part, *a: ["sh", "-c", f"head -c 1000 /dev/zero > {part}"])
    videos._encode(src, 480, dest, "k-heavy", 1.0)
    job = videos._jobs.pop("k-heavy")
    assert job["state"] == "error" and "lighter" in job["error"]
    assert not dest.exists() and not dest.with_suffix(".part.mp4").exists()
    monkeypatch.setattr(videos, "encode_args", lambda src, q, part, *a: ["sh", "-c", f"head -c 999 /dev/zero > {part}"])
    videos._encode(src, 480, dest, "k-light", 1.0)
    assert "k-light" not in videos._jobs and dest.stat().st_size == 999


def test_a_real_copy_of_a_low_rate_recording_is_lighter_than_it(mx):
    src = mx["files"] / "screen.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=25:d=10", "-f", "lavfi",
                    "-i", "sine=d=10", "-c:v", "libx264", "-preset", "veryfast", "-b:v", "200k", "-c:a", "aac",
                    "-b:a", "32k", "-shortest", str(src)], check=True)
    info = videos.probe(src)
    assert 0 < info["audio_bitrate"] < 64_000
    dest = mx["state"] / "copy480.mp4"
    videos._encode(src, 480, dest, "k-real", info["duration"], info["bitrate"], videos.short_side(info),
                   info["audio_bitrate"])
    assert "k-real" not in videos._jobs, videos._jobs.get("k-real")
    assert dest.stat().st_size < src.stat().st_size


@pytest.mark.parametrize("ext,acodec", [("mkv", "libopus"), ("webm", "libopus")])
def test_a_light_mkv_or_webm_whose_sound_rate_is_unknown_gets_a_lighter_copy(mx, ext, acodec):
    src = mx["files"] / f"talk.{ext}"
    vcodec = ["-c:v", "libx264"] if ext == "mkv" else ["-c:v", "libvpx-vp9", "-deadline", "realtime"]
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=10:d=4", "-f", "lavfi",
                    "-i", "sine=d=4", *vcodec, "-b:v", "60k", "-c:a", acodec, "-b:a", "48k", "-shortest", str(src)],
                   check=True)
    info = videos.probe(src)
    assert 0 < info["audio_bitrate"] <= 128_000 and info["audio_bitrate"] < info["bitrate"]
    dest = mx["state"] / f"copy480-{ext}.mp4"
    videos._encode(src, 480, dest, f"k-{ext}", info["duration"], info["bitrate"], videos.short_side(info),
                   info["audio_bitrate"])
    assert f"k-{ext}" not in videos._jobs, videos._jobs.get(f"k-{ext}")
    assert dest.stat().st_size < src.stat().st_size


def test_the_sound_rate_comes_from_the_stream_its_tag_or_an_estimate():
    assert videos._audio_bps({}, 500_000) == 0
    assert videos._audio_bps({"bit_rate": "48000"}, 500_000) == 48_000
    assert videos._audio_bps({"tags": {"BPS": "64000"}}, 500_000) == 64_000
    assert videos._audio_bps({"bit_rate": "N/A", "tags": {"BPS-eng": "96000"}}, 500_000) == 96_000
    assert videos._audio_bps({"codec_type": "audio"}, 100_000) == 50_000
    assert videos._audio_bps({"codec_type": "audio"}, 4_000_000) == 128_000
    assert videos._audio_bps({"codec_type": "audio"}, 0) == 0


def test_cache_is_trimmed(mx, monkeypatch):
    import os
    d = videos.cache_dir()
    now = time.time()
    for i in range(3):
        f = d / f"k{i}-480.mp4"
        f.write_bytes(b"x" * 100)
        os.utime(f, (now - 7200 + i, now - 7200))           # played 2 h ago, oldest first
    monkeypatch.setattr(videos, "VIDEO_CACHE_MAX", 250)
    videos._trim_cache()
    assert sorted(f.name for f in d.glob("*.mp4")) == ["k1-480.mp4", "k2-480.mp4"]


def test_cache_keeps_copies_played_recently(mx, monkeypatch):
    import os
    d = videos.cache_dir()
    now = time.time()
    old, playing = d / "old-480.mp4", d / "playing-480.mp4"
    for f in (old, playing):
        f.write_bytes(b"x" * 100)
    os.utime(old, (now - 7200, now - 7200))
    os.utime(playing, (now - 60, now - 7200))               # played a minute ago (maybe still playing)
    monkeypatch.setattr(videos, "VIDEO_CACHE_MAX", 50)
    videos._trim_cache()
    assert not old.exists() and playing.exists()             # over the cap for a while rather than cut a playback


def test_stale_part_files_are_cleaned(mx, monkeypatch):
    import os
    d = videos.cache_dir()
    old = time.time() - 7 * 86400
    stale, live, fresh = (d / f"{k}-720.part.mp4" for k in ("dead", "busy", "new"))
    for f in (stale, live, fresh):
        f.write_bytes(b"x" * 100)
    for f in (stale, live):
        os.utime(f, (old, old))
    monkeypatch.setitem(videos._jobs, "busy-720", {"state": "running", "progress": 0.5})
    videos._trim_cache()
    assert not stale.exists() and live.exists() and fresh.exists()   # a restart left it; still encoding; just started


@pytest.mark.parametrize("body", ["sleep 60", "exec 1>&-; sleep 60"])   # stdout open, then closed
def test_a_hung_ffmpeg_is_killed_at_the_deadline(tmp_path, monkeypatch, body):
    pidf = tmp_path / "pid"
    monkeypatch.setattr(videos, "ENCODE_TIMEOUT_S", 1)
    monkeypatch.setattr(videos, "encode_args", lambda *a: ["sh", "-c", f"echo $$ > {pidf}; {body}"])
    src, dest = tmp_path / "in.mp4", tmp_path / "out.mp4"
    t = threading.Thread(target=videos._encode, args=(src, 480, dest, "k-hung", 10.0), daemon=True)
    start = time.monotonic()
    t.start()
    t.join(8)
    assert not t.is_alive() and time.monotonic() - start < 8
    assert videos._jobs.pop("k-hung")["state"] == "error"
    pid = int(pidf.read_text())
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert not dest.with_suffix(".part.mp4").exists()


def test_an_unreadable_video_is_probed_once_and_simultaneous_probes_share_one(tmp_path, monkeypatch):
    """probe() kept only successes: ffprobe ran at every opening of a broken video, and once per simultaneous caller."""
    import threading
    import time
    from maxxing import videos
    runs = []
    real = videos.subprocess.run

    def run(cmd, *a, **k):
        if "ffprobe" in str(cmd[0]):
            runs.append(cmd[-1])
            time.sleep(0.2)
        return real(cmd, *a, **k)
    monkeypatch.setattr(videos.subprocess, "run", run)
    monkeypatch.setattr(videos, "_probes", videos.OrderedDict())
    bad = tmp_path / "bad.mp4"
    bad.write_bytes(os.urandom(3000))
    for _ in range(5):
        with pytest.raises(videos.VideoError):
            videos.probe(bad)
    assert runs == [str(bad)]
    other = tmp_path / "other.mp4"
    other.write_bytes(os.urandom(2000))
    ts = [threading.Thread(target=lambda: pytest.raises(videos.VideoError, videos.probe, other)) for _ in range(8)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert runs.count(str(other)) == 1


def test_a_missing_ffprobe_is_not_remembered_and_an_audio_cover_is_no_video(mx, monkeypatch):
    import shutil
    d = mx["ws"]
    clip = d / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=1", "-c:v", "mpeg4",
                    str(clip)], check=True)
    real = shutil.which
    monkeypatch.setattr(videos.shutil, "which", lambda n: None)
    with pytest.raises(videos.VideoError):
        videos.probe(clip)
    monkeypatch.setattr(videos.shutil, "which", real)             # ffmpeg installed since: no restart needed
    assert videos.probe(clip)["height"] == 240
    cover, song = d / "cover.png", d / "song.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=640x640:d=1", "-frames:v", "1",
                    str(cover)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=1", "-i", str(cover), "-map", "0", "-map",
                    "1", "-c:a", "aac", "-c:v", "mjpeg", "-disposition:v:0", "attached_pic", str(song)], check=True)
    with pytest.raises(videos.VideoError):
        videos.probe(song)


def test_a_probe_that_times_out_is_not_run_again_by_every_caller(tmp_path, monkeypatch):
    import subprocess
    from maxxing import videos
    runs = []

    def run(cmd, *a, **k):
        runs.append(cmd[-1])
        raise subprocess.TimeoutExpired(cmd, videos.PROBE_TIMEOUT_S)
    monkeypatch.setattr(videos.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(videos.subprocess, "run", run)
    monkeypatch.setattr(videos, "_probes", videos.OrderedDict())
    monkeypatch.setattr(videos, "_probing", {})
    slow = tmp_path / "slow.mp4"
    slow.write_bytes(b"x" * 100)
    for _ in range(5):
        with pytest.raises(videos.VideoError, match="too long"):
            videos.probe(slow)
    assert runs == [str(slow)] and videos._probing == {}
    monkeypatch.setattr(videos, "SLOW_PROBE_KEEP_S", -1)        # tried again later
    with pytest.raises(videos.VideoError):
        videos.probe(slow)
    assert len(runs) == 2 and videos._probing == {}


def test_probes_are_bounded_and_the_cache_keeps_the_recent_ones(tmp_path, monkeypatch):
    import threading
    import time
    from maxxing import videos
    running, peak, lock = [0], [0], threading.Lock()

    def slow(p):
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.1)
        with lock:
            running[0] -= 1
        return {"height": 1, "name": p.name}
    monkeypatch.setattr(videos, "_probe", slow)
    monkeypatch.setattr(videos, "_probes", videos.OrderedDict())
    monkeypatch.setattr(videos, "PROBES_MAX", 5)
    files = []
    for i in range(8):
        f = tmp_path / f"v{i}.mp4"
        f.write_bytes(b"v" * (i + 1))
        files.append(f)
    ts = [threading.Thread(target=videos.probe, args=(f,)) for f in files]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert peak[0] <= 2 and len(videos._probes) == 5
    videos._probes.clear()                                      # the threads end in any order: set the order here
    for f in files[-5:]:
        videos.probe(f)
    videos.probe(files[-5])                                     # used again: kept when a new one comes
    monkeypatch.setattr(videos, "_probe", lambda p: {"height": 1})
    (tmp_path / "new.mp4").write_bytes(b"n")
    videos.probe(tmp_path / "new.mp4")
    assert videos._ident(files[-5]) in videos._probes and videos._ident(files[-4]) not in videos._probes
