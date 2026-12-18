"""spawn.upper_memory on odd files above the topic: huge, FIFO, link loops."""
from __future__ import annotations

import os
import threading
import tracemalloc

from maxxing.sessions import spawn


def _tree(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("HOME", str(home))
    root = tmp_path / "ws"
    topic = root / "projects/acme/topics/blog"
    topic.mkdir(parents=True)
    for d in (root, root / "projects/acme", topic):
        (d / "CLAUDE.md").write_text("# Level\n\n@memory.md\n")
    (root / "memory.md").write_text("- MEM-GLOBAL\n")
    return root, topic


def test_huge_claude_md_is_not_read_whole(tmp_path, monkeypatch):
    root, topic = _tree(tmp_path, monkeypatch)
    (root / "projects/acme/CLAUDE.md").write_bytes(b"# x\n@memory.md\n" + b"a" * (60 * 1024 * 1024))
    (root / "projects/acme/memory.md").write_text("- MEM-PROJECT\n")
    tracemalloc.start()
    out = spawn.upper_memory(str(topic), str(root))
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    assert "MEM-PROJECT" in out and "MEM-GLOBAL" in out
    assert peak < 5_000_000, f"peak {peak / 1e6:.0f} MB for a 60 MB CLAUDE.md"


def _returns(fn, s=5.0):
    out = {}
    t = threading.Thread(target=lambda: out.setdefault("v", fn()), daemon=True)
    t.start()
    t.join(s)
    assert not t.is_alive(), "upper_memory blocked"
    return out["v"]


def test_fifo_memory_does_not_hang(tmp_path, monkeypatch):
    root, topic = _tree(tmp_path, monkeypatch)
    os.mkfifo(root / "projects/acme/memory.md")
    assert "MEM-GLOBAL" in _returns(lambda: spawn.upper_memory(str(topic), str(root)))


def test_fifo_claude_md_does_not_hang(tmp_path, monkeypatch):
    root, topic = _tree(tmp_path, monkeypatch)
    (root / "projects/acme/CLAUDE.md").unlink()
    os.mkfifo(root / "projects/acme/CLAUDE.md")
    assert "MEM-GLOBAL" in _returns(lambda: spawn.upper_memory(str(topic), str(root)))


def test_symlink_loop_memory_does_not_raise(tmp_path, monkeypatch):
    root, topic = _tree(tmp_path, monkeypatch)
    m = root / "projects/acme/memory.md"
    m.symlink_to(m)
    assert "MEM-GLOBAL" in spawn.upper_memory(str(topic), str(root))

def test_a_missing_import_is_named_on_stderr(tmp_path, capsys):
    """engines.helper.imported_files: an import that no longer exists (memory renamed, archive moved) was
    left out with no message at all, while its docstring promises "the others are left out and named on
    stderr" - the turn started without its memory and nothing said why."""
    from maxxing.engines import helper
    cwd = tmp_path / "t"
    cwd.mkdir()
    (cwd / "CLAUDE.md").write_text("@gone.md\n", encoding="utf-8")
    assert helper.imported_files(str(cwd)) == []
    assert "import not found: gone.md" in capsys.readouterr().err
