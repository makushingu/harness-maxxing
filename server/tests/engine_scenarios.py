"""What every engine must do, as plain functions: ONE set of scenarios for every engine (docs/dev/ENGINES.md, section 5).

No pytest in here: `tests/test_engine_conformance.py` runs the scenarios for the shipped engines and the templates, and
`maxxing engines test <id-or-path>` runs them for an engine of the user's, from a terminal, on a server that has no
test tools. Each scenario drives the engine's DRIVER the way the turn runner does (launch -> a real subprocess -> the
driver's commands on its stdin -> the driver's stream of Harness events) against the engine's fake CLI (or fake model),
and for what needs the whole of Harness (the journal, the cost of a session, a lost thread) through the runner, in
an isolated state and workspace.

AN ENGINE UNDER TEST IS A DICT (`eng`):
  id           the engine's id (a key of engines.CAPS)
  setup(mx, mp)  sets the environment its fake needs (its binary variable, the fake's folder...) with `mp`
               (a monkeypatch, or `Patch` below); `mx` is {state, ws, files, tmp}
  activate(mx) what makes the engine ready for a turn (a key in the vault, `config.engine`)
  plain        a prompt that makes a turn WITHOUT tools; tool: one that makes a tool call; slow: a turn that lasts
               until it is interrupted
  tool_kinds   the kinds of tools the `tool` prompt calls (a subset of contract.TOOL_KINDS)
  tool_names   optional: the names its CLI gives the tools the `tool` prompt calls, as they must reach the journal
               (needed when they are also the reference engine's names: `Write`, `Bash`...)
  cost_kind    what its results declare (reported | estimated | none)
  interrupted  the stop reasons its result may give after an interrupt
  shell        how a prompt makes the fake run a REAL shell command (a format with `{cmd}`; its output comes back in
               the answer); None = the engine has no shell tool to prove the walls with: that scenario is reported as
               "not applicable"
  calls(mx)    the invocations of the CLI the fake recorded, [{argv, prompt?...}]; None = it records nothing (the
               scenarios then prove less: a resume is not seen by the fake, only by the results)
  resumed(c)   True when invocation `c` goes on in an existing thread
  per_message  True (default) when every message is its own run of the CLI; False when one process serves a whole
               conversation (Claude Code)
  forget(eng)  makes the CLI forget every thread it knew (the fake answers "unknown thread" on resume); None = it
               cannot: the lost-thread scenarios are "not applicable"

HOW AN OUTSIDE ENGINE DECLARES ITSELF: `conformance.json` next to its `engine.py` (`load()` below turns it into this
dict; docs/dev/engine-template/conformance.json is the model). A scenario an engine cannot do is reported as "not
applicable: <why>", never silently dropped.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from contextlib import contextmanager
from pathlib import Path

from maxxing import config, engines, vault
from maxxing.engines import contract as C

TESTS = Path(__file__).resolve().parent
ENV_VAR = "MAXXING_ENGINE_CONFORMANCE"      # os.pathsep-separated: engine folders or conformance.json files


class NotApplicable(Exception):
    """A scenario this engine cannot do (its CAPS or its declaration say so): reported with the reason."""


class Patch:
    """The part of pytest's monkeypatch the scenarios use, for a run without pytest."""

    def __init__(self) -> None:
        self.undo_log: list = []

    def setenv(self, name: str, value: str) -> None:
        self.undo_log.append((os.environ.get, name, os.environ.get(name)))
        os.environ[name] = str(value)

    def setattr(self, obj, name: str, value) -> None:
        self.undo_log.append((None, (obj, name), getattr(obj, name)))
        setattr(obj, name, value)

    def undo(self) -> None:
        for kind, key, old in reversed(self.undo_log):
            if kind is None:
                setattr(key[0], key[1], old)
            elif old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        self.undo_log.clear()


# env a test server needs so that nothing leaves the temporary folder (the same list as tests/conftest.py)
ISOLATION = {"MAXXING_SPAWN": "direct", "MAXXING_SYSTEM_TZ": "0", "MAXXING_SANDBOX_CHECK": "0",
             "MAXXING_AUTH_CHECK": "0", "MAXXING_CLAUDE_UPDATE": "0", "MAXXING_LICENSE_PING": "0",
             "MAXXING_CRON_TICK": "0", "MAXXING_SESSION_MAINTENANCE": "0", "MAXXING_SHORT_TITLES": "0",
             "MAXXING_SEARCH_LOOP": "0", "MAXXING_PRWATCH_LOOP": "0", "MAXXING_TASK_SETTLE_S": "1",
             "MAXXING_WARM_IDLE_S": "0"}


def isolate(tmp: Path, patch) -> dict:
    """A state, a workspace and a files root of their own under `tmp`, the real ones untouched (what the `mx` fixture
    of conftest.py does for pytest)."""
    state, ws, files = tmp / "state", tmp / "ws", tmp / "files"
    for d in (state, ws, files):
        d.mkdir(parents=True, exist_ok=True)
    patch.setattr(config, "STATE", state)
    patch.setenv("MAXXING_STATE", str(state))
    patch.setenv("MAXXING_CRONTAB_FILE", str(tmp / "crontab"))
    for k, v in ISOLATION.items():
        patch.setenv(k, v)
    if not os.environ.get("MAXXING_CLAUDE_BIN"):
        patch.setenv("MAXXING_CLAUDE_BIN", "/bin/false")      # nothing here talks to Claude Code
    config.save_config({"workspace": str(ws), "files_root": str(files), "upload_min_free_mb": 0})
    return {"state": state, "ws": ws, "files": files, "tmp": tmp, "fake_dir": tmp / "fake-claude"}


# ---- declaring an engine ------------------------------------------------------------------------------------------
def calls_of(folder: str):
    """`calls(mx)` for a fake that appends one JSON line per invocation to <tmp>/<folder>/calls.jsonl."""
    def calls(mx) -> list[dict]:
        try:
            return [json.loads(x) for x in (mx["tmp"] / folder / "calls.jsonl").read_text().splitlines()]
        except OSError:
            return []
    return calls


def forget_by_marker(folder: str):
    """`forget(eng)` for a fake that answers "unknown thread" on every resume once <tmp>/<folder>/forget exists."""
    def forget(eng) -> None:
        d = eng["mx"]["tmp"] / folder
        d.mkdir(parents=True, exist_ok=True)
        (d / "forget").write_text("1")
    return forget


KEYS = {"id", "plain", "tool", "slow", "tool_kinds", "cost_kind", "interrupted", "shell", "calls", "resumed_argv",
        "forget", "binary_env", "cli", "env", "provider", "per_message", "engine", "tool_names"}


def forget_hook(spec, fake: str):
    if not spec:
        return None
    return forget_by_deleting(spec[7:]) if spec.startswith("delete:") else forget_by_marker(fake)


def load(where: str | Path) -> dict:
    """The engine description of an engine FOLDER or of its `conformance.json`:

        {"id": "acme",                              the engine's id (its module's ID)
         "binary_env": "MAXXING_ACME_BIN",          the variable its `binary()` reads, set to `cli` (a fake CLI)
         "cli": "fake_acme.py",                     the fake CLI, relative to the folder (made executable)
         "env": {"FAKE_ACME_DIR": "{fake}"},        more variables: {fake} = a folder for the fake (writable in the
                                                    walls), {engine} = the folder the engine runs from, {tmp}
         "provider": "openrouter",                  the key provider to fill (default: the first of its PROVIDERS)
         "plain": "hello", "tool": "TOOL please", "slow": "SLOW work",
         "tool_kinds": ["write"], "cost_kind": "reported", "interrupted": ["interrupted"],
         "tool_names": ["create"],                  optional: the tools' own names (see `tool_names` above)
         "shell": "SHELL: {cmd}",                   or null: no shell tool
         "calls": "calls.jsonl",                    in {fake}; or null: the fake records nothing
         "resumed_argv": "--resume",                a resumed call has this in its argv
         "forget": "forget" | "delete:GLOB" | null, how the CLI loses its threads: a file `forget` of {fake} the fake
                                                    looks for, or the files GLOB (under the state folder) names; null: it
                                                    cannot
         "per_message": true}

    The whole folder is copied into the temporary workspace's `engines/<id>/`, the way a user installs it."""
    p = Path(where).resolve()
    f = p / "conformance.json" if p.is_dir() else p
    try:
        d = json.loads(f.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"{f}: cannot be read ({e})") from e
    if unknown := set(d) - KEYS:
        raise ValueError(f"{f}: unknown key(s) {sorted(unknown)}")
    if missing := {"id", "plain", "tool", "slow", "tool_kinds", "cost_kind", "interrupted"} - set(d):
        raise ValueError(f"{f}: missing {sorted(missing)}")
    src, fake = f.parent, f"fake-{d['id']}"

    def fill(v: str, mx: dict) -> str:
        return v.replace("{fake}", str(mx["tmp"] / fake)).replace("{tmp}", str(mx["tmp"])).replace(
            "{engine}", str(mx["ws"] / "engines" / d["id"]))

    def setup(mx, mp) -> None:
        dest = mx["ws"] / "engines" / d["id"]
        shutil.copytree(src, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        (mx["tmp"] / fake).mkdir(exist_ok=True)
        if d.get("cli"):
            cli = dest / d["cli"]
            cli.chmod(cli.stat().st_mode | 0o111)
            mp.setenv(d["binary_env"], str(cli))
        for k, v in (d.get("env") or {}).items():
            mp.setenv(k, fill(str(v), mx))
        mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / fake))
        engines.reload()

    def activate(mx) -> None:
        provider = d.get("provider") or (getattr(engines.module(d["id"]), "PROVIDERS", ()) or ("",))[0]
        vault.put("MY_CONFORMANCE_KEY", "sk-test")
        if provider:
            config.update_config(providers={provider: {"key": "MY_CONFORMANCE_KEY"}}, engine=d["id"])
        else:
            config.update_config(engine=d["id"])

    argv = d.get("resumed_argv")
    return {"id": d["id"], "setup": setup, "activate": activate, "plain": d["plain"], "tool": d["tool"],
            "slow": d["slow"], "tool_kinds": set(d["tool_kinds"]), "cost_kind": d["cost_kind"],
            "interrupted": tuple(d["interrupted"]), "shell": d.get("shell"),
            "calls": calls_of(fake) if d.get("calls", "calls.jsonl") else None,
            "resumed": (lambda c: argv in c["argv"]) if argv else (lambda c: False),
            "forget": forget_hook(d.get("forget", "forget"), fake),
            "per_message": d.get("per_message", True), "tool_names": set(d.get("tool_names") or ()),
            "source": str(src)}


def forget_by_deleting(pattern: str):
    """`forget(eng)` for an engine whose threads are files of its own: delete what `pattern` (a glob under the
    state folder) matches."""
    def forget(eng) -> None:
        for f in eng["mx"]["state"].glob(pattern):
            f.unlink()
    return forget


def declared(extra: str = "") -> list[dict]:
    """The engines named by $MAXXING_ENGINE_CONFORMANCE (and `extra`), described by their conformance.json."""
    paths = [x for x in (os.environ.get(ENV_VAR, "") + os.pathsep + extra).split(os.pathsep) if x.strip()]
    return [load(x) for x in paths]


# ---- driving a driver like the runner does ------------------------------------------------------------------------
class Proc:
    """One process of an engine: `driver.launch`, its first line, then the driver's commands; its output through the
    driver's stream."""

    def __init__(self, eng: dict, **spec):
        self.driver = eng["driver"]
        self.spec = C.TurnSpec(session="conformance", cwd=eng["cwd"], mcp_strict=True,
                               **{"thread": str(uuid.uuid4()), "fresh": True, **spec})
        plan = self.driver.launch(self.spec)
        self.p = subprocess.Popen(plan.argv, cwd=plan.cwd, env=plan.env, stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                  start_new_session=True)
        self.events: list[dict] = []
        self.err: list[str] = []
        self.lock = threading.Condition()
        self.stream = self.driver.stream()
        threading.Thread(target=self._read, daemon=True).start()
        threading.Thread(target=lambda: self.err.extend(self.p.stderr), daemon=True).start()
        if plan.first:
            self.send(plan.first)

    def _read(self) -> None:
        for line in self.p.stdout:
            if line.strip():
                evs = self.stream.feed(line.strip())
                with self.lock:
                    self.events += evs
                    self.lock.notify_all()
        with self.lock:
            self.lock.notify_all()

    def send(self, line: str) -> None:
        self.p.stdin.write(line)
        self.p.stdin.flush()

    def say(self, text: str) -> None:
        self.send(self.driver.encode_message(text))

    def wait(self, pred, timeout: float = 30.0):
        end = time.time() + timeout
        with self.lock:
            while True:
                hit = pred(self.events)
                if hit:
                    return hit
                left = end - time.time()
                if left <= 0:
                    raise AssertionError(f"not in time; events: {[e['type'] for e in self.events]}; "
                                         f"stderr: {''.join(self.err)[-300:]}")
                self.lock.wait(min(left, 0.5))

    def results(self, n: int):
        return self.wait(lambda evs: [e for e in evs if e["type"] == "result"] if
                         len([e for e in evs if e["type"] == "result"]) >= n else None)

    def finish(self) -> int:
        """End of input: the running turn ends, the process exits."""
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            rc = self.p.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.p.kill()
            raise
        time.sleep(0.1)
        return rc

    def kill(self) -> None:
        if self.p.poll() is None:
            self.p.kill()


def _start(eng: dict, **spec) -> Proc:
    pr = Proc(eng, **spec)
    eng["procs"].append(pr)
    return pr


def _types(evs) -> list[str]:
    return [e["type"] for e in evs]


def _valid(evs: list[dict]) -> None:
    for e in evs:
        assert C.check(e) == "", e


def _need(eng: dict, cap: str) -> None:
    if not engines.caps(eng["id"]).get(cap):
        raise NotApplicable(f"CAPS say {cap} is not supported")


def _key(eng: dict) -> None:
    """What the engine needs to answer (a key selected for its provider), without making it the active engine."""
    eng["activate"](eng["mx"])
    config.update_config(engine=engines.DEFAULT)


def _calls(eng: dict) -> list[dict] | None:
    return eng["calls"](eng["mx"]) if eng.get("calls") else None


def _walls_available() -> None:
    if not shutil.which("bwrap") or not shutil.which("socat"):
        raise NotApplicable("bubblewrap and socat are not installed on this machine")


# ---- through the runner: a session on a server of its own ------------------------------------------------------------
def _wait(pred, timeout: float = 20.0):
    end = time.time() + timeout
    while time.time() < end:
        if v := pred():
            return v
        time.sleep(0.1)
    raise AssertionError("condition not met in time")


@contextmanager
def session_client(eng: dict):
    """A signed-in client of a Harness app on the isolated state, and the path of a topic to start sessions in."""
    from fastapi.testclient import TestClient

    from maxxing import security
    from maxxing.app import create_app
    security.set_password("correct horse battery")
    with TestClient(create_app()) as c:
        c.cookies.set(security.COOKIE, security.make_cookie())
        c.headers["X-Maxxing"] = "1"
        try:
            assert c.post("/api/workspace/projects", json={"name": "acme"}).status_code == 200
            r = c.post("/api/workspace/projects/acme/topics", json={"name": "blog", "description": "The blog"})
            assert r.status_code == 200, r.text
            yield c, r.json()["path"]
        finally:
            for s in c.get("/api/sessions").json():
                if s["state"] == "running":
                    c.post(f"/api/sessions/{s['id']}/stop")


def _idle(c, sid: str, turns: int = 0) -> dict:
    def done():
        s = c.get(f"/api/sessions/{sid}").json()
        return s if s["state"] != "running" and s["queue"] == 0 and s["turns"] >= turns else None
    return _wait(done)


def _served(c, sid: str) -> list[dict]:
    out, frm = [], 0
    while True:
        r = c.get(f"/api/sessions/{sid}/events", params={"from": frm}).json()
        out += r["events"]
        if r["next"] == frm or not r.get("more"):
            return out
        frm = r["next"]


# ---- 1. a plain turn ----------------------------------------------------------------------------------------------
def a_plain_turn_starts_says_and_ends_with_one_result(eng):
    _key(eng)
    pr = _start(eng)
    pr.say(eng["plain"])
    (res,) = pr.results(1)
    assert pr.finish() == 0
    evs = pr.events
    _valid(evs)
    assert _types(evs).count("result") == 1 and evs[-1] is res
    assert "init" in _types(evs) and _types(evs).index("init") < _types(evs).index("assistant") < _types(evs).index("result")
    assert res["ok"] and res["stop_reason"] == "done" and isinstance(res["model"], str)
    assert set(res["usage"]) == set(C.USAGE_KEYS) and sum(res["usage"].values()) > 0
    assert res["cost_kind"] == eng["cost_kind"]
    cost = res.get("cost_usd", res.get("thread_cost_total"))   # this turn's, or the thread's running total
    if eng["cost_kind"] == "none":                             # an engine that cannot say a cost says none, never 0
        assert cost is None
    else:
        assert isinstance(cost, float) and cost > 0
    init = next(e for e in evs if e["type"] == "init")
    assert init["engine"] == eng["id"] and init["cwd"]


# ---- 2. a tool call -----------------------------------------------------------------------------------------------
def a_tool_call_has_a_kind_canonical_input_and_its_result(eng):
    _key(eng)
    pr = _start(eng)
    pr.say(eng["tool"])
    pr.results(1)
    pr.finish()
    _valid(pr.events)
    uses = [e for e in pr.events if e["type"] == "tool_use"]
    assert uses and {u["kind"] for u in uses} <= set(C.TOOL_KINDS) and eng["tool_kinds"] <= {u["kind"] for u in uses}
    for u in uses:                                         # the engine's own name, the canonical fields of its kind
        assert u["name"] and u["id"] and u["summary"]
        if u["kind"] in C.INPUT_FIELDS and u["kind"] in ("shell", "read", "write", "edit"):
            field = "command" if u["kind"] == "shell" else "file_path"
            assert field in u["input"], u
        if u["kind"] in C.WRITE_KINDS:
            assert u["paths"] and all(p.startswith("/") for p in u["paths"]), u
    results = {e["tool_use_id"]: e for e in pr.events if e["type"] == "tool_result"}
    for u in uses:
        assert u["id"] in results and results[u["id"]]["is_error"] is False
    assert all(_types(pr.events).index("tool_use") < i for i, e in enumerate(pr.events) if e["type"] == "tool_result")


# ---- 3. a second message goes on in the same thread ---------------------------------------------------------------
def a_second_message_goes_on_in_the_same_thread(eng):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng)
    pr.say(eng["plain"])
    pr.results(1)
    pr.say(eng["plain"] + " again")
    first, second = pr.results(2)
    assert pr.finish() == 0
    _valid(pr.events)
    assert first["ok"] and second["ok"]
    # the same process, the same thread: the engine's own record shows the second turn resumed the first
    calls = _calls(eng)
    if calls is not None and eng["per_message"]:
        assert len(calls) == 2 and not eng["resumed"](calls[0]) and eng["resumed"](calls[1])
    elif "thread_cost_total" in second:
        assert second["thread_cost_total"] > first["thread_cost_total"]      # the running total of ONE thread
    # and a new process (the next message of the session, after the runner closed the first) resumes it too
    again = _start(eng, thread=pr.spec.thread, fresh=False)
    again.say(eng["plain"] + " third")
    (third,) = again.results(1)
    assert again.finish() == 0 and third["ok"]


# ---- 4. a thread that is gone / a thread that is already there ----------------------------------------------------
def a_lost_thread_is_told_to_the_runner_before_any_event(eng):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng, thread=str(uuid.uuid4()), fresh=False)
    pr.say(eng["plain"])
    rc = pr.finish()
    time.sleep(0.2)
    assert rc != 0 and "init" not in _types(pr.events)
    assert pr.driver.start_failure(rc, "".join(pr.err), [e for r in pr.events if r["type"] == "result"
                                                          for e in r.get("errors") or []]) == "thread_lost"


def a_new_thread_that_already_exists_is_told_too(eng):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng)
    pr.say(eng["plain"])
    pr.results(1)
    assert pr.finish() == 0
    dup = _start(eng, thread=pr.spec.thread, fresh=True)
    dup.say(eng["plain"])
    rc = dup.finish()
    time.sleep(0.2)
    assert rc != 0 and "init" not in _types(dup.events)
    assert dup.driver.start_failure(rc, "".join(dup.err), []) == "thread_exists"
    assert pr.driver.start_failure(0, "", []) == ""                         # an ordinary end says nothing


def a_thread_the_cli_forgot_is_told_before_any_event(eng):
    """The thread is in Harness's map but the CLI itself lost it (its data wiped, a reinstall): the fake answers
    "unknown thread" on resume, and the engine's module must recognise it (helper: `Turn.LOST`, or `thread_alive`)."""
    _need(eng, "resume")
    if not eng.get("forget"):
        raise NotApplicable("its fake cannot forget a thread (declare `forget` to test the engine's LOST pattern)")
    _key(eng)
    pr = _start(eng)
    pr.say(eng["plain"])
    pr.results(1)
    assert pr.finish() == 0, "".join(pr.err)
    eng["forget"](eng)
    again = _start(eng, thread=pr.spec.thread, fresh=False)
    again.say(eng["plain"])
    rc = again.finish()
    time.sleep(0.2)
    err = "".join(again.err)
    assert rc != 0 and "init" not in _types(again.events), (rc, err[-300:], _types(again.events))
    assert again.driver.start_failure(rc, err, []) == "thread_lost", (
        f"the engine did not say the thread is lost; what its CLI said: {err[-300:]!r} - is `Turn.LOST` the text "
        "its CLI prints when a thread to resume is unknown?")


def a_session_starts_a_new_thread_with_the_history_when_the_cli_forgot_its_own(eng):
    """The documented behaviour (ENGINES.md 3.1): a resume that fails before any event starts a new thread, tells the
    owner in a note, and gives the new thread the history (catch-up); the session does not end in error."""
    _need(eng, "resume")
    if not eng.get("forget"):
        raise NotApplicable("its fake cannot forget a thread (declare `forget`)")
    eng["activate"](eng["mx"])
    config.update_config(engine=eng["id"])
    with session_client(eng) as (c, topic):
        s = c.post("/api/sessions", json={"path": topic, "message": eng["plain"] + " ZEBRAWORD"}).json()
        assert _idle(c, s["id"], 1)["state"] == "idle"
        eng["forget"](eng)
        before = len(_calls(eng) or [])
        c.post(f"/api/sessions/{s['id']}/messages", json={"text": eng["plain"] + " second"})
        done = _idle(c, s["id"], 2)
        assert done["state"] == "idle" and done["turns"] == 2, done
        served = _served(c, s["id"])
        notes = [e["text"] for e in served if e["type"] == "note"]
        assert any("no longer available" in n for n in notes), notes
        assert [e for e in served if e["type"] == "result"][-1]["ok"]
        calls = _calls(eng)
        if calls is not None and eng["per_message"]:
            last = calls[-1]
            assert len(calls) > before and not eng["resumed"](last)           # a NEW thread...
            if "prompt" in last:
                assert "ZEBRAWORD" in last["prompt"]                           # ...given what was said before


# ---- 5. interrupt: the step stops, the process and the thread stay ------------------------------------------------
def an_interrupt_stops_the_step_and_the_next_message_goes_on(eng):
    _need(eng, "steer")
    _key(eng)
    pr = _start(eng)
    pr.say(eng["slow"])
    pr.wait(lambda evs: "init" in _types(evs) and "init")
    time.sleep(1.0)                                        # inside its long step
    line = pr.driver.encode_interrupt()
    assert line, "an engine with CAPS steer must give an interrupt line"
    t0 = time.time()
    pr.send(line)
    (res,) = pr.results(1)
    assert time.time() - t0 < 20 and not res["ok"] and res["stop_reason"] in eng["interrupted"], res
    assert pr.p.poll() is None                             # the process is still there
    pr.say(eng["plain"] + " after the interrupt")
    first, second = pr.results(2)
    assert second["ok"] and pr.finish() == 0
    _valid(pr.events)
    assert _types(pr.events).count("result") == 2


# ---- 6. an ephemeral call -----------------------------------------------------------------------------------------
def a_quick_call_returns_text_and_keeps_nothing(eng):
    _need(eng, "oneshot")
    _key(eng)
    before = _calls(eng)
    r = eng["driver"].quick("say hello", system="Answer in one short sentence.", tools=(), cwd=eng["cwd"], timeout=60)
    assert r["ok"], r
    assert r["text"].strip() and r["cost"] >= 0 and r["duration_ms"] >= 0
    if before is not None:
        assert len(_calls(eng)) == len(before) + 1                         # one call of the CLI, nothing more
    r = eng["driver"].quick("FAIL now", tools=(), cwd=eng["cwd"], timeout=60)
    assert not r["ok"] and r["error"]


# ---- 7. every event is valid ---------------------------------------------------------------------------------------
def every_event_an_engine_says_is_valid_for_the_contract(eng):
    _key(eng)
    pr = _start(eng)
    pr.say(eng["tool"])
    pr.results(1)
    pr.say("FAIL now")                                     # an engine that fails says it as events too
    pr.results(2)
    pr.finish()
    assert pr.events
    for e in pr.events:
        assert C.check(e) == "", (e, C.check(e))
        assert C.loads(json.dumps(e)) == e                  # what a helper prints survives the runner's `loads`
    last = [e for e in pr.events if e["type"] == "result"][-1]
    assert not last["ok"] and last["stop_reason"] in C.STOP_REASONS


# ---- 8. enforces / 9. the class -----------------------------------------------------------------------------------
def enforces_has_the_same_keys_and_only_allowed_values(eng):
    got = eng["driver"].enforces()
    assert set(got) == set(C.ENFORCE_KEYS), set(got) ^ set(C.ENFORCE_KEYS)
    assert set(got.values()) <= set(C.ENFORCE_VALUES)
    # what nobody enforces is refused up front
    inside = dict(agent=True, guard=True, sandbox=True, mode="acceptEdits")
    if got["guard"] == "none":
        assert "own rules" in engines.unsupported(eng["id"], **inside)
    else:
        assert engines.unsupported(eng["id"], **inside) == ""
    if engines.caps(eng["id"])["rules"] == "sandbox":    # its rules hold in Sandbox mode only: said, and refused outside
        assert got["deny"] != "native" and eng["driver"].enforces(walled=False)["deny"] == "none"
        assert "Sandbox" in engines.unsupported(eng["id"], agent=True, guard=True)
        assert engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)"])) == ""   # a plain session runs
    else:
        # its own rules hold in every mode; outside Sandbox mode there are no walls (Claude Code: its own sandbox),
        # and an agent's own rules are accepted only when the engine checks them itself
        outside = eng["driver"].enforces(walled=False)
        assert got["deny"] == "native" and outside["deny"] == "native"
        assert all(outside[k] in ("native", "none") for k in ("walled", "hidden", "read_only", "network"))
        assert engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)"])) == ""
        if got["guard"] != "none":
            assert engines.unsupported(eng["id"], agent=True, guard=True) == ""
        else:
            assert "own rules" in engines.unsupported(eng["id"], agent=True, guard=True)
    if got["budget"] == "helper":
        from maxxing.engines import helper
        assert isinstance(eng["driver"], helper.HelperEngine)   # the helper stops the turn past its budget
    for key in ("walled", "hidden", "read_only", "network"):   # an engine that runs agents applies the walls of a policy
        assert got[key] != "none" or not engines.caps(eng["id"]).get("agents")


def the_driver_implements_the_contract(eng):
    d = eng["driver"]
    caps = engines.CAPS[eng["id"]]
    assert issubclass(type(d), C.Engine) and d.id == eng["id"] and d.label == caps["label"]
    assert engines.driver(eng["id"]) is d and engines.module(eng["id"]).Driver is type(d)
    plan = d.launch(C.TurnSpec(session="s", cwd=eng["cwd"], thread="t1"))
    assert plan.argv and plan.cwd == eng["cwd"] and isinstance(plan.env, dict)
    assert plan.first == "" or json.loads(plan.first)["cmd"] == "start"
    assert d.encode_message("hi").endswith("\n") and (d.encode_interrupt() or "\n").endswith("\n")
    assert isinstance(d.stream(), C.Stream) and d.new_thread("s")
    assert d.start_failure(0, "", []) == ""
    assert (set(caps) >= {"steer", "resume", "oneshot", "sandbox", "cost"}
            and caps["cost"] in ("reported", "estimated", "tokens", "none"))


# ---- through the runner: the journal and the cost of a session ----------------------------------------------------
def a_session_runs_on_the_engine_and_its_journal_holds_harness_events_only(eng):
    eng["activate"](eng["mx"])
    config.update_config(engine=eng["id"])
    with session_client(eng) as (c, topic):
        s = c.post("/api/sessions", json={"path": topic, "message": eng["tool"]}).json()
        done = _idle(c, s["id"])
        assert done["state"] == "idle" and done["engine"] == eng["id"], done
        c.post(f"/api/sessions/{s['id']}/messages", json={"text": eng["plain"] + " again"})
        done = _wait(lambda: (x := c.get(f"/api/sessions/{s['id']}").json())["turns"] == 2
                     and x["state"] in ("idle", "error") and x)
        assert done["state"] == "idle" and (done["cost_usd"] > 0 or eng["cost_kind"] == "none")
        from maxxing.sessions import store
        lines = [json.loads(x) for x in store.log_path(s["id"]).read_text().splitlines() if x.strip()]
        for e in lines:
            assert str(e["type"]).startswith("mx_") or (e.get("v") == C.VERSION and not C.check(e)), e
        served = _served(c, s["id"])
        assert eng["tool_kinds"] <= {e["kind"] for e in served if e["type"] == "tool_use"}
        assert [e for e in served if e["type"] == "result"] and all(e["cost_kind"] == eng["cost_kind"]
                                                                   for e in served if e["type"] == "result")
        names = {e["name"] for e in served if e["type"] == "tool_use"}
        if eng.get("tool_names"):                         # the CLI's own tool names reach the journal: these ones,
            assert names == set(eng["tool_names"]), names
        elif eng["id"] != engines.DEFAULT:                # or at least not renamed to the reference engine's
            assert not names & {"Bash", "Write", "Edit", "TodoWrite"}, names


def a_walled_turn_runs_through_the_same_protocol(eng):
    _walls_available()
    if eng["id"] == engines.DEFAULT:
        raise NotApplicable("its sandbox is its own (CAPS sandbox: native)")
    _key(eng)
    ws = eng["mx"]["ws"]
    pr = _start(eng, policy=C.Policy(walled=True, write=[str(ws)], hidden=[], network=None, outside=["maxxing"]))
    pr.say(eng["plain"])
    (res,) = pr.results(1)
    assert pr.finish() == 0 and res["ok"]
    _valid(pr.events)


def _shell(eng, policy, cmd: str) -> tuple[str, list[dict]]:
    pr = _start(eng, policy=policy)
    pr.say(eng["shell"].format(cmd=cmd))
    (res,) = pr.results(1)
    pr.finish()
    _valid(pr.events)
    return "".join(e["text"] for e in pr.events if e["type"] == "assistant"), pr.events


def what_enforces_calls_walls_really_holds(eng):
    """`enforces()` is a claim: for every key a driver gives to Harness's walls, a real command run by the engine
    proves it - a hidden file is not read, a read-only one not written, a forbidden one neither changed nor created."""
    _walls_available()
    got = eng["driver"].enforces()
    if "walls" not in got.values():
        raise NotApplicable(f"it applies a policy by its own means (enforces: {got})")
    if not eng["shell"]:
        raise NotApplicable("it declares no shell (`shell: null`): nothing runs a command that could prove the walls. "
                            "An engine whose tools run commands must declare how a prompt makes one")
    _key(eng)
    ws = eng["mx"]["ws"]
    for d in ("private", "kept"):
        (ws / d).mkdir()
    (ws / "private" / "key.txt").write_text("TOP-SECRET")
    (ws / "kept" / "f.txt").write_text("old")
    (ws / "lone.txt").write_text("LONE-SECRET")
    (ws / "settings.json").write_text("{}")
    cmd = (f"cat {ws}/private/key.txt; cat {ws}/lone.txt; echo new > {ws}/kept/f.txt; echo new > {ws}/settings.json; "
           f"echo new > {ws}/made.json; echo fine > {ws}/free.txt; echo END")
    deny = [f"read({ws}/lone.txt)", f"edit({ws}/settings.json)", f"edit({ws}/made.json)"]
    # a walled turn: hidden, read_only, and the deny rules of the policy (path rules are walls too)
    said, evs = _shell(eng, C.Policy(walled=True, write=[str(ws)], hidden=[str(ws / "private")],
                                   read_only=[str(ws / "kept")], network=[], outside=["maxxing"],
                                   deny=deny if got["deny"] == "walls" else []), cmd)
    assert "END" in said and "TOP-SECRET" not in said, said
    assert (ws / "kept" / "f.txt").read_text() == "old" and (ws / "free.txt").read_text().strip() == "fine"
    if got["deny"] != "walls":
        return
    assert "LONE-SECRET" not in said and (ws / "settings.json").read_text() == "{}" and not (ws / "made.json").exists()
    assert any(e["type"] == "note" and "made.json" in e["text"] for e in evs)   # created where it may not: removed, said
    # outside the Sandbox the same rules apply nothing: Harness does not patch an engine that has none of its own
    (ws / "free.txt").unlink()
    said, _ = _shell(eng, C.Policy(deny=deny), cmd)
    assert "LONE-SECRET" in said and (ws / "settings.json").read_text().strip() == "new"


def a_rule_harness_cannot_read_is_refused_not_ignored(eng):
    for bad in ("shell (rm:*)", "mcp__my.server__tool", "edit(/x"):
        assert "not a rule" in engines.unsupported(eng["id"], agent=True, tools=([bad], [])), bad
        assert "not a rule" in engines.unsupported(eng["id"], tools=([], [bad])), bad
    assert engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)", "Bash(git push:*)"])) in ("",) or \
        "not a rule" not in engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)"]))


# ---- the account, the doctor, a failed turn --------------------------------------------------------------------------
def an_engine_says_whether_it_can_answer_and_what_to_do_when_it_cannot(eng):
    """`account()` and `doctor()` have one shape for every engine: the health of the server, `maxxing status` and
    `maxxing doctor` read them without knowing which engine runs."""
    d = eng["driver"]
    a = d.account()
    assert set(a) >= {"ok", "method", "error", "detail", "ends", "fix"} and isinstance(a["ok"], bool)
    assert a["ok"] or (a["error"] and isinstance(a["fix"], str))          # not ready: why, never an empty answer
    checks = d.doctor(live=False, fetch=False)
    assert checks and all(set(c) >= {"id", "level", "title", "detail", "fix"} for c in checks)
    assert all(c["level"] in ("ok", "info", "warn", "fail") and c["title"] for c in checks)
    eng["activate"](eng["mx"])
    from maxxing import cmd_core
    got = cmd_core.engine_checks(live=False, fetch=False)
    assert got and not any(c["id"].startswith("engine_module_") for c in got), got


def an_engine_tells_a_failure_worth_trying_again(eng):
    d = eng["driver"]
    assert d.failure_kind("", "Connection reset by peer (ECONNRESET)") == "transient"
    assert d.failure_kind("Here is why a 503 or a rate limit of your API happens: ...", "") is None
    assert d.failure_kind("All done.", "") is None
    assert d.limit_reset("no time in this text", time.time()) is None or eng["id"] == engines.DEFAULT
    assert isinstance(d.estimate_cost("some-model", C.usage(1000, 100)), float)
    assert d.mcp_tools("acme") and "acme" in d.mcp_tools("acme")


# ---- a conversation (the voice mode) -------------------------------------------------------------------------------
def a_conversation_answers_messages_in_a_row_without_tools(eng):
    """`converse`: one kept process, the given instructions only, a reply per message - what the voice mode talks
    through on whichever engine is active."""
    _need(eng, "voice")
    _key(eng)
    conv = eng["driver"].converse("You are a voice. Answer in one short sentence.", "", eng["cwd"])
    try:
        first = "".join(conv.ask(eng["plain"]))
        assert first.strip() and conv.alive()
        second = "".join(conv.ask(eng["plain"] + " again"))
        assert second.strip()
    finally:
        conv.close()
    assert not conv.alive()


SCENARIOS = [a_plain_turn_starts_says_and_ends_with_one_result,
             a_tool_call_has_a_kind_canonical_input_and_its_result,
             a_second_message_goes_on_in_the_same_thread,
             a_lost_thread_is_told_to_the_runner_before_any_event,
             a_new_thread_that_already_exists_is_told_too,
             a_thread_the_cli_forgot_is_told_before_any_event,
             a_session_starts_a_new_thread_with_the_history_when_the_cli_forgot_its_own,
             an_interrupt_stops_the_step_and_the_next_message_goes_on,
             a_quick_call_returns_text_and_keeps_nothing,
             every_event_an_engine_says_is_valid_for_the_contract,
             enforces_has_the_same_keys_and_only_allowed_values,
             the_driver_implements_the_contract,
             a_session_runs_on_the_engine_and_its_journal_holds_harness_events_only,
             a_walled_turn_runs_through_the_same_protocol,
             what_enforces_calls_walls_really_holds,
             a_rule_harness_cannot_read_is_refused_not_ignored,
             an_engine_says_whether_it_can_answer_and_what_to_do_when_it_cannot,
             an_engine_tells_a_failure_worth_trying_again,
             a_conversation_answers_messages_in_a_row_without_tools]


def prepare(desc: dict, mx: dict, patch) -> dict:
    """The engine under test, ready for one scenario: its fake set up with `patch`, its driver."""
    eng = dict(desc)
    desc["setup"](mx, patch)
    eng.update(driver=engines.driver(eng["id"]), mx=mx, cwd=str(mx["ws"]), procs=[])
    return eng


def finish(eng: dict) -> None:
    for p in eng["procs"]:
        p.kill()
    engines.reload()                                       # (an engine dropped in this run's workspace: forgotten)


def run(desc: dict, root: Path, only: str = "", report=None) -> list[dict]:
    """Every scenario for `desc`, each in a state and a workspace of its own under `root`, without pytest. Returns
    [{name, status: ok | skip | FAIL, why, seconds}]; `report(row)` is called as each one ends."""
    rows = []
    for n, fn in enumerate(SCENARIOS):
        if only and only not in fn.__name__:
            continue
        patch, t0, row = Patch(), time.time(), {"name": fn.__name__, "status": "ok", "why": ""}
        eng = None
        try:
            mx = isolate(root / f"s{n}", patch)
            eng = prepare(desc, mx, patch)
            fn(eng)
        except NotApplicable as e:
            row.update(status="skip", why=str(e))
        except BaseException as e:  # noqa: BLE001 - a failed assertion, or the engine's own crash: both are the result
            if isinstance(e, KeyboardInterrupt):
                raise
            row.update(status="FAIL", why=(str(e) or type(e).__name__)[:600],
                       trace="".join(traceback.format_exception(e)[-6:]))
        finally:
            if eng:
                finish(eng)
            patch.undo()
        row["seconds"] = round(time.time() - t0, 1)
        rows.append(row)
        if report:
            report(row)
    return rows
