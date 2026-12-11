"""Settings -> Community: the catalogue of the website, a listing checked and installed at its reviewed commit."""
import io
import json
import zipfile

import pytest

from maxxing import community, extensions, themes

SHA = "a" * 40
MANIFEST = json.dumps({"id": "demo", "name": "Demo", "version": "1.0", "type": "page", "api": 1})


def _site(monkeypatch, files, items=None, path=""):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, text in files.items():
            z.writestr(f"repo-{SHA}/{name}", text)
    items = items if items is not None else [
        {"slug": "demo-page", "type": "page", "title": "Demo", "description": "d", "repo": "someone/repo", "path": path,
         "sha": SHA, "server_code": False, "stars": 3, "author": {"login": "someone"}, "banner": "/community/img/1/a.webp"}]
    asked = []

    def get(url, cap):
        asked.append(url)
        return json.dumps({"ok": True, "items": items}).encode() if url.endswith("/api/items") else buf.getvalue()
    monkeypatch.setattr(community, "_get", get)
    community._cache.update(at=0.0, items=[])
    return asked


def test_the_catalogue_keeps_only_listings_it_can_download(mx, monkeypatch):
    bad = [{"slug": "x", "type": "page", "repo": "a/b", "sha": "main"},
           {"slug": "y", "type": "page", "repo": "a/b", "sha": SHA, "path": "../up"},
           {"slug": "z", "type": "robot", "repo": "a/b", "sha": SHA}, "junk",
           {"slug": "ok", "type": "theme", "repo": "a/b", "sha": SHA, "banner": "https://evil.example/x.png"}]
    asked = _site(monkeypatch, {}, bad)
    items = community.catalogue()
    assert [(i["slug"], i["tab"], i["banner"]) for i in items] == [("ok", "theme", "")]
    community.catalogue()
    assert len(asked) == 1                                    # kept a minute
    community.catalogue(fresh=True)
    assert len(asked) == 2


def test_a_listing_is_checked_then_installed_at_its_reviewed_commit(mx, monkeypatch):
    asked = _site(monkeypatch, {"ext/manifest.json": MANIFEST, "ext/page.js": "export default {}\n", "README.md": "x"},
                  path="ext")
    r = community.check_listing("demo-page")
    assert (r["kind"], r["id"], r["listing"]["tab"]) == ("extension", "demo", "extension")
    assert asked[-1] == f"https://codeload.github.com/someone/repo/zip/{SHA}"
    assert not (extensions.root() / "demo").exists()          # a check installs nothing
    with pytest.raises(community.PackageChanged):
        community.install_listing("demo-page", "0" * 64)
    done = community.install_listing("demo-page", r["sha256"])
    assert (extensions.root() / "demo" / "page.js").is_file()
    assert done["record"]["source"] == f"https://harness-maxxing.com/community/demo-page @ {SHA[:12]}"
    with pytest.raises(community.PackageError, match="not in the catalogue"):
        community.check_listing("gone")


def test_the_api_shows_the_catalogue_and_installs_only_what_was_checked(client, monkeypatch):
    _site(monkeypatch, {"manifest.json": MANIFEST, "page.js": "export default {}\n"})
    assert client.get("/api/community/catalogue").json()["items"][0]["slug"] == "demo-page"
    r = client.post("/api/community/catalogue/demo-page/check").json()
    assert client.post("/api/community/catalogue/demo-page/install", json={"sha256": "0" * 64}).status_code == 409
    ok = client.post("/api/community/catalogue/demo-page/install", json={"sha256": r["sha256"]})
    assert ok.status_code == 200 and ok.json()["id"] == "demo"
    assert client.post("/api/community/catalogue/nope/check").status_code == 400


@pytest.mark.parametrize("stars, shown", [("²", 0), ("9" * 5000, 0), (True, 0), (-4, 0), ("12", 12), (7, 7), (None, 0)])
def test_an_odd_star_count_never_takes_the_catalogue_down(mx, monkeypatch, stars, shown):
    _site(monkeypatch, {}, [{"slug": "ok", "type": "theme", "repo": "a/b", "sha": SHA, "stars": stars}])
    assert [i["stars"] for i in community.catalogue(fresh=True)] == [shown]


def test_a_damaged_archive_of_a_listing_is_a_clear_error(mx, monkeypatch):
    _site(monkeypatch, {})
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"repo-{SHA}/manifest.json", MANIFEST)
        z.writestr(f"repo-{SHA}/README.md", "hello " * 200)
    raw = bytearray(buf.getvalue())
    with zipfile.ZipFile(io.BytesIO(bytes(raw))) as z:
        info = z.getinfo(f"repo-{SHA}/README.md")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    raw[start:start + info.compress_size] = b"\xff" * info.compress_size       # an invalid deflate stream
    monkeypatch.setattr(community, "_get", lambda url, cap: json.dumps({"items": [
        {"slug": "demo-page", "type": "page", "repo": "someone/repo", "sha": SHA}]}).encode()
        if url.endswith("/api/items") else bytes(raw))
    with pytest.raises(community.PackageError, match="cannot be read"):
        community.check_listing("demo-page")


def test_a_download_sent_drop_by_drop_stops_at_its_deadline(monkeypatch):
    import http.server
    import threading
    import time

    class Drip(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "1000")
            self.end_headers()
            for _ in range(1000):
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.05)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Drip)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(community, "DOWNLOAD_DEADLINE", 0.5)
    t0 = time.monotonic()
    try:
        with pytest.raises(community.PackageError, match="too slow"):
            community._get(f"http://127.0.0.1:{srv.server_port}/api/items", 4096)
    finally:
        srv.shutdown()
    assert time.monotonic() - t0 < 5


def test_pages_opened_together_download_the_catalogue_once(mx, monkeypatch):
    import threading
    import time
    calls = []

    def get(url, cap):
        calls.append(url)
        time.sleep(0.2)
        return json.dumps({"items": []}).encode()
    monkeypatch.setattr(community, "_get", get)
    community._cache.update(at=0.0, items=[])
    threads = [threading.Thread(target=community.catalogue) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1
    community.catalogue(fresh=True)
    assert len(calls) == 2


def test_pages_opened_together_share_a_failed_download_of_the_catalogue(mx, monkeypatch):
    import threading
    import time
    calls, failed = [], []

    def get(url, cap):
        calls.append(url)
        time.sleep(0.2)
        raise community.PackageError("cannot reach harness-maxxing.com: timed out")
    monkeypatch.setattr(community, "_get", get)
    community._cache.update(at=0.0, items=[])

    def page():
        try:
            community.catalogue()
        except community.PackageError as e:
            failed.append(str(e))
    threads = [threading.Thread(target=page) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(calls) == 1 and failed == ["cannot reach harness-maxxing.com: timed out"] * 5
    with pytest.raises(community.PackageError):     # a page opened afterwards tries again
        community.catalogue()
    assert len(calls) == 2


@pytest.mark.parametrize("body", [b"[" * 200000, b"not json", b"[1, 2]"])
def test_an_unreadable_catalogue_is_a_clear_error(mx, monkeypatch, body):
    monkeypatch.setattr(community, "_get", lambda url, cap: body)
    community._cache.update(at=0.0, items=[])
    with pytest.raises(community.PackageError, match="unreadable"):
        community.catalogue()


THEME = json.dumps({"schema": 1, "id": "sunset", "name": "Sunset", "base": "glass", "wallpaper": "bg.png",
                    "light": {"primary": "#c2410c"}, "dark": {"primary": "#fb923c"}, "css": ".x{color:red}"})


def _theme_listing():
    return [{"slug": "sunset", "type": "theme", "title": "Sunset", "description": "d", "repo": "someone/repo", "path": "",
             "sha": SHA, "author": {"login": "someone"}}]


def test_a_theme_is_tried_without_installing_it(client, monkeypatch, mx):
    _site(monkeypatch, {"theme.json": THEME, "bg.png": "not really an image"}, _theme_listing())
    r = client.post("/api/community/catalogue/sunset/preview")
    assert r.status_code == 200
    t = r.json()["theme"]
    assert t["id"] == "sunset" and t["base"] == "glass" and t["light"]["primary"] == "#c2410c"
    # values only: no file of the package is served and none of its CSS runs
    assert t["css"] is None and t["css_state"] == "none" and t["preview"] is None
    assert t["wallpaper"] == {"light": None, "dark": None} and t["logo"] == {"light": None, "dark": None}
    assert not (themes.root() / "sunset").exists() and client.get("/api/themes").json()["themes"] == []
    assert client.get("/api/community/installed").json()["packages"] == []


def test_only_a_usable_theme_can_be_tried(client, monkeypatch, mx):
    asked = _site(monkeypatch, {"manifest.json": MANIFEST, "page.js": "export default {}\n"})
    assert client.post("/api/community/catalogue/demo-page/preview").status_code == 400    # an extension
    assert not [u for u in asked if "zip" in u or "archive" in u]        # refused before the repository is downloaded
    _site(monkeypatch, {"theme.json": "{not json"}, _theme_listing())
    r = client.post("/api/community/catalogue/sunset/preview")
    assert r.status_code == 400 and "cannot be used" in str(r.json())
