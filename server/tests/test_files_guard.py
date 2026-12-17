"""The Files page cannot trash the workspace, pull a folder from under a running session, or 500 on odd paths."""
from __future__ import annotations

import os

from maxxing import config

from conftest import wait_for


def test_the_workspace_and_its_parents_cannot_be_deleted_or_moved(client, mx):
    """With the default files root (the home folder) the workspace is a folder like any other in the Files page:
    deleting it (or a folder that holds it) used to move the whole workspace to the trash."""
    config.update_config(files_root=str(mx["tmp"]))
    assert client.post("/api/workspace/projects", json={"name": "acme"}).status_code == 200
    holder = mx["tmp"] / "holder"
    holder.mkdir()
    for path in (mx["ws"],):
        r = client.post("/api/files/delete", json={"path": str(path)})
        assert r.status_code == 403, r.text
        r = client.post("/api/files/move", json={"from": str(path), "to": str(holder / "ws")})
        assert r.status_code == 403, r.text
    assert (mx["ws"] / "projects" / "acme").is_dir()
    # A folder holding the workspace is refused too.
    config.update_config(files_root="/")
    r = client.post("/api/files/delete", json={"path": str(mx["tmp"])})
    assert r.status_code == 403, r.text
    assert (mx["ws"] / "projects" / "acme").is_dir()


def test_a_folder_with_a_running_session_is_neither_moved_nor_deleted(client, topic, mx):
    """The workspace sidebar refuses to rename / delete a topic while its session runs (409); the Files page
    went around that rule and moved the folder away from the running turn."""
    config.update_config(files_root=str(mx["tmp"]))
    s = client.post("/api/sessions", json={"path": topic, "message": "SLOW"}).json()
    wait_for(lambda: client.get(f"/api/sessions/{s['id']}").json()["state"] == "running")
    folder = mx["ws"] / topic
    for path in (folder, folder.parent.parent):                     # the topic, then its project
        r = client.post("/api/files/move", json={"from": str(path), "to": str(path.parent / "elsewhere")})
        assert r.status_code == 409 and r.json()["error"] == "has_running_sessions", r.text
        r = client.post("/api/files/delete", json={"path": str(path)})
        assert r.status_code == 409 and r.json()["error"] == "has_running_sessions", r.text
    assert folder.is_dir()
    # A plain file inside the topic is still free to go.
    (folder / "draft.txt").write_text("x")
    assert client.post("/api/files/delete", json={"path": str(folder / "draft.txt")}).status_code == 200


def test_the_shared_folder_of_the_accounts_is_neither_moved_nor_deleted(client, mx):
    """In an account the shared folder is a mount point: trashing it copied it, then emptied it for every account
    before failing on the mount point itself."""
    from maxxing import managed
    config.update_config(files_root=str(mx["tmp"]))
    shared = mx["ws"] / "shared"
    (shared / "plans").mkdir(parents=True)
    (shared / "plans" / "q1.md").write_text("x")
    managed.apply({"account": "alice", "org": "Acme", "enter_key": "ab" * 32, "share": str(shared)})
    for path in (shared,):
        r = client.post("/api/files/delete", json={"path": str(path)})
        assert r.status_code == 403, r.text
        r = client.post("/api/files/move", json={"from": str(path), "to": str(mx["ws"] / "elsewhere")})
        assert r.status_code == 403, r.text
    assert (shared / "plans" / "q1.md").is_file()
    assert client.post("/api/files/delete", json={"path": str(shared / "plans" / "q1.md")}).status_code == 200  # its files can
    managed.release()


def test_odd_paths_are_client_errors(client, mx):
    """A NUL byte in a path, a dangling link or a file in the way answered 500."""
    for url in ("/api/files/list?path=", "/api/files/read?path=", "/api/files/raw?path="):
        r = client.get(url + str(mx["files"]) + "/a%00b")
        assert r.status_code == 400, (url, r.status_code)
    os.symlink(str(mx["files"] / "nowhere"), str(mx["files"] / "dangling"))
    r = client.post("/api/files/mkdir", json={"path": str(mx["files"] / "dangling")})
    assert r.status_code == 409, r.text
    (mx["files"] / "plain.txt").write_text("x")
    r = client.post("/api/files/mkdir", json={"path": str(mx["files"] / "plain.txt" / "sub")})
    assert r.status_code == 409, r.text


def test_a_broken_symlink_is_listed_as_a_file(client, mx):
    """A link to a removed target (or a link loop) was left out of the listing: it could not be deleted from the page."""
    (mx["files"] / "real.txt").write_text("x")
    os.symlink(str(mx["files"] / "nowhere"), str(mx["files"] / "dangling"))
    os.symlink(str(mx["files"] / "loop"), str(mx["files"] / "loop"))
    entries = {e["name"]: e for e in client.get("/api/files/list", params={"path": str(mx["files"])}).json()["entries"]}
    assert set(entries) == {"real.txt", "dangling", "loop"}
    assert entries["dangling"]["type"] == entries["loop"]["type"] == "file"


def test_a_listed_broken_symlink_opens_as_not_found_and_can_be_deleted(client, mx):
    os.symlink(str(mx["files"] / "nowhere"), str(mx["files"] / "dangling"))
    link = str(mx["files"] / "dangling")
    for url in ("/api/files/read", "/api/files/raw"):
        assert client.get(url, params={"path": link}).status_code == 404
    assert client.post("/api/files/delete", json={"path": link}).status_code == 200
    assert not os.path.lexists(link)
    assert client.get("/api/files/list", params={"path": str(mx["files"])}).json()["entries"] == []


def test_a_nul_byte_in_the_new_last_name_is_a_client_error(client, mx):
    """resolve(new=True) never resolves the last part: a NUL in it reached mkdir / shutil.move as a 500."""
    (mx["files"] / "src.txt").write_text("x")
    bad = str(mx["files"] / "a\x00b")
    r = client.post("/api/files/mkdir", json={"path": bad})
    assert r.status_code == 400 and r.json()["error"] == "bad_path", r.text
    r = client.post("/api/files/move", json={"from": str(mx["files"] / "src.txt"), "to": bad})
    assert r.status_code == 400 and r.json()["error"] == "bad_path", r.text
    r = client.post("/api/files/delete", json={"path": bad})
    assert r.status_code == 400 and r.json()["error"] == "bad_path", r.text


def test_a_topic_moved_or_deleted_from_files_takes_its_sessions_along(client, topic, mx):
    """Renaming a topic folder in Files remaps its sessions (the next turn finds its folder); deleting it sends its
    sessions to the trash with it, as the sidebar does. A topic cannot be moved to another folder."""
    from maxxing.sessions import service, store
    config.update_config(files_root=str(mx["tmp"]))
    sid = service.create_session(topic, title="kept")["id"]
    folder = mx["ws"] / topic
    r = client.post("/api/files/move", json={"from": str(folder), "to": str(mx["tmp"] / "elsewhere")})
    assert r.status_code == 400, r.text
    r = client.post("/api/files/move", json={"from": str(folder), "to": str(folder.parent / "news")})
    assert r.status_code == 200, r.text
    assert store.read(sid)["path"] == "projects/acme/topics/news"
    r = client.post("/api/files/delete", json={"path": str(folder.parent / "news")})
    assert r.status_code == 200, r.text
    assert store.read(sid) is None
