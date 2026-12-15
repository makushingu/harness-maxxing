from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from maxxing import config, gitview, videos


@pytest.fixture
def tree(mx):
    root = mx["files"]
    (root / "docs").mkdir()
    (root / "docs" / "a.md").write_text("# Title\n")
    (root / "b.txt").write_text("hello world")
    (root / "bin.dat").write_bytes(b"\x00\x01\x02" * 100)
    return root


def test_list_and_read(client, tree):
    r = client.get("/api/files/list", params={"path": str(tree)}).json()
    assert r["root"] == str(tree) and r["parent"] is None
    assert [e["name"] for e in r["entries"]] == ["docs", "b.txt", "bin.dat"]
    assert r["entries"][0]["type"] == "dir"
    sub = client.get("/api/files/list", params={"path": str(tree / "docs")}).json()
    assert sub["parent"] == str(tree)
    assert client.get("/api/files/list").json()["path"] == str(tree)       # default = root
    f = client.get("/api/files/read", params={"path": str(tree / "b.txt")}).json()
    assert f["content"] == "hello world" and f["size"] == 11 and f["editable"] is True
    assert client.get("/api/files/read", params={"path": str(tree / "bin.dat")}).status_code == 415
    big = tree / "big.txt"
    big.write_text("x" * (2 * 1024 * 1024 + 1))
    assert client.get("/api/files/read", params={"path": str(big)}).status_code == 413


def test_path_escape_forbidden(client, tree, mx):
    outside = mx["tmp"] / "secret.txt"
    outside.write_text("nope")
    for p in (str(outside), str(tree / ".." / "secret.txt"), "/etc/passwd"):
        assert client.get("/api/files/read", params={"path": p}).status_code == 403
    os.symlink(outside, tree / "link.txt")
    assert client.get("/api/files/read", params={"path": str(tree / "link.txt")}).status_code == 403
    assert client.get("/api/files/read", params={"path": "relative.txt"}).status_code == 400
    assert client.post("/api/files/move", json={"from": str(tree / "b.txt"),
                                                "to": str(outside.with_name("x.txt"))}).status_code == 403


def test_write_conflict(client, tree):
    p = str(tree / "b.txt")
    m = client.get("/api/files/read", params={"path": p}).json()["mtime"]
    r = client.put("/api/files/write", json={"path": p, "content": "v2", "expected_mtime": m})
    assert r.status_code == 200 and r.json()["ok"]
    r2 = client.put("/api/files/write", json={"path": p, "content": "v3", "expected_mtime": m - 10})
    assert r2.status_code == 409 and r2.json()["error"] == "conflict"
    assert (tree / "b.txt").read_text() == "v2"
    assert client.put("/api/files/write", json={"path": str(tree / "new.md"), "content": "n"}).status_code == 200


def test_a_create_only_write_never_replaces_a_file(client, tree):
    # "Keep my version as a copy" picked a free name from a cached list, then replaced a file made there meanwhile.
    p = str(tree / "b (mine).txt")
    assert client.put("/api/files/write", json={"path": p, "content": "mine", "create_only": True}).status_code == 200
    r = client.put("/api/files/write", json={"path": p, "content": "again", "create_only": True})
    assert r.status_code == 409 and r.json()["error"] == "exists"
    assert (tree / "b (mine).txt").read_text() == "mine"
    assert [f.name for f in tree.iterdir() if f.name.startswith(".mx-")] == []


def test_mkdir_move_delete(client, tree, mx):
    assert client.post("/api/files/mkdir", json={"path": str(tree / "x" / "y")}).json() == {"ok": True}
    assert client.post("/api/files/mkdir", json={"path": str(tree / "x")}).status_code == 409
    r = client.post("/api/files/move", json={"from": str(tree / "b.txt"), "to": str(tree / "x" / "c.txt")})
    assert r.json() == {"ok": True} and (tree / "x" / "c.txt").exists()
    assert client.post("/api/files/move", json={"from": str(tree / "x"),
                                                "to": str(tree / "x" / "y" / "z")}).status_code == 400
    assert client.post("/api/files/delete", json={"path": str(tree / "x")}).json() == {"ok": True}
    assert not (tree / "x").exists()
    trash = mx["state"] / "trash"
    sidecars = [p for p in trash.iterdir() if p.suffix == ".json"]
    assert sidecars and str(tree / "x") in sidecars[0].read_text()
    assert client.post("/api/files/delete", json={"path": str(tree)}).status_code == 403


def test_raw_and_range(client, tree):
    p = str(tree / "b.txt")
    r = client.get("/api/files/raw", params={"path": p})
    assert r.content == b"hello world" and "inline" in r.headers.get("content-disposition", "inline")
    r = client.get("/api/files/raw", params={"path": p}, headers={"Range": "bytes=0-4"})
    assert r.status_code == 206 and r.content == b"hello"
    r = client.get("/api/files/raw", params={"path": p, "download": 1})
    assert "attachment" in r.headers["content-disposition"]


def test_upload_and_search(client, tree, mx, topic):
    r = client.post("/api/files/upload", params={"dir": str(tree / "docs")},
                    files=[("file", ("up.txt", b"data", "text/plain"))])
    assert r.json()["files"][0]["path"] == str(tree / "docs" / "up.txt")
    hits = client.get("/api/files/search", params={"q": "blog"}).json()
    assert any(h["path"] == str(mx["ws"] / topic) and h["type"] == "dir" for h in hits)
    assert client.get("/api/files/search", params={"q": "memory.md"}).json()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_thumbnail(client, tree):
    img = tree / "pic.png"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=640x480", "-frames:v", "1",
                    str(img)], check=True)
    r = client.get("/api/files/thumb", params={"path": str(img), "w": 100})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content[:4] == b"RIFF"
    assert client.get("/api/files/thumb", params={"path": str(img), "w": 100}).content == r.content  # cached
    assert client.get("/api/files/thumb", params={"path": str(tree / "b.txt")}).status_code == 415
    # without a version the browser revalidates (a file rewritten under the same name), with one it keeps it
    assert r.headers["cache-control"] == "private, no-cache" and r.headers.get("etag")
    v = client.get("/api/files/thumb", params={"path": str(img), "w": 100, "v": "1"})
    assert "immutable" in v.headers["cache-control"]



@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_thumbnail_with_a_height_is_not_stretched_in_a_box_of_fixed_height(client, tree):
    img = tree / "wide.png"                                  # a wide screenshot shown in a square of the thread
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=2400x1000", "-frames:v", "1",
                    str(img)], check=True)

    def size(**q):
        r = client.get("/api/files/thumb", params={"path": str(img), **q})
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", "-"],
                             input=r.content, capture_output=True, check=True).stdout.decode().strip()
        return tuple(int(x) for x in out.split(","))

    assert size(w=160) == (160, 66)                          # by width only (unchanged)
    assert size(w=160, h=320) == (768, 320)                  # high enough to fill the box
    assert size(w=4096, h=320) == (2400, 1000)               # never bigger than the picture


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_thumbnail_of_an_animated_png(client, tree):
    img = tree / "anim.png"                                  # APNG: ffmpeg's apng demuxer, not png_pipe
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=4:d=1", "-plays", "0",
                    "-f", "apng", str(img)], check=True)
    r = client.get("/api/files/thumb", params={"path": str(img), "w": 100})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content[:4] == b"RIFF"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_thumb_does_not_render_a_file_outside_the_root_through_ffconcat(client, mx):
    """A .png holding an ffconcat script + a link next to it: ffmpeg must not open the link target (outside the root),
    nor draw a text file as a picture (tty demuxer). Same for a video probed by ffprobe."""
    outside = mx["tmp"] / "outside"
    outside.mkdir()
    secret = outside / "secret.txt"
    secret.write_text(("GITHUB_TOKEN=ghp_SECRET123 " * 3 + "\n") * 40)
    files = mx["files"]
    os.symlink(secret, files / "l.txt")
    (files / "note.png").write_text("ffconcat version 1.0\nfile l.txt\n")
    assert client.get("/api/files/raw", params={"path": str(files / "l.txt")}).status_code == 403
    r = client.get("/api/files/thumb", params={"path": str(files / "note.png"), "w": 640})
    assert not (r.status_code == 200 and r.headers["content-type"] == "image/webp" and r.content), "outside file drawn"
    clip = outside / "clip.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x48:d=1", str(clip)], check=True)
    os.symlink(clip, files / "l.mp4")
    (files / "fake.mp4").write_text("ffconcat version 1.0\nfile l.mp4\n")
    try:
        info = videos.probe(files / "fake.mp4")
    except videos.VideoError:
        info = {}
    assert not info.get("width"), info


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_thumb_of_a_name_with_percent_d_is_that_file_not_a_sequence(client, mx):
    """image2 reads "a%d.png" as a pattern: it opened a1.png, a link to an image outside the root."""
    from maxxing.api import files as F
    outside = mx["tmp"] / "outside-img"
    outside.mkdir()
    secret = outside / "secret.png"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1",
                    str(secret)], check=True)
    root = mx["files"]
    asked = root / "a%d.png"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=blue:s=64x64", "-frames:v", "1",
                    "-update", "1", str(asked)], check=True)
    assert asked.exists()
    os.symlink(secret, root / "a1.png")
    out = mx["tmp"] / "t.webp"
    assert F._ffmpeg_thumb(asked, out, 64, False)
    px = subprocess.run(["ffmpeg", "-v", "error", "-i", str(out), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt",
                         "rgb24", "-"], capture_output=True, check=True).stdout
    r, g, b = px[0], px[1], px[2]
    assert b > 200 and r < 50, (r, g, b)                     # blue: the requested file, not the red one outside


def test_stat_gives_current_mtimes(client, tree, mx):
    f = tree / "pic.png"
    f.write_bytes(b"x")
    os.utime(f, (1000, 1000))
    paths = [str(f), str(tree / "nope.png"), "/etc/passwd", "relative"]
    r = client.post("/api/files/stat", json={"paths": paths})
    assert r.status_code == 200
    assert r.json()["mtimes"] == {str(f): 1000.0, str(tree / "nope.png"): None, "/etc/passwd": None, "relative": None}
    assert client.post("/api/files/stat", json={"paths": ["/x"] * 501}).status_code == 422


def test_raw_html_is_sandboxed(client, mx):
    f = mx["files"] / "evil.html"
    f.write_text("<script>alert(1)</script>")
    r = client.get("/api/files/raw", params={"path": str(f)})
    assert r.status_code == 200
    assert "sandbox" in r.headers.get("content-security-policy", "")
    assert r.headers.get("x-content-type-options") == "nosniff"


def _fake_ffmpeg(tmp, body: str):
    d = tmp / "bin"
    d.mkdir(exist_ok=True)
    f = d / "ffmpeg"
    f.write_text("#!/bin/sh\nfor a; do out=\"$a\"; done\n" + body)    # writes to its last argument
    f.chmod(0o755)
    return d


def test_thumb_timeout_does_not_keep_a_corrupt_thumbnail(client, mx, monkeypatch):
    from maxxing.api import files as F
    bindir = _fake_ffmpeg(mx["tmp"], "printf 'RIFF\\0\\0\\0\\0WEBPpartial' > \"$out\"\nsleep 30\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    monkeypatch.setattr(F, "THUMB_TIMEOUT_S", 1)
    img = mx["files"] / "big.jpg"
    img.write_bytes(b"\xff\xd8" + b"0" * 1000)
    client.get("/api/files/thumb", params={"path": str(img), "w": 320})           # ffmpeg killed mid-write
    _fake_ffmpeg(mx["tmp"], "printf 'RIFF\\0\\0\\0\\0WEBPgood-full-image' > \"$out\"\n")
    r = client.get("/api/files/thumb", params={"path": str(img), "w": 320})
    assert b"good" in r.content, r.content


def test_thumb_concurrent_requests_never_serve_a_half_written_file(client, mx, monkeypatch):
    import threading
    import time
    bindir = _fake_ffmpeg(mx["tmp"], "printf 'RIFF' > \"$out\"\nsleep 1\nprintf 'WEBP-rest-of-image' >> \"$out\"\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    img = mx["files"] / "photo.jpg"
    img.write_bytes(b"\xff\xd8" + b"0" * 1000)
    out = {}

    def first():
        out["a"] = client.get("/api/files/thumb", params={"path": str(img), "w": 320}).content

    t = threading.Thread(target=first)
    t.start()
    time.sleep(0.4)                                          # the first encoder is mid-write
    out["b"] = client.get("/api/files/thumb", params={"path": str(img), "w": 320}).content
    t.join()
    assert out == {"a": b"RIFFWEBP-rest-of-image", "b": b"RIFFWEBP-rest-of-image"}, out
    assert [f.name for f in (mx["state"] / "thumbs").glob("*.part.webp")] == []


def test_thumb_and_preview_requests_for_the_same_image_share_one_render(client, mx, monkeypatch):
    """Two requests for the same file and width (a grid and the viewer's prefetch) run ffmpeg once, niced, in the
    thumbnail pool (a preview no longer takes one of the shared worker threads)."""
    import threading
    from maxxing.api import files as F
    runs = mx["tmp"] / "runs"
    bindir = _fake_ffmpeg(mx["tmp"], f"echo run >> {runs}\nsleep 1\nprintf 'RIFFWEBP-image' > \"$out\"\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    seen = []
    real = F._thumb
    monkeypatch.setattr(F, "_thumb", lambda p, w, h=0: (seen.append(threading.current_thread().name), real(p, w, h))[1])
    img = mx["files"] / "photo.jpg"
    img.write_bytes(b"\xff\xd8" + b"0" * (F.PREVIEW_MIN_BYTES + 10))
    out = {}

    def get(name, url, w):
        out[name] = client.get(url, params={"path": str(img), "w": w}).content

    ts = [threading.Thread(target=get, args=("a", "/api/files/thumb", 2000)),
          threading.Thread(target=get, args=("b", "/api/files/preview", 2048))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert out == {"a": b"RIFFWEBP-image", "b": b"RIFFWEBP-image"}, out
    assert runs.read_text() == "run\n"
    assert seen and all(n.startswith("mx-thumb") for n in seen), seen
    assert F._thumb_jobs == {}
    assert F._nice()[1:] == ["-n", "10"] or not shutil.which("nice")


def test_a_file_rewritten_during_its_render_gets_its_own_render(client, mx, monkeypatch):
    """A thumbnail asked while the file is still being written, then again once it is done: the second request
    renders the new version instead of sharing the first render (a video still being written would fail it)."""
    import threading
    import time
    runs = mx["tmp"] / "runs"
    bindir = _fake_ffmpeg(mx["tmp"], f"echo run >> {runs}\nsleep 1\nprintf 'RIFFWEBP-image' > \"$out\"\n")
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")
    img = mx["files"] / "render.png"
    img.write_bytes(b"\x89PNG-partial")
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("a", client.get("/api/files/thumb", params={"path": str(img), "w": 320})))
    t.start()
    time.sleep(0.3)
    img.write_bytes(b"\x89PNG-done")
    os.utime(img, ns=(time.time_ns() + 10**9, time.time_ns() + 10**9))
    out["b"] = client.get("/api/files/thumb", params={"path": str(img), "w": 320})
    t.join()
    assert out["a"].status_code == out["b"].status_code == 200
    assert runs.read_text() == "run\nrun\n"


def test_list_and_search_survive_a_non_utf8_name(client, mx):
    (mx["files"] / "ok.txt").write_text("x")
    open(os.fsencode(str(mx["files"])) + b"/caf\xe9.txt", "wb").close()      # Latin-1 name (zip, SMB copy)
    open(os.fsencode(str(mx["ws"])) + b"/rapport-\xe9t\xe9.txt", "wb").close()
    r = client.get("/api/files/list", params={"path": str(mx["files"])})
    assert r.status_code == 200, r.status_code
    assert {e["name"] for e in r.json()["entries"]} >= {"ok.txt", "caf\ufffd.txt"}
    r = client.get("/api/files/search", params={"q": "rapport"})
    assert r.status_code == 200, r.status_code
    assert [e["name"] for e in r.json()] == ["rapport-\ufffdt\ufffd.txt"]


def test_write_file_with_a_long_name(client, mx):
    p = mx["files"] / ("b" * 240 + ".md")                    # legal, but too long for a temp file named after it
    p.write_text("old")
    assert client.put("/api/files/write", json={"path": str(p), "content": "new"}).status_code == 200
    assert p.read_text() == "new" and [x.name for x in mx["files"].iterdir()] == [p.name]


def test_a_lone_surrogate_in_a_path_is_a_400_not_a_500(client, tree):
    bad = str(tree / "\ud800")                                     # JSON may carry one; it encodes to no bytes
    for url, body in (("/api/files/zip", {"paths": [bad]}), ("/api/files/mkdir", {"path": bad})):
        r = client.post(url, content=json.dumps(body), headers={"content-type": "application/json"})
        assert r.status_code == 400 and r.json()["error"] == "bad_path"


def test_names_over_255_bytes_are_refused_not_500(client, tree):
    long = "é" * 130                                                # 260 bytes
    assert client.post("/api/files/mkdir", json={"path": str(tree / long)}).status_code == 400
    assert client.put("/api/files/write", json={"path": str(tree / long), "content": "x"}).status_code == 400
    (tree / "a.md").write_text("a")
    r = client.post("/api/files/move", json={"from": str(tree / "a.md"), "to": str(tree / long)})
    assert r.status_code == 400 and (tree / "a.md").exists()


def test_tar_listing_with_a_latin1_name(client, tree):
    import io
    import tarfile
    p = tree / "old.tar"
    with tarfile.open(p, "w", format=tarfile.GNU_FORMAT, encoding="latin-1") as tf:
        info = tarfile.TarInfo("caf\xe9.txt")
        info.size = 2
        tf.addfile(info, io.BytesIO(b"hi"))
    r = client.get("/api/files/archive", params={"path": str(p)})
    assert r.status_code == 200
    assert [e["name"] for e in r.json()["entries"]] == ["caf�.txt"]


def test_write_with_a_lone_surrogate_is_a_400(client, tree):
    p = tree / "s.md"
    p.write_text("before")
    r = client.put("/api/files/write", content='{"path": "%s", "content": "a\\ud800b"}' % p,
                   headers={"content-type": "application/json"})
    assert r.status_code == 400 and "bad_content" in r.text
    assert p.read_text() == "before" and not [x for x in tree.iterdir() if x.name.startswith(".mx-")]


def test_a_broken_video_or_pdf_is_not_rendered_again_at_every_display(client, mx, monkeypatch):
    """No thumbnail was kept for a file ffmpeg/pdftoppm cannot read: 2 ffmpeg per broken video at every display."""
    from maxxing.api import files as F
    runs = []
    real = subprocess.run
    monkeypatch.setattr(F.subprocess, "run", lambda cmd, *a, **k: (runs.append(cmd), real(cmd, *a, **k))[1])
    monkeypatch.setattr(F, "_thumb_failed", {})
    bad = mx["files"] / "bad.mp4"
    bad.write_bytes(os.urandom(3000))
    for _ in range(3):
        assert client.get("/api/files/thumb", params={"path": str(bad), "w": 320}).status_code == 415
    assert len(runs) == 2                                    # one try (with then without -ss 1)
    bad.write_bytes(os.urandom(3000) + b"x")                 # another version of the file: tried again
    client.get("/api/files/thumb", params={"path": str(bad), "w": 320})
    assert len(runs) == 4


def test_thumb_of_an_avif_with_a_percent_in_its_name(client, mx):
    """A "%" forced image2, which cannot read AVIF/HEIC: the original came back (a broken image for a HEIC)."""
    plain = mx["files"] / "plain.avif"
    r = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=red:s=64x64", "-frames:v", "1",
                        "-c:v", "libaom-av1", "-still-picture", "1", str(plain)], capture_output=True)
    if r.returncode:
        pytest.skip("ffmpeg cannot write AVIF here")
    (mx["files"] / "p%d.avif").write_bytes(plain.read_bytes())
    for name in ("plain.avif", "p%d.avif"):
        r = client.get("/api/files/thumb", params={"path": str(mx["files"] / name), "w": 320})
        assert r.status_code == 200 and r.headers["content-type"] == "image/webp", name


def test_hand_edited_path_settings_of_the_wrong_type_use_the_defaults(client, tree, mx, monkeypatch):
    claude = mx["tmp"] / "claude"
    monkeypatch.setitem(config.DEFAULT_CONFIG, "files_root", str(tree))
    monkeypatch.setitem(config.DEFAULT_CONFIG, "workspace", str(mx["tmp"]))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(claude))
    for key in ("files_root", "workspace", "claude_dir"):
        config.save_config({**config.load_config(), key: 5})
    assert config.files_root() == tree
    assert config.workspace() == mx["tmp"]
    assert config.claude_dir() == claude
    assert gitview._root() == tree
    assert client.get("/api/files/list").json()["root"] == str(tree)


def test_a_script_file_is_served_as_text(client, tree):
    """A .js under the files root, loaded by the UI's own origin, would count as 'self' for its script-src."""
    for name in ("app.js", "mod.mjs"):
        (tree / name).write_text("alert(1)")
        r = client.get("/api/files/raw", params={"path": str(tree / name)})
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/plain")
        assert r.headers["x-content-type-options"] == "nosniff" and r.text == "alert(1)"


def test_two_moves_to_the_same_name_at_once_never_overwrite(mx, monkeypatch):
    """Two POST /move to one destination together: one moves, the other gets the 409, no file is lost."""
    import threading
    import time

    from fastapi import HTTPException

    from maxxing.api import files
    a, b, dst = mx["files"] / "a.txt", mx["files"] / "b.txt", mx["files"] / "c.txt"
    a.write_text("A")
    b.write_text("B")
    real = shutil.move

    def slow(s, d):
        time.sleep(0.3)
        return real(s, d)
    monkeypatch.setattr(files.shutil, "move", slow)
    out: list = []

    def go(src):
        try:
            out.append(files._move(src, dst))
        except HTTPException as e:
            out.append(e.status_code)
    ts = [threading.Thread(target=go, args=(p,)) for p in (a, b)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert sorted(map(str, out)) == ["409", "{'ok': True}"]
    assert sorted(p.name for p in mx["files"].iterdir() if p.suffix == ".txt") in (["a.txt", "c.txt"], ["b.txt", "c.txt"])


def test_two_saves_of_one_version_at_once_give_one_409(mx, monkeypatch):
    """Two tabs save the same opened version together: one wins, the other gets the 409; a stale save never brings
    back a file deleted meanwhile."""
    import threading
    import time

    from fastapi import HTTPException

    from maxxing.api import files
    p = mx["files"] / "note.md"
    p.write_text("v1")
    os.utime(p, (p.stat().st_mtime - 60, p.stat().st_mtime - 60))    # opened a minute ago
    m = p.stat().st_mtime
    real = os.replace

    def slow(s, d):
        time.sleep(0.3)
        return real(s, d)
    out: list = []

    def go(text):
        try:
            out.append(files._write(p, text, m)["ok"])
        except HTTPException as e:
            out.append(e.status_code)
    with monkeypatch.context() as mp:
        mp.setattr(files.os, "replace", slow)
        ts = [threading.Thread(target=go, args=(t,)) for t in ("tab 1", "tab 2")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
    assert sorted(map(str, out)) == ["409", "True"]
    m = p.stat().st_mtime
    p.unlink()
    with pytest.raises(HTTPException) as e:
        files._write(p, "stale", m)
    assert e.value.status_code == 409 and not p.exists()


def test_two_names_shown_the_same_are_a_409_not_a_guess(client, mx):
    """`caf\\xe9.txt` (Latin-1) and a literal `caf\\ufffd.txt` side by side: the path the UI sends back is ambiguous."""
    open(os.fsencode(str(mx["files"])) + b"/caf\xe9.txt", "wb").close()
    (mx["files"] / "caf�.txt").write_text("literal")
    r = client.get("/api/files/read", params={"path": str(mx["files"] / "caf�.txt")})
    assert r.status_code == 409 and r.json()["error"] == "ambiguous"
