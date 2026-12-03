"""`maxxing keys` - the Keys vault (Settings -> Keys) from scripts and sessions.

    maxxing keys list                     names, notes, exposed or not, files marked (never the values)
    maxxing keys get NAME                 print the value (exit 1 if missing)
    printf %s "$V" | maxxing keys set NAME [--note TEXT] [--no-expose] [--topics projects/a,projects/b/topics/c]
    maxxing keys delete NAME
    maxxing keys put-file NAME PATH|-     store a secret FILE (keystore, JSON, certificate; 1 byte to 1 MiB)
    maxxing keys get-file NAME [--output PATH] [--force]     its bytes on stdout (text only on a terminal), or in
                                          a new file of mode 600
    maxxing keys delete-file NAME
    maxxing keys check-set NAME "command" a health check: the command runs with the key as $NAME (exit 0 = it works);
                                          "" removes it. Owner only, never in an agent turn
    maxxing keys check [NAME] [--json]    run the checks now (all, or NAME); the server runs them once a day
    maxxing keys encrypt                  seal secrets.json on disk with systemd-creds (secrets.json.cred), as root
    maxxing keys decrypt                  back to a clear secrets.json (mode 600)

`set` reads the value from stdin (never from the command line, which `ps` shows). A new key is exposed
by default: every later Claude turn and shell job gets it as an environment variable. A new file is exposed
too, as an environment variable holding its PATH (see maxxing/vault_files.py). `--topics` limits a key or a file
to the sessions and jobs of these projects / topics (`--topics ""`: every topic again). In an agent's turn the
file commands are refused.
"""
from __future__ import annotations

import contextlib
import json
import os
import sys

from . import cli

VALUE_READ_MAX = 16384 * 4 + 4096      # bytes read by `set`: the vault's 16384 characters in UTF-8, plus blanks


TOPICS_HELP = ("give it only to the sessions and jobs of these projects / topics: comma-separated projects/NAME or "
               "projects/NAME/topics/NAME (\"\" = every topic again)")


def _topics(value: str | None) -> list[str] | None:
    return None if value is None else [t.strip() for t in value.split(",") if t.strip()]


def _scope(row: dict) -> str:
    """The scope shown by `list`: nothing for every topic, else the paths without their `projects/` and `topics/`."""
    return " ".join("[" + t.removeprefix("projects/").replace("/topics/", "/") + "]" for t in row.get("topics") or [])


def _configure(p) -> None:
    sub = p.add_subparsers(dest="action", required=True)
    ls = sub.add_parser("list", help="names and notes, never the values")
    ls.add_argument("--json", action="store_true")
    g = sub.add_parser("get", help="print a value")
    g.add_argument("name")
    s = sub.add_parser("set", help="create or update a key; the value is read from stdin")
    s.add_argument("name")
    s.add_argument("--note")
    s.add_argument("--no-expose", action="store_true", help="keep it out of the environment of sessions and jobs")
    s.add_argument("--topics", metavar="PATHS", help=TOPICS_HELP)
    d = sub.add_parser("delete", help="remove a key")
    d.add_argument("name")
    pf = sub.add_parser(
        "put-file", help="store a secret file (keystore, service-account JSON, certificate), 1 byte to 1 MiB",
        description="Store the bytes of PATH (or of stdin with -) in the Keys vault as NAME; an existing NAME is "
                    "replaced and keeps its note and its exposure. The file is kept in the state folder (mode 600), "
                    "never in the backup. A new file is exposed: every later Claude turn and shell job gets the "
                    "environment variable NAME holding the file's PATH (never its content).")
    pf.add_argument("name", help="capital letters, digits and _, starting with a letter (like a text key)")
    pf.add_argument("path", help="the file to store, or - to read it from stdin (1 MiB at most)")
    pf.add_argument("--note", help="a short note shown in Settings -> Keys (200 characters at most)")
    pf.add_argument("--no-expose", action="store_true",
                    help="do not export NAME (the file's path) to sessions and jobs; read it with get-file only")
    pf.add_argument("--topics", metavar="PATHS", help=TOPICS_HELP)
    gf = sub.add_parser("get-file", help="write a secret file to stdout, or to --output",
                        description="Write the bytes of the secret file NAME to stdout, or to a new file with "
                                    "--output. On a terminal only text is printed: redirect the output or use "
                                    "--output for a binary file.")
    gf.add_argument("name")
    gf.add_argument("-o", "--output", metavar="PATH", help="a new file of mode 600 instead of stdout")
    gf.add_argument("--force", action="store_true", help="with --output: overwrite an existing path")
    df = sub.add_parser("delete-file", help="remove a secret file")
    df.add_argument("name")
    cs = sub.add_parser("check-set", help="give a key a health check command (\"\" removes it)",
                        description="The command runs with the key in its environment as $NAME, 30 s at most; exit "
                                    "code 0 = the key works. The server runs it once a day and posts a notification "
                                    "when it fails (naming the agents that use the key). Example: "
                                    "maxxing keys check-set GITHUB_TOKEN 'curl -fsS -H \"Authorization: Bearer "
                                    "$GITHUB_TOKEN\" https://api.github.com/user'")
    cs.add_argument("name")
    cs.add_argument("command", help="a shell command, \"\" to remove the check")
    ck = sub.add_parser("check", help="run the keys' health checks now (all, or NAME)")
    ck.add_argument("name", nargs="?", default="")
    ck.add_argument("--json", action="store_true")
    sub.add_parser(
        "encrypt", help="seal the server's secrets on disk (systemd-creds: host key, and the TPM when there is one)",
        description="secrets.json (the Keys vault, the Claude, Telegram and GitHub tokens, the password hash) is "
                    "sealed into secrets.json.cred with systemd-creds, checked by decrypting it back, then the "
                    "clear file is removed. A copy of the file is useless without this machine's key; someone "
                    "who is root on this server still reads it. Tools reading secrets.json directly stop working: "
                    "use `maxxing keys get NAME`. Before moving the state folder to another server: decrypt.")
    sub.add_parser("decrypt", help="undo `encrypt`: a clear secrets.json (mode 600) again")


def _read_input(path: str, limit: int) -> bytes:
    """The bytes of a file or of stdin ("-"), at most limit + 1 (vault_files refuses a file over its size)."""
    if path == "-":
        return sys.stdin.buffer.read(limit + 1)
    with open(path, "rb") as f:
        return f.read(limit + 1)


def _printable(data: bytes) -> bool:
    """UTF-8 text without control characters other than tab and line breaks: safe to print on a terminal."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return not any((c < " " and c not in "\t\n\r") or "\x7f" <= c <= "\x9f" for c in text)


def _save(data: bytes, output: str, force: bool) -> int:
    """`data` into a temp file of output's folder (mode 600), then renamed to output: never a half-written file.
    Without `force` an existing output (a link included) is kept."""
    import tempfile
    folder = os.path.dirname(os.path.abspath(output))
    try:
        fd, tmp = tempfile.mkstemp(prefix=".maxxing-keys-", suffix=".tmp", dir=folder)
    except OSError as e:
        print(f"{output}: {e.strerror or e}", file=sys.stderr)
        return 1
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if not force:
            try:
                os.link(tmp, output)               # fails if output exists: no overwrite, no race
                return 0
            except FileExistsError:
                raise
            except OSError:                        # no hard links on this file system: check, then rename
                if os.path.lexists(output):
                    raise FileExistsError(output) from None
        os.replace(tmp, output)
    except FileExistsError:
        print(f"{output}: already exists (--force to overwrite)", file=sys.stderr)
        return 1
    except OSError as e:
        print(f"{output}: {e.strerror or e}", file=sys.stderr)
        return 1
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
    return 0


def _files(a) -> int:
    from . import vault, vault_files
    if a.action == "put-file":
        try:
            data = _read_input(a.path, vault_files.MAX_SIZE)
        except (OSError, ValueError) as e:                  # ValueError: a NUL byte in the path
            print(f"{a.path}: {getattr(e, 'strerror', None) or e}", file=sys.stderr)
            return 2
        existed = vault_files.exists(a.name)
        try:
            vault_files.put(a.name, data, filename=None if a.path == "-" else os.path.basename(a.path), note=a.note,
                            expose=False if a.no_expose else (None if existed else True), topics=_topics(a.topics))
        except vault.VaultError as e:
            print(f"{a.name}: {e}", file=sys.stderr)
            return 2
        print(f"{a.name} {'updated' if existed else 'created'} ({len(data)} bytes)")
        return 0
    if a.action == "get-file":
        data = vault_files.read(a.name)
        if data is None:
            hint = " (it is a text key: maxxing keys get)" if vault.get(a.name) is not None else " (Settings -> Keys)"
            print(f"{a.name}: no such file{hint}", file=sys.stderr)
            return 1
        if a.output:
            return _save(data, a.output, a.force)
        if sys.stdout.isatty() and not _printable(data):
            print(f"{a.name}: binary content, not printed on a terminal: use -o FILE or redirect the output "
                  f"(> FILE)", file=sys.stderr)
            return 2
        try:
            sys.stdout.buffer.write(data)
            sys.stdout.buffer.flush()
        except BrokenPipeError:                    # `| head`: the reader is gone; no traceback, like cat
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())   # the flush at exit fails quietly too
            return 141
        return 0
    if not vault_files.delete(a.name):
        hint = " (it is a text key: maxxing keys delete)" if vault.get(a.name) is not None else ""
        print(f"{a.name}: no such file{hint}", file=sys.stderr)
        return 1
    print(f"{a.name} deleted")
    return 0


def _sealing(a, agent: str) -> int:
    from . import config
    if agent:
        print(f"keys {a.action}: not available to an agent", file=sys.stderr)
        return 1
    if os.geteuid() != 0:
        print(f"keys {a.action}: run it as root (the key of systemd-creds belongs to root)", file=sys.stderr)
        return 1
    try:
        done = config.seal_secrets() if a.action == "encrypt" else config.unseal_secrets()
    except (config.SealError, config.SecretsUnreadable, OSError) as e:
        print(f"keys {a.action}: {e}\nNothing was changed.", file=sys.stderr)
        return 1
    if a.action == "encrypt":
        print(f"secrets sealed in {config.sealed_path()} (systemd-creds)" if done == "sealed"
              else f"already sealed: {config.sealed_path()}")
        for c in config.damaged_copies(config.secrets_path()):     # kept when secrets.json was damaged: not sealed
            print(f"warning: {c} is a copy of a damaged secrets.json, still in clear: compare it with the keys, "
                  "then delete it")
        print("Undo: maxxing keys decrypt. Before moving the state folder to another server: decrypt first.")
    else:
        print(f"secrets back in clear in {config.secrets_path()} (mode 600)" if done == "clear"
              else f"not sealed: {config.secrets_path()} is in clear (mode 600)")
    return 0


def _ago(at: float | None) -> str:
    import time
    if not at:
        return "never run"
    s = max(0, time.time() - at)
    return f"{int(s // 60)} min ago" if s < 3600 else f"{int(s // 3600)} h ago" if s < 172800 else f"{int(s // 86400)} d ago"


def _checks(a) -> int:
    from . import keychecks, vault
    if a.action == "check-set":
        try:
            vault.set_check(a.name, a.command)
        except vault.VaultError as e:
            print(f"{a.name}: {e}", file=sys.stderr)
            return 1 if e.code == "not_found" else 2
        print(f"{a.name}: check {'set (run it now: maxxing keys check ' + a.name + ')' if a.command.strip() else 'removed'}")
        return 0
    have = vault.checks()
    if a.name and a.name not in have:
        print(f"{a.name}: no check (maxxing keys check-set {a.name} \"command\")", file=sys.stderr)
        return 1
    res = [keychecks.run(n) for n in ([a.name] if a.name else sorted(have))]
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        for r in res:
            print(f"{r['name']:<32} {'ok    ' if r['ok'] else 'FAILED'}  {r['out']}")
        if not res:
            print("no key has a check (maxxing keys check-set NAME \"command\")")
    return 0 if all(r["ok"] for r in res) else 1


def _handler(a) -> int:
    from . import agent_guard, vault, vault_files
    agent = agent_guard.agent_turn()["path"]        # from the turn's own session, not its (changeable) environment
    if a.action in ("encrypt", "decrypt"):
        return _sealing(a, agent)
    if a.action in ("check-set", "check"):
        if agent:                                   # a check runs a command with the owner's key and rights
            print(f"keys {a.action}: not available to an agent", file=sys.stderr)
            return 1
        return _checks(a)
    if agent:
        from . import agents
        mine = set(agents.load(agent)["keys"] if agents.exists(agent) else [])
    if a.action == "list":
        if agent:                                   # an agent sees its own text keys only, never a file (like get)
            rows = [{**r, "kind": "text"} for r in vault.list_secrets() if r["name"] in mine]
        else:
            rows = [{**r, "kind": "text"} for r in vault.list_secrets()] + \
                [{**r, "kind": "file"} for r in vault_files.list_files()]
        rows.sort(key=lambda r: r["name"])
        if a.json:
            fields = {"text": ("name", "note", "expose", "topics", "updated", *(() if agent else ("check",))),
                      "file": ("name", "note", "expose", "topics", "updated", "filename", "size", "sha256")}
            print(json.dumps([{**{k: r[k] for k in fields[r["kind"]] if k in r}, "kind": r["kind"]} for r in rows], indent=2))
        for r in [] if a.json else rows:
            c = r.get("check") if not agent else None
            state = "" if not c else f"[check {'never run' if c['ok'] is None else 'ok' if c['ok'] else 'FAILED'}" \
                + (f", {_ago(c['at'])}]" if c["at"] else "]")
            print(f"{r['name']:<40} {'env' if r['expose'] else '   '} {'file' if r['kind'] == 'file' else '    '}  "
                  f"{' '.join(x for x in (_scope(r), r['note'], state) if x)}")
        return 0
    if agent:
        # a turn of an agent: only its own keys, read-only; never a file (those never reach an agent). A speed bump against injected orders (the real limit is
        # its permission mode and approvals), so a message saying "run maxxing keys get" gets nothing.
        if a.action != "get" or a.name not in mine:
            print(f"{a.name}: not available to this agent (its Keys setting)", file=sys.stderr)
            return 1
    if a.action in ("put-file", "get-file", "delete-file"):
        return _files(a)
    if a.action == "get":
        v = vault.get(a.name)
        if v is None:
            if vault_files.exists(a.name):
                print(f"{a.name}: is a secret file, not a text key: maxxing keys get-file {a.name} -o FILE",
                      file=sys.stderr)
            else:
                print(f"{a.name}: no such key (Settings -> Keys)", file=sys.stderr)
            return 1
        print(v, end="" if v.endswith("\n") else "\n")
        return 0
    if a.action == "set":
        data = sys.stdin.buffer.read(VALUE_READ_MAX + 1)   # bounded: `< /dev/zero` or a huge pipe is refused, not loaded
        if len(data) > VALUE_READ_MAX:
            print(f"{a.name}: value must be 1 to 16384 characters", file=sys.stderr)
            return 2
        try:
            raw = data.decode("utf-8")
        except UnicodeDecodeError:
            print(f"{a.name}: the value is not UTF-8 text (a binary secret: maxxing keys put-file {a.name} PATH)",
                  file=sys.stderr)
            return 2
        value = raw.strip()
        if "\n" in value and raw.rstrip(" \t\r").endswith("\n"):
            value += "\n"          # a multi-line value (PEM, SSH key) keeps its final line break: OpenSSH wants it
        if not value:
            print("the value is read from stdin: printf %s \"$VALUE\" | maxxing keys set NAME", file=sys.stderr)
            return 2
        existed = vault.get(a.name) is not None
        try:
            vault.put(a.name, value, note=a.note, expose=False if a.no_expose else (None if existed else True),
                      topics=_topics(a.topics))
        except vault.VaultError as e:
            print(f"{a.name}: {e}", file=sys.stderr)
            return 2
        print(f"{a.name} {'updated' if existed else 'created'}")
        return 0
    if not vault.delete(a.name):
        if vault_files.exists(a.name):
            print(f"{a.name}: is a secret file, not a text key: maxxing keys delete-file {a.name}", file=sys.stderr)
        else:
            print(f"{a.name}: no such key", file=sys.stderr)
        return 1
    print(f"{a.name} deleted")
    return 0


cli.register("keys", "the Keys vault: list, get, set (value from stdin), delete, put-file, get-file, delete-file, check-set, check, encrypt, decrypt", _configure, _handler)
