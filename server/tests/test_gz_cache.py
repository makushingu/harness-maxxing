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
