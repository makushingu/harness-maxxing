"""`python -m maxxing.engines <id> [args]`: the helper of an engine (docs/dev/ENGINES.md, "The helper protocol"),
whichever folder its module lives in (this package or the workspace's `engines/`)."""
from __future__ import annotations

import sys

from maxxing import engines


def main(argv: list[str]) -> int:
    if not argv:
        sys.stderr.write("usage: python -m maxxing.engines <engine id> [--version]\n")
        return 2
    mod = engines.module(argv[0])
    if mod is None or not hasattr(mod, "main"):
        why = engines.problems().get(argv[0]) or "no such engine, or it has no helper"
        sys.stderr.write(f"harness: the engine {argv[0]} cannot be started: {why}\n")
        return 2
    return int(mod.main(argv[1:]) or 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
