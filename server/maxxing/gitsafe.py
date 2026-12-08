"""Git primitives shared by the Git page (gitview) and the Changes view (codediff). Standard library only: the turn
runner imports it to photograph repositories before and after a turn."""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


class GitError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


# A repository's own config can name programs git runs on a plain status / log / show (core.fsmonitor, signature
# checks, clean filters, diff drivers, hooks). Repositories found under the files root are not trusted (an extracted
# archive, a clone made by a turn): these settings are switched off on the command line, which wins over the repo.
SAFE_GIT = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "log.showSignature=false",
            "-c", "gpg.program=false", "-c", "gpg.ssh.program=false", "-c", "gpg.x509.program=false",
            "-c", "diff.external=", "-c", "core.quotepath=off",
            # an empty context line written as "" instead of " " would be skipped by the diff parser, every line
            # number after it shifted
            "-c", "diff.suppressBlankEmpty=false",
            # a submodule has its own config (.git/modules/<sub>/config: filters, fsmonitor) that the overrides
            # below never see: status / diff never look inside submodules
            "-c", "diff.ignoreSubmodules=all", "-c", "submodule.recurse=false",
            # attributes outside the tree (GIT_ATTR_SOURCE only replaces the worktree's .gitattributes)
            "-c", "core.attributesFile=/dev/null")
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"     # attributes read from it = none from the worktree


def _filter_overrides(repo: Path) -> dict[str, str]:
    """Neutral values for every filter driver (and diff textconv) git would see for this repo: every config scope
    (local, worktree via `extensions.worktreeConfig`, included files), as `GIT_CONFIG_COUNT/KEY/VALUE` environment
    variables for the git call (command scope, wins over the repo like `-c`; a `-c` argument is cut at its first
    `=`, a driver named `a=b` would stay live). `$GIT_DIR/info/attributes` is read whatever GIT_ATTR_SOURCE says:
    every driver it can name is neutralised here. Read before every call, never cached: whoever writes the config
    can put its modification time back, and a `.git` file (worktree, submodule) has no config to watch. A read
    that fails raises: no git call runs with filters this module could not list."""
    try:
        r = subprocess.run(["git", *SAFE_GIT, "-C", str(repo), "config", "--includes", "--list", "-z"],
                           capture_output=True, timeout=10,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1"})
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        raise GitError(500, "git_failed", f"git config could not be read: {e}") from e
    if r.returncode != 0:
        err = r.stderr.decode("utf-8", "replace").strip().splitlines() or ["git config failed"]
        raise GitError(500, "git_failed", f"git config could not be read: {err[-1][:300]}")
    filters: set[str] = set()
    diffs: set[str] = set()
    for entry in r.stdout.split(b"\0"):
        key = os.fsdecode(entry.split(b"\n", 1)[0])     # -z: "key\nvalue" (or "key" alone)
        if m := re.fullmatch(r"filter\.(.+)\.(clean|smudge|process|required)", key, re.S | re.I):
            filters.add(m.group(1))
        elif m := re.fullmatch(r"diff\.(.+)\.textconv", key, re.S | re.I):
            diffs.add(m.group(1))
    pairs = [(f"filter.{n}.{k}", v) for n in sorted(filters)
             for k, v in (("clean", "cat"), ("smudge", "cat"), ("process", ""), ("required", "false"))]
    pairs += [(f"diff.{n}.textconv", "cat") for n in sorted(diffs)]
    env = {"GIT_CONFIG_COUNT": str(len(pairs))}
    for i, (k, v) in enumerate(pairs):
        env[f"GIT_CONFIG_KEY_{i}"], env[f"GIT_CONFIG_VALUE_{i}"] = k, v
    return env
