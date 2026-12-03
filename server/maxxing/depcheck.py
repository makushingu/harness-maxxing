"""Dependency and tooling checks for `maxxing doctor`: known vulnerabilities in the installed lockfiles (OSV),
Claude Code behind its latest release, and the size of the skill listing Claude Code puts in every prompt.

Network calls only on demand (`maxxing doctor --deps` for OSV; the Claude Code release check follows the doctor's
`--offline`). Standard library only: the CLI stays fast.
"""
from __future__ import annotations

import json
import re
import time
import tomllib
from pathlib import Path

from . import config

OSV_BATCH = "https://api.osv.dev/v1/querybatch"
CLAUDE_LATEST = "https://registry.npmjs.org/@anthropic-ai/claude-code/latest"
CLAUDE_TAGS = "https://registry.npmjs.org/-/package/@anthropic-ai/claude-code/dist-tags"
ANSWER_MAX = 8 * 1024 * 1024        # an OSV batch of 500 packages is well under 1 MB


def _read_json(r, timeout: float):
    """urlopen's timeout counts per socket read: a server dribbling a byte now and then never ends, and a huge answer
    is all read in memory. Read by blocks, at most ANSWER_MAX bytes, within 3 x timeout overall."""
    deadline = time.monotonic() + 3 * timeout
    read = getattr(r, "read1", None) or r.read
    out = bytearray()
    while b := read(1 << 16):
        out += b
        if len(out) > ANSWER_MAX:
            raise ValueError("the answer is too large")
        if time.monotonic() > deadline:
            raise TimeoutError("the answer took too long")
    return json.loads(out)


def _post_json(url: str, body: dict, timeout: float = 30) -> dict:
    import urllib.request
    req = urllib.request.Request(url, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return _read_json(r, timeout)


def _get_json(url: str, timeout: float = 6) -> dict:
    import urllib.request
    with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/json"}),
                                timeout=timeout) as r:
        return _read_json(r, timeout)


# ---- installed packages --------------------------------------------------------------------
def python_packages(lock: Path) -> list[tuple[str, str]]:
    try:
        data = tomllib.loads(lock.read_text())
    except (OSError, ValueError):
        return []
    return [(p["name"], p["version"]) for p in data.get("package", [])
            if "version" in p and (p.get("source") or {}).get("registry")]


def npm_packages(lock: Path) -> list[tuple[str, str]]:
    try:
        data = json.loads(lock.read_text())
    except (OSError, ValueError, RecursionError):
        return []
    pkgs = data.get("packages") if isinstance(data, dict) else None
    out = set()
    for key, v in (pkgs if isinstance(pkgs, dict) else {}).items():
        if key.startswith("node_modules/") and isinstance(v, dict) and v.get("version") and not v.get("link"):
            out.add((key.rsplit("node_modules/", 1)[-1], v["version"]))
    return sorted(out)


def lockfiles() -> list[tuple[str, str, Path]]:
    """(label, ecosystem, lockfile) of what this install runs."""
    return [("server", "PyPI", config.CODE / "server" / "uv.lock"),
            ("web", "npm", config.CODE / "web" / "package-lock.json"),
            ("video tools", "npm", config.STATE / "tools" / "remotion" / "package-lock.json")]


def osv_scan(timeout: float = 30) -> dict:
    """-> {"checked": n, "vulnerable": [{"where", "ecosystem", "name", "version", "ids"}]}. Raises on network errors."""
    queries: list[tuple[str, str, str, str]] = []
    for where, eco, lock in lockfiles():
        pkgs = python_packages(lock) if eco == "PyPI" else npm_packages(lock)
        queries += [(where, eco, n, v) for n, v in pkgs]
    return {"checked": len(queries), "vulnerable": osv_query(queries, timeout)}


def osv_query(queries: list[tuple[str, str, str, str]], timeout: float = 30) -> list[dict]:
    """(where, ecosystem, name, version) -> [{"where", "ecosystem", "name", "version", "ids"}] of the vulnerable ones."""
    found = []
    for i in range(0, len(queries), 500):
        chunk = queries[i:i + 500]
        res = _post_json(OSV_BATCH, {"queries": [{"package": {"ecosystem": e, "name": n}, "version": v}
                                                 for _, e, n, v in chunk]}, timeout)
        for (where, eco, name, version), r in zip(chunk, res.get("results") or []):
            if r.get("vulns"):
                found.append({"where": where, "ecosystem": eco, "name": name, "version": version,
                              "ids": [x.get("id") for x in r["vulns"]][:5]})
    return found


# ---- Claude Code ---------------------------------------------------------------------------
def _vtuple(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d{1,9}", v)[:3])


def _npm_field(url: str, key: str, timeout: float) -> str | None:
    try:
        v = _get_json(url, timeout).get(key)
        return v if isinstance(v, str) else None
    except Exception:  # noqa: BLE001 - offline: no opinion
        return None


def claude_latest(timeout: float = 6) -> str | None:
    return _npm_field(CLAUDE_LATEST, "version", timeout)


def claude_stable(timeout: float = 6) -> str | None:
    """The npm `stable` dist-tag of Claude Code (a release already out for some days), or None offline."""
    return _npm_field(CLAUDE_TAGS, "stable", timeout)


def claude_behind(installed: str, latest: str | None) -> int:
    """Patch releases between the installed and the latest version (0 = up to date or unknown)."""
    if not latest:
        return 0
    a, b = _vtuple(installed), _vtuple(latest)
    if len(a) < 3 or len(b) < 3 or a >= b:
        return 0
    return b[2] - a[2] if a[:2] == b[:2] else max(1, b[2])


# ---- skill listing -------------------------------------------------------------------------
_DESC = re.compile(r"^description:\s*(.+?)(?=^[\w-]+:|^---)", re.S | re.M)


def last_listing(projects: Path, files: int = 40, lines: int = 400) -> dict | None:
    """The skill list Claude Code really sent at the start of the newest sessions (its `skill_listing` attachment in
    the transcripts of `projects`) -> {"count", "chars", "dropped": [names listed without their description]}, or None.
    The skills set to "name-only" in skillOverrides (~/.claude/settings.json) are not counted as dropped."""
    def mtime(f: Path) -> float:                     # a transcript removed meanwhile, a broken link: last, not fatal
        try:
            return f.stat().st_mtime
        except OSError:
            return 0.0
    try:
        logs = sorted(projects.glob("*/*.jsonl"), key=mtime, reverse=True)[:files]
    except OSError:
        return None
    try:
        over = json.loads((projects.parent / "settings.json").read_text()).get("skillOverrides") or {}
    except (OSError, ValueError, AttributeError, RecursionError):
        over = {}
    if not isinstance(over, dict):                   # a list or a text there: no override, not every transcript skipped
        over = {}
    for f in logs:
        try:
            with f.open(encoding="utf-8", errors="replace") as fh:
                for _, line in zip(range(lines), fh):
                    if '"skill_listing"' not in line:
                        continue
                    try:                             # one truncated or too deep line: the next ones still count
                        att = json.loads(line).get("attachment") or {}
                        text = att.get("content")
                    except (ValueError, AttributeError, RecursionError):
                        continue
                    if att.get("type") != "skill_listing" or not text or not isinstance(text, str):
                        continue
                    entries = [x[2:] for x in text.splitlines() if x.startswith("- ")]
                    dropped = [x.split(" (")[0] for x in entries
                               if ": " not in x and over.get(x.split(" (")[0]) != "name-only"]
                    return {"count": len(entries), "chars": len(text), "dropped": dropped}
        except (OSError, ValueError, AttributeError):
            continue
    return None


def skill_listing(roots: list[Path]) -> dict:
    """Skills Claude Code lists in every prompt from these folders -> {"count", "chars"} (name + description)."""
    count = chars = 0
    for root in roots:
        try:
            files = sorted(root.glob("*/SKILL.md"))
        except OSError:
            continue
        for f in files:
            try:
                head = f.read_text(errors="replace")[:6000]
            except OSError:
                continue
            if re.search(r"^disable-model-invocation:\s*['\"]?true", head.split("\n---", 1)[0], re.M | re.I):
                continue                                    # only started by /name: not in the listing
            m = _DESC.search(head)
            count += 1
            chars += len(f.parent.name) + (len(" ".join(m.group(1).split())) if m else 0)
    return {"count": count, "chars": chars}
