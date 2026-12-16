from __future__ import annotations

import json
import os
import threading
import time

from maxxing import config, search
from maxxing.sessions import store


def _session(path: str, title: str, messages: list[tuple[str, str]]) -> str:
    m = store.new_meta(path, title)
    store.create(m)
    with open(store.log_path(m["id"]), "a") as f:
        for role, text in messages:
            if role == "user":
                f.write(json.dumps({"type": "mx_user", "text": text, "attachments": [], "source": "web", "at": 1.0}) + "\n")
            else:
                f.write(json.dumps({"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}) + "\n")
    return m["id"]


def test_index_and_query(client, mx):
    ws = config.workspace()
    (ws / "memory.md").write_text("# Global\n- La facturation des clients se fait le 5 du mois\n")
    d = ws / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / "notes.md").write_text("Plan éditorial: articles sur la tâche de relance client\n")
    (d / "big.md").write_text("x" * (search.MAX_FILE_BYTES + 10))
    (d / "image.png").write_bytes(b"\x89PNG\0\0")
    client.post("/api/tasks", json={"title": "Relancer le fournisseur", "notes": "appeler lundi", "labels": ["urgent"]})
    sid = _session("projects/acme/topics/blog", "Refonte du site", [("user", "Peux-tu préparer la facture du mois ?"),
                                                                    ("assistant", "Voici la facture préparée.")])
    search.refresh()

    r = client.get("/api/search", params={"q": "factur"}).json()
    kinds = {x["kind"] for x in r["results"]}
    assert {"memory", "session"} <= kinds
    s = next(x for x in r["results"] if x["kind"] == "session")
    assert s["id"] == sid and "\x02" in s["snippet"] and s["path"] == "projects/acme/topics/blog"

    # accent-insensitive, any order, all words required
    assert any(x["kind"] == "file" for x in client.get("/api/search", params={"q": "tache relance"}).json()["results"])
    assert not client.get("/api/search", params={"q": "tache zzzz"}).json()["results"]
    # tasks, kind filter, path words
    t = client.get("/api/search", params={"q": "fournisseur", "kinds": "task"}).json()["results"]
    assert len(t) == 1 and t[0]["title"] == "Relancer le fournisseur"
    assert client.get("/api/search", params={"q": "acme notes"}).json()["results"][0]["title"] == "notes.md"
    # skipped: too big, binary
    assert not client.get("/api/search", params={"q": "xxxx"}).json()["results"]
    # sessions endpoint goes through the index (markers stripped)
    hits = client.get("/api/sessions/search", params={"q": "facture"}).json()
    assert hits and hits[0]["id"] == sid and "\x02" not in hits[0]["snippet"]


def test_incremental_and_cleanup(client, mx):
    ws = config.workspace()
    f = ws / "doc.md"
    f.write_text("alpha bravo\n")
    sid = _session("", "Root", [("user", "premier message")])
    search.refresh()
    assert search.search("bravo")["results"]
    # file edited -> reindexed; appended session messages -> indexed from the offset
    f.write_text("charlie delta\n")
    os.utime(f, (1, 2))
    with open(store.log_path(sid), "a") as fh:
        fh.write(json.dumps({"type": "mx_user", "text": "second message zoulou", "attachments": [], "source": "web", "at": 2.0}) + "\n")
    search.refresh()
    assert not search.search("bravo")["results"] and search.search("charlie")["results"]
    assert search.search("zoulou")["results"][0]["id"] == sid
    # renamed session -> title updated; deleted file / session -> dropped
    store.update(sid, title="Nouveau titre")
    f.unlink()
    search.refresh()
    assert search.search("nouveau titre")["results"][0]["id"] == sid
    assert not search.search("charlie")["results"]
    store.remove(sid)
    search.refresh()
    assert not search.search("zoulou")["results"]
    st = client.get("/api/search/stats").json()
    assert st["bytes"] > 0


def test_a_memory_archive_bigger_than_a_plain_file_is_still_found(client, mx):
    d = config.workspace() / "projects" / "acme"
    d.mkdir(parents=True, exist_ok=True)
    (d / "memory-archive.md").write_text("# Archive\n" + "- old fact about nothing\n" * 12_000 + "- zanzibarite decision\n")
    assert (d / "memory-archive.md").stat().st_size > search.MAX_FILE_BYTES
    search.refresh(deep=True)
    hits = client.get("/api/search", params={"q": "zanzibarite"}).json()["results"]
    assert [h["title"] for h in hits] == ["memory-archive.md"] and hits[0]["kind"] == "memory"


def test_a_long_memory_file_answers_fast_with_its_excerpt(client, mx):
    """snippet() costs the square of the text's size: a 3 MB memory-archive.md held every search ~15 s."""
    d = config.workspace() / "projects" / "acme"
    d.mkdir(parents=True, exist_ok=True)
    (d / "memory-archive.md").write_text("# Archive\n" + "- old fact about the zanzibarite rollout\n" * 75_000)
    search.refresh(deep=True)
    t0 = time.perf_counter()
    hits = search.search("zanzibarite")["results"]
    assert time.perf_counter() - t0 < 2.5
    assert [h["title"] for h in hits] == ["memory-archive.md"]
    snip = hits[0]["snippet"]
    assert "\x02zanzibarite\x03" in snip and len(snip.split()) <= 20, snip
    assert "the \x02zanzibarite\x03 rollout" in search._excerpt("an old fact about the zanzibarite rollout", "Zanz", 8)
    assert search._excerpt("nothing here at all", "zz", 2) == "nothing here…"


def test_a_long_text_excerpt_shows_the_word_looked_for_not_a_short_one():
    body = "le début. " + "rien " * 30_000 + "the zanzibarite rollout"
    out = search._excerpt(body, "le zanzibarite", 8)
    assert "\x02zanzibarite\x03" in out and "\x02le\x03" not in out, out
    assert not out.endswith("…"), out                       # the hit is at the very end of the text
    assert not search._excerpt("x " * 10 + "zanzibarite\n\nrollout\n", "zanzibarite", 8).endswith("…")
    assert search._excerpt("a b zanzibarite c d e f g h i j", "zanzibarite", 4).endswith("…")
    assert "\x02le\x03" in search._excerpt("rien le reste", "le", 4)          # a short word alone is still found


def test_query_parsing():
    assert search.fts_query("Fact  client!") == '"Fact"* "client"*'
    assert search.fts_query('a "b') == '"a" "b"'
    assert search.fts_query("  ") is None


def test_wal_truncated_after_a_pass_that_wrote(mx):
    import sqlite3
    import time as _time
    ws = config.workspace()
    for i in range(200):
        (ws / f"note-{i}.md").write_text(f"note {i} " + "lorem ipsum dolor " * 200)
    search.refresh()
    wal = config.STATE / "search.db-wal"
    assert not wal.exists() or wal.stat().st_size == 0
    # a reader holding a snapshot: the checkpoint gives up quickly, the next pass truncates
    (ws / "late.md").write_text("late words")
    rd = sqlite3.connect(search.db_path())
    rd.execute("BEGIN")
    rd.execute("SELECT count(*) FROM items").fetchone()
    (ws / "later.md").write_text("later words")
    t = _time.monotonic()
    search.refresh()
    assert _time.monotonic() - t < 5
    rd.rollback()
    rd.close()
    (ws / "last.md").write_text("last words")
    search.refresh()
    assert wal.stat().st_size == 0
    assert search.checkpoint()[0] == 0


def _q(client, q, kinds=""):
    return client.get("/api/search", params={"q": q, "kinds": kinds, "limit": 100}).json()["results"]


def test_big_project_never_hides_the_others(client, mx, monkeypatch):
    """A project full of files used to take every place (alphabetical fill): the others had nothing indexed."""
    monkeypatch.setattr(search, "MAX_FILES", 40)
    monkeypatch.setattr(search, "BUCKET_MIN", 5)
    ws = config.workspace()
    big = ws / "projects" / "aaa-data" / "topics" / "dump"
    for i in range(30):
        d = big / f"part{i:02d}"
        d.mkdir(parents=True)
        for j in range(10):
            (d / f"n{j}.py").write_text(f"VALUE_{i}_{j} = 1\n")
    z = ws / "projects" / "zzz-shop" / "topics" / "orders"
    z.mkdir(parents=True)
    (z / "memory.md").write_text("Le transporteur zebulon livre le mardi\n")
    (z / "CLAUDE.md").write_text("# Topic orders\nRegle: verifier le colis quokka\n")
    (z / "notes.md").write_text("relance pangolin\n")
    (ws / "projects" / "zzz-shop" / "memory.md").write_text("Projet ornithorynque\n")
    search.refresh()
    assert [r["kind"] for r in _q(client, "zebulon")] == ["memory"]
    assert _q(client, "quokka", "memory") and _q(client, "ornithorynque", "memory")
    assert _q(client, "pangolin")                                  # a fair share for the last topic too
    st = search._state["files"]
    assert st["files"] <= 40 and st["cut"] >= 1


def test_walk_stops_at_the_cap(client, mx, monkeypatch):
    monkeypatch.setattr(search, "MAX_FILES", 10)
    monkeypatch.setattr(search, "BUCKET_MIN", 1)
    monkeypatch.setattr(search, "BUCKET_MAX", 10)
    ws = config.workspace()
    root = ws / "projects" / "acme" / "topics" / "data"
    for i in range(50):
        d = root / f"d{i:02d}"
        d.mkdir(parents=True)
        (d / "a.txt").write_text("x\n")
        (d / "b.txt").write_text("y\n")
    seen = []
    real = os.walk

    def walk(top, *a, **k):
        for cur, dirs, files in real(top, *a, **k):
            seen.append(cur)
            yield cur, dirs, files
    monkeypatch.setattr(search.os, "walk", walk)
    search.refresh()
    data_dirs = [s for s in seen if "/topics/data/" in s]
    assert len(data_dirs) < 10                                  # stopped early, not all 50 folders


def test_data_files_leave_the_index_and_the_base_shrinks(client, mx, monkeypatch, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="maxxing.search")
    ws = config.workspace()
    d = ws / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / "notes.md").write_text("texte gardé\n")
    con = search._db()
    # rows left by the previous rules: a .json data file, a dummy rules version
    fp = str(d / "export.json")
    (d / "export.json").write_text('{"produit": "wombat"}')
    con.execute("INSERT INTO items(src, kind, ref, path, title, body, at) VALUES (?,?,?,?,?,?,?)",
                (f"f:{fp}", "file", fp, fp, "export.json", "wombat", 1.0))
    con.execute("INSERT OR REPLACE INTO src(key, sig) VALUES (?, ?)", (f"f:{fp}", "1:1"))
    con.execute("INSERT OR REPLACE INTO meta VALUES('file_rules', '1')")
    con.commit()
    search.refresh()
    assert not _q(client, "wombat") and _q(client, "garde")
    assert con.execute("SELECT v FROM meta WHERE k='file_rules'").fetchone()[0] == search.FILE_RULES
    assert "compacted" in caplog.text                          # VACUUM once, when the rules changed
    caplog.clear()
    search.refresh()
    assert "compacted" not in caplog.text


def test_background_pass_reads_memory_but_walks_rarely(client, mx):
    ws = config.workspace()
    t = ws / "projects" / "acme" / "topics" / "blog"
    t.mkdir(parents=True)
    search.refresh()                                            # full walk
    (t / "memory.md").write_text("souvenir capybara\n")
    (t / "notes.md").write_text("note okapi\n")
    search.refresh(True, None)                                  # the loop, right after a walk
    assert _q(client, "capybara", "memory") and not _q(client, "okapi")
    (t / "memory.md").unlink()
    search.refresh(True, None)
    assert not _q(client, "capybara")
    search._state["files_at"] = 0.0                             # FILES_EVERY_S elapsed
    search.refresh(True, None)
    assert _q(client, "okapi")


def test_search_stats_every_session_on_each_query(client, mx, monkeypatch):
    for i in range(5):
        _session("projects/acme/topics/blog", f"Session {i}", [("user", f"hello zebra {i}")])
    search.refresh()
    calls = []
    real = search._index_sessions
    monkeypatch.setattr(search, "_index_sessions", lambda con: (calls.append(1), real(con))[1])
    for _ in range(5):                                   # a burst of keystrokes: the sessions are walked once
        assert client.get("/api/search", params={"q": "zebra"}).json()["results"]
    assert len(calls) <= 1
    monkeypatch.setattr(search, "SESSIONS_FRESH_S", 0.0)
    calls.clear()
    client.get("/api/search", params={"q": "zebra"})
    assert len(calls) == 1


def test_unchanged_sessions_are_not_read_again(client, mx, monkeypatch):
    sids = [_session("", f"Session {i}", [("user", f"message {i}")]) for i in range(5)]
    search.refresh()
    reads = []
    real = store.read
    me = threading.get_ident()
    # this thread's reads only: the sessions watcher of the test server reads the same metas on its own (_scan)
    monkeypatch.setattr(store, "read", lambda sid: (reads.append(sid) if threading.get_ident() == me else None) or real(sid))
    search.refresh()
    search.search("message")
    assert reads == []                                   # nothing changed: no meta parsed again
    with open(store.log_path(sids[0]), "a") as fh:
        fh.write(json.dumps({"type": "mx_user", "text": "nouveau yankee", "attachments": [], "source": "web", "at": 2.0}) + "\n")
    store.update(sids[1], title="Titre changé")
    reads.clear()                                        # (update() reads the meta itself)
    search.refresh()
    assert sorted(reads) == sorted(sids[:2])
    assert search.search("yankee")["results"][0]["id"] == sids[0]
    assert search.search("titre changé")["results"][0]["id"] == sids[1]


def test_a_lone_surrogate_in_a_log_breaks_neither_the_session_nor_the_index(client, mx):
    bad = _session("", "Coupée", [])
    with open(store.log_path(bad), "a") as fh:      # a text cut inside an emoji: valid JSON, not valid UTF-8
        fh.write('{"type":"assistant","message":{"role":"assistant","content":[{"type":"text",'
                 '"text":"cut \\ud800 zebrafish"}]}}\n')
    good = _session("", "Saine", [("assistant", "fine quokkaword")])
    for q in ("from=0", "tail=50"):
        r = client.get(f"/api/sessions/{bad}/events?{q}")
        assert r.status_code == 200 and "cut � zebrafish" in r.text
    search.refresh()
    assert [x["id"] for x in search.search("quokkaword")["results"]] == [good]
    assert [x["id"] for x in search.search("zebrafish")["results"]] == [bad]


def test_a_moved_session_is_found_under_its_new_topic(client, mx):
    sid = _session("projects/acme/topics/blog", "Déplacée", [("user", "okapiword")])
    search.refresh()
    store.update(sid, path="projects/zeta/topics/t2")
    search.refresh()
    assert [x["path"] for x in search.search("okapiword")["results"]] == ["projects/zeta/topics/t2"]


def test_a_fifo_named_like_a_text_file_does_not_block_the_index(client, mx):
    import threading
    d = config.workspace() / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    os.mkfifo(d / "pipe.md")
    os.mkfifo(d / "memory.md")
    (d / "notes.md").write_text("une note sur le fromage\n")
    t = threading.Thread(target=search.refresh, daemon=True)
    t.start()
    t.join(8)
    blocked = t.is_alive()
    for _ in range(20):                                  # unblock the reader (each FIFO in turn) before failing
        if not t.is_alive():
            break
        for name in ("memory.md", "pipe.md"):
            os.close(os.open(d / name, os.O_RDWR))
        t.join(0.5)
    assert not blocked, "the index blocked reading a FIFO"
    assert [r["title"] for r in _q(client, "fromage")] == ["notes.md"]


def test_a_link_to_a_file_outside_the_workspace_is_not_indexed(client, mx, tmp_path):
    secret = tmp_path / "outside" / "app.conf"
    secret.parent.mkdir()
    secret.write_text("password=zqxsecretvalue123\n")
    d = config.workspace() / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / "notes.md").write_text("zqxsecretvalue123 dans une vraie note\n")
    os.symlink(secret, d / "link.txt")
    os.symlink(secret, d / "memory.md")
    os.symlink(d / "notes.md", d / "inside.md")              # a link inside the workspace is still read
    search.refresh()
    assert sorted(r["title"] for r in _q(client, "zqxsecretvalue123")) == ["inside.md", "notes.md"]

def test_a_topic_folder_linked_outside_the_workspace_is_not_indexed(client, mx, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("zqxlinkedsecret456\n")
    topics = config.workspace() / "projects" / "acme" / "topics"
    topics.mkdir(parents=True)
    os.symlink(outside, topics / "linked")
    inside = topics / "real"
    inside.mkdir()
    (inside / "notes.md").write_text("zqxlinkedsecret456 dans une vraie note\n")
    os.symlink(inside, topics / "alias")                     # a folder link inside the workspace is still read
    search.refresh()
    assert sorted(r["title"] for r in _q(client, "zqxlinkedsecret456") if r["title"] != "secret.txt") == ["notes.md", "notes.md"]
    assert all(r["title"] != "secret.txt" for r in _q(client, "zqxlinkedsecret456"))


def test_a_non_utf8_file_name_does_not_stop_the_index(client, mx):
    d = config.workspace() / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / os.fsdecode(b"bad\xff.md")).write_text("fichier mal nomme\n")
    bad_dir = d / os.fsdecode(b"x\xff")
    bad_dir.mkdir()
    (bad_dir / "memory.md").write_text("memoire mal nommee\n")
    (d / "notes.md").write_text("une note sur le comte\n")
    search.refresh()
    assert [r["title"] for r in _q(client, "comte")] == ["notes.md"]
    assert _q(client, "nomme") == [] and _q(client, "nommee") == []


def test_a_session_whose_title_matches_never_hides_the_others(mx):
    big = _session("", "Kangaroo planning", [("user", f"step {i} of the plan") for i in range(200)])
    others = {_session("", f"Shop {i}", [("user", "we should buy a kangaroo plush")]) for i in range(5)}
    search.refresh()
    ids = [x["id"] for x in search.search("kangaroo")["results"]]
    assert set(ids) == others | {big} and len(ids) == 6          # one entry per session
    # a message row shows its session's title; a rename rewrites the title row only
    assert {x["title"] for x in search.search("plush")["results"]} == {f"Shop {i}" for i in range(5)}
    store.update(big, title="Wallaby planning")
    con = search._db()
    before = con.total_changes
    search.refresh()
    assert con.total_changes - before < 50                       # the title row, not its 200 messages
    assert [x["title"] for x in search.search("wallaby")["results"]] == ["Wallaby planning"]
    assert search.search("step 7")["results"][0]["title"] == "Wallaby planning"


def test_an_index_of_the_previous_schema_is_migrated(mx):
    sid = _session("", "Kangaroo planning", [("user", f"step {i}") for i in range(80)])
    other = _session("", "Shop", [("user", "a kangaroo plush")])
    search.refresh()
    con = search._db()                                           # as version 1 wrote it: title on every row
    con.executescript("""
        DROP TRIGGER items_au;
        CREATE TRIGGER items_au AFTER UPDATE ON items BEGIN
            INSERT INTO fts(fts, rowid, title, body) VALUES ('delete', old.id, old.title, old.body);
            INSERT INTO fts(rowid, title, body) VALUES (new.id, new.title, new.body); END;
        UPDATE items SET title = (SELECT t.title FROM items t WHERE t.src = items.src AND t.body = '')
            WHERE kind = 'session';
        UPDATE meta SET v = '1' WHERE k = 'schema';
    """)
    search._con = None                                           # next start
    search.refresh()
    con = search._db()
    assert con.execute("SELECT v FROM meta WHERE k='schema'").fetchone()[0] == search.SCHEMA_VERSION
    assert con.execute("SELECT COUNT(*) FROM items WHERE kind='session' AND title!=''").fetchone()[0] == 2
    assert {x["id"] for x in search.search("kangaroo")["results"]} == {sid, other}


def test_a_log_ending_in_a_cut_line_is_not_rewritten_on_every_query(mx):
    sid = _session("", "Cut", [("user", "complete message")])
    with open(store.log_path(sid), "a") as fh:
        fh.write('{"type":"mx_user","text":"cut in the mid')         # a runner killed mid-write
    search.refresh()
    con = search._db()
    before = con.total_changes
    search.refresh()
    search.search("complete")
    assert con.total_changes == before and f"s:{sid}" in search._seen
    with open(store.log_path(sid), "a") as fh:                      # the line is completed later: indexed
        fh.write('dle zanzibar","attachments":[],"source":"web","at":2.0}\n')
    search.refresh()
    assert search.search("zanzibar")["results"][0]["id"] == sid


def test_broad_queries_rank_only_the_newest_matches_and_can_be_cancelled(mx, monkeypatch):
    old = _session("", "Old", [("user", "deploy the server")])
    search.refresh()
    new = _session("", "New", [("user", "deploy again")])
    search.refresh()
    monkeypatch.setattr(search, "RANK_MAX", 1)
    assert [x["id"] for x in search.search("deploy")["results"]] == [new]
    monkeypatch.setattr(search, "RANK_MAX", 5000)
    assert {x["id"] for x in search.search("deploy")["results"]} == {old, new}
    assert search.fts_query("de facture") == '"de" "facture"*'   # 2 letters: the word itself, not a prefix
    r = search.search("deploy", cancelled=lambda: True)          # the palette already sent the next query
    assert r["results"] == [] and r.get("cancelled")
    with search._rlock:                                          # waiting for the reader: gives up when cancelled
        assert search.search("deploy", cancelled=lambda: True).get("cancelled")


async def test_an_aborted_request_stops_its_query(monkeypatch):
    import asyncio
    import time as _time
    from maxxing.api import search as search_api

    def slow(q, kinds, limit, cancelled):                       # a query that only ends when cancelled
        while not cancelled():
            _time.sleep(0.01)
        return {"results": [], "cancelled": True}
    monkeypatch.setattr(search_api.engine, "search", slow)

    class Gone:                                                  # the palette aborted the request
        async def is_disconnected(self):
            return True
    r = await asyncio.wait_for(search_api.search(Gone(), q="de", kinds="", limit=30), 5)
    assert r["cancelled"]


def test_a_group_line_with_a_non_text_value_does_not_stop_the_index(client, topic, mx):
    assert client.put("/api/settings", json={"agents_page": True}).status_code == 200
    for name in ("writer", "editor"):
        r = client.post("/api/agents", json={"topic_path": topic, "name": name, "display_name": name.capitalize(),
                                             "sandbox": False})
        assert r.status_code == 200, r.text
    r = client.post("/api/agent-groups", json={"project": "acme", "name": "team", "display_name": "Team",
                                               "goal": "Write.", "members": [
                                                   {"path": f"{topic}/agents/writer", "role": "writes"},
                                                   {"path": f"{topic}/agents/editor", "role": "edits"}]})
    assert r.status_code == 200, r.text
    room = config.state_dir("agents", "rooms") / "acme__team.jsonl"
    room.write_text("[" * 100000 + "\n"                                   # nested deeper than Python parses
                    + json.dumps({"kind": "message", "text": 5, "at": "x"}) + "\n"
                    + json.dumps({"kind": "message", "text": "cut \ud800 zqxsurrogate", "at": 1.0}) + "\n"   # a lone surrogate
                    + json.dumps({"kind": "message", "text": "zqxgroupline", "at": 1.0}) + "\n")
    (config.workspace() / "fresh.md").write_text("zqxfreshfile321\n")
    search.refresh()
    assert [r["title"] for r in _q(client, "zqxfreshfile321")] == ["fresh.md"]
    assert _q(client, "zqxgroupline") and _q(client, "zqxsurrogate")


def test_env_example_files_are_indexed(client, mx):
    d = config.workspace() / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / ".env.example").write_text("ZQX_FOO_BAR=1\n")
    search.refresh()
    assert [r["title"] for r in _q(client, "ZQX_FOO_BAR")] == [".env.example"]


def test_a_link_into_a_hidden_or_skipped_folder_is_not_indexed(client, mx):
    ws = config.workspace()
    (ws / ".hid").mkdir()
    (ws / ".hid" / "k.md").write_text("zqxhiddenlink789\n")
    (ws / "node_modules").mkdir()
    (ws / "node_modules" / "n.md").write_text("zqxhiddenlink789\n")
    os.symlink(ws / ".hid" / "k.md", ws / "sl1.md")
    os.symlink(ws / "node_modules" / "n.md", ws / "sl2.md")
    (ws / "real.md").write_text("zqxhiddenlink789 dans une vraie note\n")
    search.refresh()
    assert [r["title"] for r in _q(client, "zqxhiddenlink789")] == ["real.md"]


def test_a_link_named_like_a_note_to_a_secret_file_is_not_indexed(client, mx):
    ws = config.workspace()
    (ws / ".env").write_text("zqxlinkedenv456=1\n")
    (ws / "tasks.json").write_text('{"zqxlinkedenv456": 1}\n')
    os.symlink(ws / ".env", ws / "a.md")
    os.symlink(ws / "tasks.json", ws / "b.md")
    (ws / "real.md").write_text("zqxlinkedenv456 dans une vraie note\n")
    search.refresh()
    assert [r["title"] for r in _q(client, "zqxlinkedenv456")] == ["real.md"]


def test_snippets_come_from_the_best_row_of_each_shown_result(mx):
    # snippets are made for the shown rows only, after the ranking: each one must still be its own session's text
    ids = {_session("", f"Run {i}", [("user", f"harbour report number{i} filed"),
                                     ("assistant", f"the harbour harbour harbour summary number{i}")])
           for i in range(40)}
    search.refresh()
    r = search.search("harbour", limit=5)["results"]
    assert len(r) == 5 and {x["id"] for x in r} <= ids
    for x in r:
        n = x["title"].split()[1]
        assert "\x02harbour\x03" in x["snippet"] and f"number{n}" in x["snippet"]
        assert "summary" in x["snippet"]                       # the best row (most hits), not the first message
    one = search.search("number7 report")["results"]
    assert len(one) == 1 and one[0]["title"] == "Run 7" and "\x02number7\x03" in one[0]["snippet"]


def test_a_unicode_line_separator_in_a_message_does_not_split_the_log_line(client, mx):
    sid = _session("", "Separators", [("user", "second zebraxyz")])
    with open(store.log_path(sid), "a", encoding="utf-8") as f:     # a writer that keeps non-ASCII text as it is
        f.write(json.dumps({"type": "mx_user", "text": "avant\u2028zebraxyz apres", "attachments": [], "source": "web",
                            "at": 1.0}, ensure_ascii=False) + "\n")
    search.refresh()
    rows = search._db().execute("SELECT count(*) FROM items WHERE src=? AND body LIKE '%zebraxyz%'", (f"s:{sid}",)).fetchone()
    assert rows[0] == 2


def test_a_title_with_a_lone_surrogate_does_not_stop_the_index(client, mx):
    bad = _session("", "x", [("assistant", "broken quokkatitle")])
    p = store.meta_path(bad)
    p.write_text(p.read_text().replace('"title": "x"', '"title": "a\\ud800b"'), encoding="utf-8")   # valid JSON
    good = _session("", "Saine", [("assistant", "fine quokkaword")])
    search.refresh()
    assert [x["id"] for x in search.search("quokkaword")["results"]] == [good]


def test_a_folder_link_to_a_hidden_or_skipped_folder_is_not_indexed(client, mx):
    ws = config.workspace()
    (ws / ".hid").mkdir()
    (ws / ".hid" / "memory.md").write_text("zqxfolderlink321\n")
    (ws / "projects" / "p" / "attachments").mkdir(parents=True)
    (ws / "projects" / "p" / "attachments" / "memory.md").write_text("zqxfolderlink321\n")
    topics = ws / "projects" / "p" / "topics"
    topics.mkdir(parents=True)
    os.symlink(ws / ".hid", topics / "hid")
    os.symlink(ws / "projects" / "p" / "attachments", topics / "att")
    real = topics / "real"
    real.mkdir()
    (real / "notes.md").write_text("zqxfolderlink321 dans une vraie note\n")
    search.refresh(True, True)
    hits = [r["path"] for r in _q(client, "zqxfolderlink321")]
    assert len(hits) == 1 and hits[0].endswith("projects/p/topics/real/notes.md")


def test_a_container_folder_linked_outside_the_workspace_is_not_indexed(client, mx, tmp_path):
    ws = config.workspace()
    outside = tmp_path / "outside"
    (outside / "t").mkdir(parents=True)
    (outside / "t" / "memory.md").write_text("zqxcontainer654\n")
    (outside / "t" / "notes.md").write_text("zqxcontainer654\n")
    (ws / "projects" / "p").mkdir(parents=True)
    os.symlink(outside, ws / "projects" / "p" / "topics")
    search.refresh(True, True)
    assert _q(client, "zqxcontainer654") == []


def test_a_session_with_a_bad_date_does_not_stop_the_index(client, mx):
    ids = [_session("projects/acme/topics/blog", f"Zebra {i}", [("user", "zebra")]) for i in range(3)]
    f = store.meta_path(ids[1])
    m = json.loads(f.read_text())
    m["updated"] = [1]
    f.write_text(json.dumps(m))
    search.refresh()
    found = {x["id"] for x in client.get("/api/search", params={"q": "zebra"}).json()["results"]}
    assert set(ids) == found


def test_a_corrupt_search_db_is_rebuilt(client, mx):
    sid = _session("projects/acme/topics/blog", "Refonte", [("user", "zebra")])
    search.refresh()
    search._db().close()
    search._con = None
    search.db_path().write_bytes(os.urandom(5000))
    search.refresh()
    assert sid in {x["id"] for x in client.get("/api/search", params={"q": "zebra"}).json()["results"]}


def test_hidden_jarvis_sessions_do_not_take_the_places_of_visible_results(client, mx):
    from maxxing import jarvis, workspace
    pdir = config.workspace() / jarvis.PREFIX
    pdir.mkdir(parents=True)
    workspace._set_folder_meta(pdir, "system", jarvis.MARK)
    for i in range(5):
        _session(jarvis.PATH, f"Hidden {i}", [("user", "zebra zebra zebra")])
    sid = _session("projects/acme/topics/blog", "Visible", [("user", "a zebra passed by")])
    search.refresh()
    assert jarvis.hides(jarvis.PREFIX)
    ids = [x["id"] for x in client.get("/api/search", params={"q": "zebra", "limit": 3}).json()["results"]]
    assert ids == [sid]


def test_a_session_event_with_a_non_text_value_does_not_stop_the_index(client, mx):
    bad = _session("", "Abîmée", [])
    with open(store.log_path(bad), "a") as fh:
        fh.write('{"type":"mx_user","text":{"a":1},"attachments":[],"source":"web","at":1.0}\n')
    good = _session("", "Saine", [("assistant", "fine zqxkoalaword")])
    search.refresh()
    assert [x["id"] for x in search.search("zqxkoalaword")["results"]] == [good]


def test_a_session_without_a_log_is_not_read_again_while_nothing_changes(client, mx, monkeypatch):
    m = store.new_meta("", "Sans journal")
    store.create(m)
    store.log_path(m["id"]).unlink(missing_ok=True)
    search.refresh()
    reads = []
    real = store.read
    monkeypatch.setattr(store, "read", lambda sid: (reads.append(sid), real(sid))[1])
    search.refresh()
    search.refresh()
    assert reads == []


# ---- hybrid mode (text + vectors) ------------------------------------------------------------------
def _fake_embed(monkeypatch, calls=None):
    """A tiny meaning space: 'invoice' and 'bill' share an axis, 'garden' has its own."""
    axes = [("invoice", "bill", "facture"), ("garden", "plant")]

    def embed(texts, model):
        if calls is not None:
            calls.append(list(texts))
        return [[float(any(w in t.lower() for w in ws)) + 0.01 for ws in axes] for t in texts]
    monkeypatch.setattr(search, "_embed", embed)


def _hybrid_on(monkeypatch):
    cfg = {**config.load_config(), "local_models_feature": True, "search_embed_model": "nomic-embed-text"}
    monkeypatch.setattr(config, "load_config", lambda: dict(cfg))
    monkeypatch.setattr(search, "_embed_down_at", 0.0)


def _notes(mx):
    d = config.workspace() / "projects" / "acme" / "topics" / "blog"
    d.mkdir(parents=True)
    (d / "bills.md").write_text("The invoice for March was paid late, send the bill again next week.\n")
    (d / "garden.md").write_text("Water the garden and move the plant pots before the frost arrives.\n")
    search.refresh()


def test_hybrid_finds_by_meaning_when_no_word_matches(client, mx, monkeypatch):
    _notes(mx)
    _hybrid_on(monkeypatch)
    _fake_embed(monkeypatch)
    assert search.embed_pending() == 2
    assert not search.search("facture", ["file"])["results"]          # the text search alone finds nothing
    r = client.get("/api/search", params={"q": "facture", "mode": "hybrid"}).json()
    assert r["mode"] == "hybrid" and r["results"][0]["title"] == "bills.md"


def test_hybrid_fuses_both_rankings(client, mx, monkeypatch):
    _notes(mx)
    _hybrid_on(monkeypatch)
    _fake_embed(monkeypatch)
    search.embed_pending()
    r = search.hybrid("invoice garden", ["file"], loose=True)
    assert {x["title"] for x in r["results"]} == {"bills.md", "garden.md"}
    both = next(x for x in r["results"] if x["title"] == "bills.md")
    assert both["score"] > 1 / (search.RRF_K + 2) and "\x02" in both["snippet"]   # in both lists: more than one rank


def test_hybrid_is_off_by_default_and_falls_back_to_text(client, mx, monkeypatch):
    _notes(mx)
    calls: list = []
    _fake_embed(monkeypatch, calls)
    assert search.embed_pending() == 0 and not calls                   # no model configured: nothing is sent
    r = client.get("/api/search", params={"q": "garden", "mode": "hybrid"}).json()
    assert r["mode"] == "text" and r["results"][0]["title"] == "garden.md" and not calls
    assert "mode" not in client.get("/api/search", params={"q": "garden"}).json()
    _hybrid_on(monkeypatch)
    monkeypatch.setattr(search, "_embed", lambda texts, model: None)   # the model does not answer
    assert search.embed_pending() == 0 and search._embed_down_at       # ...and is left alone for a while
    r = client.get("/api/search", params={"q": "garden", "mode": "hybrid"}).json()
    assert r["mode"] == "text" and r["results"][0]["title"] == "garden.md"


def test_vectors_follow_the_rows_and_the_model(mx, monkeypatch):
    _notes(mx)
    _hybrid_on(monkeypatch)
    calls: list = []
    _fake_embed(monkeypatch, calls)
    assert search.embed_pending() == 2 and search.embed_pending() == 0   # incremental: nothing embedded twice
    note = config.workspace() / "projects" / "acme" / "topics" / "blog" / "garden.md"
    note.write_text("Another long sentence about the garden and its plant beds, rewritten.\n")
    os.utime(note, (time.time() + 5, time.time() + 5))
    search.refresh()
    assert search.embed_pending() == 1                                 # only the rewritten file
    gone = config.workspace() / "projects" / "acme" / "topics" / "blog" / "bills.md"
    gone.unlink()
    search.refresh()
    assert search._db().execute("SELECT COUNT(*) FROM vec").fetchone()[0] == 1   # its vector left with the row
    cfg = {**config.load_config(), "local_models_feature": True, "search_embed_model": "bge-m3"}
    monkeypatch.setattr(config, "load_config", lambda: dict(cfg))
    assert search.embed_pending() == 1                                 # another model: everything embedded again


def test_the_search_command_has_a_semantic_flag(client, mx, monkeypatch, capsys):
    from maxxing import cmd_search
    _notes(mx)
    _hybrid_on(monkeypatch)
    _fake_embed(monkeypatch)
    search.embed_pending()
    assert [r["title"] for r in cmd_search.find("facture", ["file"], 5)[0]] == []
    res, loose = cmd_search.find("facture", ["file"], 5, semantic=True)
    assert res[0]["title"] == "bills.md" and not loose
