"""What every engine must do, ONE suite for all of them (docs/dev/ENGINES.md).

Each test runs on every engine of `ENGINES` below, driving its DRIVER the way the turn runner does (launch -> a real
subprocess -> the driver's commands on its stdin -> the driver's stream of Harness events) against the engine's fake
CLI (tests/fake_claude.py, fake_opencode.py, fake_codex.py: they behave like the real binaries), and for what needs
the whole of Harness (the journal, the cost of a session) through the runner.

HOW TO ADD AN ENGINE TO THE SUITE
  1. write its fake CLI in tests/ (it prints what the real one prints; a prompt word may drive it: SLOW, TOOL...);
  2. add one dict to `ENGINES`:
       id           the engine's id (a key of engines.CAPS)
       setup(mx, mp)  sets the environment its fake needs (its binary variable, the fake's folder...) with `mp`, the
                    monkeypatch; `mx` is the conftest fixture (state, workspace, tmp)
       activate(mx) in a test that goes through the runner: what makes the engine the active one and ready (a key in
                    the vault, `config.engine`)
       plain        a prompt that makes a turn WITHOUT tools; tool: one that makes a tool call; slow: a turn that lasts
                    until it is interrupted
       tool_kinds   the kinds of tools the `tool` prompt calls (a subset of contract.TOOL_KINDS)
       cost_kind    what its results declare (reported | estimated | none)
       interrupted  the stop reasons its result may give after an interrupt ("interrupted"; Claude Code's own protocol
                    says only that the turn failed)
       shell        how a prompt makes the fake run a REAL shell command (a format with `{cmd}`; its output comes back
                    in the answer), None when the engine applies every policy by its own means: the walls are proven
                    with it (test_what_enforces_calls_walls_really_holds)
       calls(mx)    the invocations of the CLI the fake recorded: [{argv, ...}] (None: the fake records nothing)
       resumed(c)   True when invocation `c` goes on in an existing thread of the CLI
  3. run this file: every scenario below is applied to it. A scenario an engine cannot do is skipped only when its
     CAPS say so (`steer`, `resume`, `oneshot`), with that reason.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest

from maxxing import config, engines, vault
from maxxing.engines import contract as C

from conftest import all_events, wait_for, wait_idle

TESTS = Path(__file__).parent


# ---- the engines under test ---------------------------------------------------------------------------------------
def _calls_of(folder: str):
    def calls(mx) -> list[dict]:
        try:
            return [json.loads(x) for x in (mx["tmp"] / folder / "calls.jsonl").read_text().splitlines()]
        except OSError:
            return []
    return calls


def _setup_claude(mx, mp) -> None:
    pass                                                  # the `mx` fixture already points at tests/fake_claude.py


def _setup_opencode(mx, mp) -> None:
    mp.setenv("MAXXING_OPENCODE_BIN", str(TESTS / "fake_opencode.py"))
    mp.setenv("FAKE_OPENCODE_DIR", str(mx["tmp"] / "fake-opencode"))
    (mx["tmp"] / "fake-opencode").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-opencode"))


def _setup_codex(mx, mp) -> None:
    (TESTS / "fake_codex.py").chmod(0o755)
    mp.setenv("MAXXING_CODEX_BIN", str(TESTS / "fake_codex.py"))
    mp.setenv("FAKE_CODEX_DIR", str(mx["tmp"] / "fake-codex"))
    (mx["tmp"] / "fake-codex").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-codex"))
    prices = mx["tmp"] / "prices.json"                    # OpenRouter's catalogue, offline
    prices.write_text(json.dumps({"data": [{"id": "openai/gpt-6.2-sol", "pricing": {
        "prompt": "0.000004", "completion": "0.00002"}}]}))
    mp.setenv("MAXXING_CODEX_PRICES_URL", prices.as_uri())
    from maxxing.engines import codex
    mp.setattr(codex, "PRICES_URL", prices.as_uri())
    mp.setattr(codex, "_models", {"at": 0.0, "list": []})


TEMPLATE = TESTS.parents[1] / "docs" / "dev" / "engine-template"


def _setup_acme(mx, mp) -> None:
    """The engine template (docs/dev/engine-template), dropped in the workspace as a stranger would: no file of the
    product is edited for it."""
    d = mx["ws"] / "engines" / "acme"
    d.mkdir(parents=True, exist_ok=True)
    shutil.copy(TEMPLATE / "engine.py", d / "engine.py")
    mp.setenv("MAXXING_ACME_BIN", str(TEMPLATE / "fake_acme.py"))
    mp.setenv("FAKE_ACME_DIR", str(mx["tmp"] / "fake-acme"))
    (mx["tmp"] / "fake-acme").mkdir(exist_ok=True)
    mp.setenv("MAXXING_SANDBOX_WRITABLE", str(mx["tmp"] / "fake-acme"))
    engines.reload()


def _activate_acme(mx) -> None:
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}}, engine="acme")


def _activate_opencode(mx) -> None:
    vault.put("MY_OPENROUTER", "sk-or-test")
    config.update_config(providers={"openrouter": {"key": "MY_OPENROUTER"}}, engine="opencode")


def _activate_codex(mx) -> None:
    vault.put("MY_OPENAI", "sk-openai-test")
    config.update_config(providers={"openai": {"key": "MY_OPENAI"}}, engine="codex",
                         claude_dir=str(mx["tmp"] / "claude-home"))


ENGINES = [
    {"id": "claude-code", "setup": _setup_claude, "activate": lambda mx: None, "plain": "NOTOOL hello",
     "tool": "WRITEFILE:out.txt NOTOOL", "slow": "SLOW work", "tool_kinds": {"write"}, "cost_kind": "reported",
     "interrupted": ("error", "interrupted"), "shell": None, "calls": lambda mx: _calls_of("fake-claude")(mx),
     "resumed": lambda c: "--resume" in c["argv"] or c.get("continued", False)},
    {"id": "opencode", "setup": _setup_opencode, "activate": _activate_opencode, "plain": "hello",
     "tool": "TOOL please", "slow": "SLOW work", "tool_kinds": {"write"}, "cost_kind": "reported",
     "interrupted": ("interrupted",), "shell": "SHELL: {cmd}", "calls": _calls_of("fake-opencode"), "resumed": lambda c: "-s" in c["argv"]},
    {"id": "codex", "setup": _setup_codex, "activate": _activate_codex, "plain": "hello", "tool": "TOOL please",
     "slow": "SLOW work", "tool_kinds": {"shell", "edit", "todo"}, "cost_kind": "estimated",
     "interrupted": ("interrupted",), "shell": "SHELL: {cmd}", "calls": _calls_of("fake-codex"), "resumed": lambda c: "resume" in c["argv"]},
    # not a shipped engine: the template of docs/dev/engine-template, found in the workspace's `engines/` folder
    {"id": "acme", "setup": _setup_acme, "activate": _activate_acme, "plain": "hello", "tool": "TOOL please",
     "slow": "SLOW work", "tool_kinds": {"write"}, "cost_kind": "reported", "interrupted": ("interrupted",),
     "shell": "SHELL: {cmd}", "calls": _calls_of("fake-acme"), "resumed": lambda c: "--resume" in c["argv"]},
]


@pytest.fixture(params=ENGINES, ids=lambda e: e["id"])
def eng(request, mx, monkeypatch):
    e = dict(request.param)
    request.addfinalizer(engines.reload)                  # (an engine dropped in this test's workspace: forgotten)
    e["setup"](mx, monkeypatch)
    e["driver"] = engines.driver(e["id"])
    e["mx"] = mx
    e["cwd"] = str(mx["ws"])
    return e


def _need(eng: dict, cap: str) -> None:
    if not engines.caps(eng["id"]).get(cap):
        pytest.skip(f"{eng['id']}: CAPS say {cap} is not supported")


def _key(eng: dict) -> None:
    """What the engine needs to answer (a key selected for its provider), without making it the active engine."""
    eng["activate"](eng["mx"])
    config.update_config(engine=engines.DEFAULT)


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


@pytest.fixture
def procs():
    made: list[Proc] = []
    yield made
    for p in made:
        p.kill()


def _start(eng, procs, **spec) -> Proc:
    pr = Proc(eng, **spec)
    procs.append(pr)
    return pr


def _types(evs) -> list[str]:
    return [e["type"] for e in evs]


def _valid(evs: list[dict]) -> None:
    for e in evs:
        assert C.check(e) == "", e


# ---- 1. a plain turn ----------------------------------------------------------------------------------------------
def test_a_plain_turn_starts_says_and_ends_with_one_result(eng, procs):
    _key(eng)
    pr = _start(eng, procs)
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
    assert isinstance(cost, float) and cost > 0
    init = next(e for e in evs if e["type"] == "init")
    assert init["engine"] == eng["id"] and init["cwd"]


# ---- 2. a tool call -----------------------------------------------------------------------------------------------
def test_a_tool_call_has_a_kind_canonical_input_and_its_result(eng, procs):
    _key(eng)
    pr = _start(eng, procs)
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
def test_a_second_message_goes_on_in_the_same_thread(eng, procs):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng, procs)
    pr.say(eng["plain"])
    (first,) = pr.results(1)
    pr.say(eng["plain"] + " again")
    first, second = pr.results(2)
    assert pr.finish() == 0
    _valid(pr.events)
    assert first["ok"] and second["ok"]
    # the same process, the same thread: the engine's own record shows the second turn resumed the first
    calls = eng["calls"](eng["mx"])
    if eng["id"] != "claude-code":
        assert len(calls) == 2 and not eng["resumed"](calls[0]) and eng["resumed"](calls[1])
    else:
        assert second["thread_cost_total"] > first["thread_cost_total"]      # the running total of ONE thread
    # and a new process (the next message of the session, after the runner closed the first) resumes it too
    again = _start(eng, procs, thread=pr.spec.thread, fresh=False)
    again.say(eng["plain"] + " third")
    (third,) = again.results(1)
    assert again.finish() == 0 and third["ok"]


# ---- 4. a thread that is gone / a thread that is already there ----------------------------------------------------
def test_a_lost_thread_is_told_to_the_runner_before_any_event(eng, procs):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng, procs, thread=str(uuid.uuid4()), fresh=False)
    pr.say(eng["plain"])
    rc = pr.finish()
    time.sleep(0.2)
    assert rc != 0 and "init" not in _types(pr.events)
    assert pr.driver.start_failure(rc, "".join(pr.err), [e for r in pr.events if r["type"] == "result"
                                                          for e in r.get("errors") or []]) == "thread_lost"


def test_a_new_thread_that_already_exists_is_told_too(eng, procs):
    _need(eng, "resume")
    _key(eng)
    pr = _start(eng, procs)
    pr.say(eng["plain"])
    pr.results(1)
    assert pr.finish() == 0
    dup = _start(eng, procs, thread=pr.spec.thread, fresh=True)
    dup.say(eng["plain"])
    rc = dup.finish()
    time.sleep(0.2)
    assert rc != 0 and "init" not in _types(dup.events)
    assert dup.driver.start_failure(rc, "".join(dup.err), []) == "thread_exists"
    assert pr.driver.start_failure(0, "", []) == ""                         # an ordinary end says nothing


# ---- 5. interrupt: the step stops, the process and the thread stay ------------------------------------------------
def test_an_interrupt_stops_the_step_and_the_next_message_goes_on(eng, procs):
    _need(eng, "steer")
    _key(eng)
    pr = _start(eng, procs)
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
def test_a_quick_call_returns_text_and_keeps_nothing(eng):
    _need(eng, "oneshot")
    _key(eng)
    before = len(eng["calls"](eng["mx"]))
    r = eng["driver"].quick("say hello", system="Answer in one short sentence.", tools=(), cwd=eng["cwd"], timeout=60)
    assert r["ok"], r
    assert r["text"].strip() and r["cost"] >= 0 and r["duration_ms"] >= 0
    assert len(eng["calls"](eng["mx"])) == before + 1                        # one call of the CLI, nothing more
    r = eng["driver"].quick("FAIL now", tools=(), cwd=eng["cwd"], timeout=60)
    assert not r["ok"] and r["error"]


# ---- 7. every event is valid ---------------------------------------------------------------------------------------
def test_every_event_an_engine_says_is_valid_for_the_contract(eng, procs):
    _key(eng)
    pr = _start(eng, procs)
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
def test_enforces_has_the_same_keys_and_only_allowed_values(eng):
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
        assert got["deny"] == "native" and eng["driver"].enforces(walled=False) == got
        assert engines.unsupported(eng["id"], agent=True, guard=True) == ""
    if got["budget"] == "helper":
        from maxxing.engines import helper
        assert isinstance(eng["driver"], helper.HelperEngine)   # the helper stops the turn past its budget
    for key in ("walled", "hidden", "read_only", "network"):   # an engine that runs agents applies the walls of a policy
        assert got[key] != "none" or not engines.caps(eng["id"]).get("agents")


def test_the_driver_implements_the_contract(eng):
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
def test_a_session_runs_on_the_engine_and_its_journal_holds_harness_events_only(eng, client, topic, mx):
    eng["activate"](mx)
    config.update_config(engine=eng["id"])
    s = client.post("/api/sessions", json={"path": topic, "message": eng["tool"]}).json()
    done = wait_idle(client, s["id"])
    assert done["state"] == "idle" and done["engine"] == eng["id"], done
    client.post(f"/api/sessions/{s['id']}/messages", json={"text": eng["plain"] + " again"})
    done = wait_for(lambda: (x := client.get(f"/api/sessions/{s['id']}").json())["turns"] == 2
                    and x["state"] in ("idle", "error") and x)
    assert done["state"] == "idle" and done["cost_usd"] > 0
    from maxxing.sessions import store
    lines = [json.loads(x) for x in store.log_path(s["id"]).read_text().splitlines() if x.strip()]
    for e in lines:
        assert str(e["type"]).startswith("mx_") or (e.get("v") == C.VERSION and not C.check(e)), e
    served = all_events(client, s["id"])
    assert eng["tool_kinds"] <= {e["kind"] for e in served if e["type"] == "tool_use"}
    assert [e for e in served if e["type"] == "result"] and all(e["cost_kind"] == eng["cost_kind"]
                                                               for e in served if e["type"] == "result")
    if eng["id"] != "claude-code":                       # the CLI's own tool names reach the journal
        assert all(e["name"] not in ("Bash", "Write", "Edit", "TodoWrite") for e in served if e["type"] == "tool_use")


@pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("socat"), reason="bubblewrap and socat")
def test_a_walled_turn_runs_through_the_same_protocol(eng, procs):
    if eng["id"] == "claude-code":
        pytest.skip("claude-code: its sandbox is its own (CAPS sandbox: native)")
    _key(eng)
    ws = eng["mx"]["ws"]
    pr = _start(eng, procs, policy=C.Policy(walled=True, write=[str(ws)], hidden=[], network=None,
                                            outside=["maxxing"]))
    pr.say(eng["plain"])
    (res,) = pr.results(1)
    assert pr.finish() == 0 and res["ok"]
    _valid(pr.events)


def _shell(eng, procs, policy, cmd: str) -> tuple[str, list[dict]]:
    pr = _start(eng, procs, policy=policy)
    pr.say(eng["shell"].format(cmd=cmd))
    (res,) = pr.results(1)
    pr.finish()
    _valid(pr.events)
    return "".join(e["text"] for e in pr.events if e["type"] == "assistant"), pr.events


@pytest.mark.skipif(not shutil.which("bwrap") or not shutil.which("socat"), reason="bubblewrap and socat")
def test_what_enforces_calls_walls_really_holds(eng, procs):
    """`enforces()` is a claim: for every key a driver gives to Harness's walls, a real command run by the engine
    proves it - a hidden file is not read, a read-only one not written, a forbidden one neither changed nor created."""
    got = eng["driver"].enforces()
    if "walls" not in got.values():
        pytest.skip(f"{eng['id']}: applies a policy by its own means (enforces: {got})")
    assert eng["shell"], "an engine that relies on Harness's walls needs a fake that runs a real command"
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
    said, evs = _shell(eng, procs, C.Policy(walled=True, write=[str(ws)], hidden=[str(ws / "private")],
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
    said, _ = _shell(eng, procs, C.Policy(deny=deny), cmd)
    assert "LONE-SECRET" in said and (ws / "settings.json").read_text().strip() == "new"


def test_a_rule_harness_cannot_read_is_refused_not_ignored(eng):
    for bad in ("shell (rm:*)", "mcp__my.server__tool", "edit(/x"):
        assert "not a rule" in engines.unsupported(eng["id"], agent=True, tools=([bad], [])), bad
        assert "not a rule" in engines.unsupported(eng["id"], tools=([], [bad])), bad
    assert engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)", "Bash(git push:*)"])) in ("",) or \
        "not a rule" not in engines.unsupported(eng["id"], tools=([], ["read(/srv/secret/**)"]))


# ---- the account, the doctor, a failed turn --------------------------------------------------------------------------
def test_an_engine_says_whether_it_can_answer_and_what_to_do_when_it_cannot(eng):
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


def test_an_engine_tells_a_failure_worth_trying_again(eng):
    d = eng["driver"]
    assert d.failure_kind("", "Connection reset by peer (ECONNRESET)") == "transient"
    assert d.failure_kind("Here is why a 503 or a rate limit of your API happens: ...", "") is None
    assert d.failure_kind("All done.", "") is None
    assert d.limit_reset("no time in this text", time.time()) is None or eng["id"] == "claude-code"
    assert isinstance(d.estimate_cost("some-model", C.usage(1000, 100)), float)
    assert d.mcp_tools("acme") and "acme" in d.mcp_tools("acme")


# ---- a conversation (the voice mode) -------------------------------------------------------------------------------
def test_a_conversation_answers_messages_in_a_row_without_tools(eng):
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
