from __future__ import annotations

import sys
import threading
from pathlib import Path

from maxxing import app


def test_gzipped_cache_is_safe_across_threads(tmp_path: Path, monkeypatch):
    """_gzipped runs in worker threads: concurrent calls must never break on the shared cache."""
    monkeypatch.setattr(app, "_gz_cache", {})
    files = []
    for i in range(40):
        f = tmp_path / f"f{i}.json"
        f.write_bytes(b"x")
        files.append(f)
    errors: list[BaseException] = []
    start = threading.Barrier(8)

    def work(n: int) -> None:
        start.wait()
        try:
            for r in range(300):
                assert app._gzipped(files[(n * 7 + r) % len(files)]) is not None
        except BaseException as e:   # noqa: BLE001 - the test reports any failure of a worker
            errors.append(e)

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=work, args=(n,)) for n in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    finally:
        sys.setswitchinterval(old)
    assert not errors, errors[0]


def test_gzipped_cache_holds_the_emoji_data_and_index(tmp_path: Path, monkeypatch):
    """8 languages x 2 emoji files + index.html = 17 entries: none is compressed twice."""
    monkeypatch.setattr(app, "_gz_cache", {})
    calls: list[int] = []
    real = app.gzip.compress
    monkeypatch.setattr(app.gzip, "compress", lambda data, level=9: calls.append(1) or real(data, level))
    emoji = []
    for lang in ("de", "en", "es", "fr", "it", "ja", "pt", "zh"):
        for name in ("data.json", "messages.json"):
            f = tmp_path / "emojibase" / lang / name
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("{}")
            emoji.append(f)
    index = tmp_path / "index.html"
    index.write_text("<!doctype html>")
    for f in [*emoji, index]:
        assert app._gzipped(f) is not None
    assert len(calls) == 17
    assert app._gzipped(emoji[0]) is not None
    assert app._gzipped(index) is not None
    assert len(calls) == 17
