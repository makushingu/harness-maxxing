"""Turn runner - a process DETACHED from the web server.  STDLIB ONLY.

    python -m maxxing.sessions.runner <sid>        (or: python path/to/runner.py <sid>)

Started by spawn.start() in a transient systemd unit (or a detached subprocess). It processes the
session's queue turn after turn, then exits:

  1. takes the run lock (`<id>.run`; another live runner -> exit at once), records its pid;
  2. pops the next queue item, writes an `mx_user` line into the raw log;
  3. runs `claude -p --input-format stream-json --output-format stream-json --verbose [--model M] <flags>`
     with `--session-id <csid>` on a fresh thread, `--resume <csid>` afterwards. The prompt goes
     through stdin as a user message (no argv size limit, no option parsing of a leading "-"); stdin stays
     open until the turn is really over (the `result` of the prompt, no background task left, and none that
     just ended: Claude then starts a turn by itself - `_Proc.settle`), so a steer can reach the same process;
  4. copies every stream-json line into the log (with an `mx_at` timestamp added, tool outputs
     clipped by clip.py) and keeps
     cost / real model / context size / last assistant text in the meta;
  5. if `--resume` fails because Claude lost the thread (purged transcript), starts a new csid in
     the same session (`mx_note` warns the user) - the displayed history is kept;
  6. writes an `mx_done` line; compact / handoff items post-process the summary;
  7. when the queue is empty: state idle (or error if the last turn failed), exit.

SIGTERM aborts the CURRENT turn only (the server clears the queue before signalling), so a
message sent right after "stop" is still processed. SIGUSR1 (steer) also ends the current turn but
keeps the queue: its head - the steered message, `steer: true` - runs next in the same Claude thread
with a preface telling Claude to go on with it. While Claude's stdin is still open, the steer does not
kill anything: an `interrupt` control request stops the current step, and the steered message is
written to the SAME process, so background commands and sub-agents keep running. Otherwise (stdin
already closed, no answer to the interrupt) the process group is killed as before. `timeout_s` (meta)
caps a turn.

SIGUSR2 (inject, POST /inject) ends nothing: the message at the head of the queue (`inject`: the id of the turn it
targets) is written to the stdin of the claude process running that turn, and Claude Code reads it at its next step
(between tool calls) - or, if the turn was already ending, answers it right after in the same process. It leaves
the queue only once written, under the session lock, from the reading loop that also closes stdin: never lost,
never sent twice. When it cannot be written (no stream-json input, the turn over), it stays queued and runs after
the turn as before.
"""
from __future__ import annotations

import json
import math
import os
import queue
import re
import signal
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterator

if __package__ in (None, ""):                       # path invocation
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from maxxing import approval_mcp, claude_auth, codediff, config, engines, mcp_auto, providers   # noqa: E402  (stdlib-only modules)
from maxxing.sessions import clip, resume, spawn, store      # noqa: E402

RESUME_LOST = re.compile(r"no conversation found|no rollout found|session .{0,80}not found|no such session|"
                         r"invalid session|could not resume|failed to resume", re.I)
SUMMARY_PROMPT = (
    "Summarize this conversation in at most 15 lines so that a NEW session (same folder, same "
    "CLAUDE.md/memory.md context, but with no memory of this exchange) can resume exactly where we "
    "are: goal, decisions taken, progress, files touched (paths), what is left to do, known pitfalls. "
    "Only the summary, in the language of this conversation, no preamble.")
AUTO_COMPACT_MIN = 100_000                             # a lower setting is raised to this (summaries cost a turn)
SEED_COMPACT = ("Context of this session before compaction (automatic summary):\n\n{summary}\n\n"
                "Read it; we continue from there.")
IDLE_COMPACT_MIN = 20_000                              # a lower non-zero idle threshold is raised to this
SEED_HANDOFF = ("Context carried over from session '{title}' (automatic summary):\n\n{summary}\n\n"
                "Read it; we continue from there.")
STDERR_TAIL = 4000
CGROUP_FS = Path("/sys/fs/cgroup")
OOM_ERROR = ("The engine was killed by the kernel: the turn ran out of memory (a command used too much RAM; "
             "`journalctl -k | grep -i oom` shows which).")
CATCH_UP_MAX = 60_000                                  # characters of history given to an engine taking a session over
CATCH_UP = ("[Harness: {how} What was said and done{since} is below (this session's history, kept by Harness; "
            "shortened in the middle when long). Go on from there; answer the message that follows it.]\n\n"
            "{text}\n\n[End of the history.]")
ENGINE_REFUSED = ("{label} cannot do {why}, and Harness never runs it on another engine. Change this session's setting "
                  "(permission mode, plan mode, the agent's settings) or switch Harness to an engine that can "
                  "(Settings -> Engine).")
TOPIC_SANDBOX_ERROR = ("The sandbox of this topic cannot run on this server: run `maxxing agents sandbox-setup` as root, or "
                       "choose another permission mode for the topic (missing: ")
SANDBOX_ERROR = ("The agent's sandbox cannot run on this server: run `maxxing agents sandbox-setup` as root, or turn the "
                 "sandbox off in the agent settings (missing: ")
BUDGET_ERROR = "Daily budget of the agent reached: turn stopped (Agent settings -> Limits)."
LATENCY_KEPT = 20                                     # per session: seconds to the first event / answer


WRITE_TOOLS = {"Edit", "Write", "MultiEdit", "NotebookEdit"}
MAX_CODE_REPOS = 8                                     # repositories a session keeps photographing (most recent)


@dataclass
class Attempt:
    """Outcome of one `claude` process."""
    rc: int = 1
    stderr: str = ""
    saw_init: bool = False
    result: dict | None = None
    final_text: str = ""
    real_model: str | None = None
    context_tokens: int | None = None
    first_context: int | None = None          # context of the call's first answer (before any tool output)
    fresh: bool = False                       # the call started a new thread (its context is the fixed base)
    turn_cost: float | None = None                     # this turn only (Claude reports the thread's total)
    thread_total: float | None = None
    csid: str = ""
    prev_total: float = 0.0
    prev_est: float = 0.0                     # cost of lost turns of the thread already estimated (agent_cost)
    stopped: bool = False
    timed_out: bool = False
    held: list[str] = field(default_factory=list)   # lines held back while a resume may fail
    t0: float = 0.0                                    # claude process started
    start_s: float | None = None                       # -> its first event (Claude Code ready)
    first_s: float | None = None                       # -> its first answer (start + the API's first response)
    oom: bool = False                                  # SIGKILLed while the unit's oom_kill counter went up
    mcp_used: set[str] = field(default_factory=set)    # MCP servers (tool form) whose tools were called
    connectors: list[str] | None = None                # claude.ai connectors listed by the init event
    handover: bool = False                             # ended by a steer: the process lives on for the next item
    touched: set[str] = field(default_factory=set)     # files written by Edit / Write / NotebookEdit (Changes view)


class _Stdin:
    """Claude's stdin, written by one thread in order (a big message never blocks the runner). A write error
    (Claude gone) closes it."""

    def __init__(self, stream) -> None:
        self.stream = stream
        self.closed = False
        self.q: queue.Queue[str | None] = queue.Queue()
        threading.Thread(target=self._run, daemon=True).start()

    def send(self, data: str) -> bool:
        if self.closed:
            return False
        self.q.put(data)
        return True

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self.q.put(None)

    def _run(self) -> None:
        while True:
            data = self.q.get()
            try:
                if data is None:
                    self.stream.close()
                    return
                self.stream.write(data)
                self.stream.flush()
            except (OSError, ValueError):
                self.closed = True
                try:
                    self.stream.close()
                except (OSError, ValueError):
                    pass
                return


@dataclass
class _Proc:
    """A running claude process; with stream-json input it may serve several queue items (a steer)."""
    p: subprocess.Popen
    stdin: _Stdin
    lines: Iterator[str]
    err_chunks: list[str]
    t_err: threading.Thread
    lock_fd: int | None = None
    oom_before: int | None = None
    stream: bool = True                                # stream-json input: messages can be added while it runs
    turn_done: bool = False                            # a `result` came since Claude last started working
    owed: bool = False                                 # a prompt was written, the `result` of its turn has not come
    own_at: float | None = None                        # (monotonic) such a prompt waits behind a turn Claude started
                                                       # by itself, whose `result` came then
    task_at: float = 0.0                               # (monotonic) a background task ended / such a turn ended:
                                                       # Claude may start a turn by itself right after
    tasks: set[str] = field(default_factory=set)       # background tasks still running (Bash, agents, Monitor...)
    interrupt_at: float | None = None                  # monotonic time the interrupt request was sent
    inits: int = 0                                     # turns this process started (`init` lines)

    def track(self, ev: dict) -> None:
        t, st = ev.get("type"), ev.get("subtype")
        had = len(self.tasks)
        if t == "result":
            if (ev.get("origin") or {}).get("kind") == "task-notification":
                # the turn Claude started by itself when a background task ended (also one a previous process
                # left, told at the resume) - not the answer to a prompt written meanwhile: that turn comes next
                self.task_at = time.monotonic()
                self.own_at = self.task_at if self.owed else None
                self.turn_done = not self.owed
            else:
                self.turn_done, self.owed, self.own_at = True, False, None
        elif t != "system":
            return
        elif st == "init":                             # Claude starts a turn (also by itself, when a task ends)
            self.turn_done, self.own_at = False, None
            self.inits += 1
        elif st == "background_tasks_changed" and isinstance(ev.get("tasks"), list):
            self.tasks = {str(x.get("task_id")) for x in ev["tasks"] if isinstance(x, dict)}
        elif st == "task_started" and ev.get("is_backgrounded") and ev.get("task_id"):
            self.tasks.add(str(ev["task_id"]))
        elif st == "task_notification" or (st == "task_updated"
                                           and str((ev.get("patch") or {}).get("status")) in TASK_ENDED):
            self.tasks.discard(str(ev.get("task_id")))
        if len(self.tasks) < had:
            self.task_at = time.monotonic()

    def sent(self) -> None:
        """A prompt was written to Claude: the turn is over at ITS result."""
        self.turn_done, self.owed, self.own_at = False, True, None

    def settle(self) -> bool:
        """True when Claude is not about to start a turn by itself (a background task that ends makes it start one
        a moment later). Until then its input stays open: closed, that turn would still run - it may even start new
        background tasks - but no message could be added to it, and a steer could only kill the whole process."""
        now = time.monotonic()
        if self.own_at is not None and now - self.own_at >= TASK_SETTLE_S:
            # the prompt's own turn never started: it was read inside Claude's turn, which answered it
            self.turn_done, self.owed, self.own_at = True, False, None
        return now - self.task_at >= TASK_SETTLE_S

    def alive(self) -> bool:
        return self.p.poll() is None


class Runner:
    def __init__(self, sid: str) -> None:
        self.engine = engines.DEFAULT
        self.thread = engines.DEFAULT                  # its thread key: `claude-code@openrouter` = not Claude's account
        self.sid = sid
        self.child: subprocess.Popen | None = None
        self.stop_flag = threading.Event()
        self.lock = threading.RLock()                  # re-entrant: signal handlers run on the main thread
        self.turn_id = ""                              # id of the turn in progress (meta turn_id)
        self.turn_at = 0.0
        self.current: dict | None = None               # queue item of the turn in progress
        self.voice_wait = False                        # waiting for the transcript of a voice message (_voice)
        self.interrupted = False                       # the current turn was cut short by a steer
        self.proc: _Proc | None = None                 # the claude process (kept across a steer)
        self.steer_pending = False                     # a steer the reading loop has to carry out
        self.inject_pending = False                    # an inject (SIGUSR2) the reading loop has to carry out
        self.injected_refs: list = []                  # refs (Telegram) of the messages injected into this turn
        self.asks: dict | None = None                  # the turn's approvals (_can_use_tool), None = none
        self.keep_proc = False                         # the last turn handed its process over to the next item
        self.proc_launch: tuple | None = None          # what self.proc was started with (args, cwd, env)
        self.proc_core: tuple | None = None            # the same, without what mcp_auto chose
        self.proc_plan: mcp_auto.Plan | None = None    # the MCP servers it was given

    # ---- signals -------------------------------------------------------------------------
    def on_sigterm(self, *_: object) -> None:
        self.stop_flag.set()
        self._kill_child()

    def on_steer(self, *_: object) -> None:
        """SIGUSR1 (POST /steer): end the current turn so the steered message at the head of the queue
        runs next, in the same Claude thread. A steered turn itself is never interrupted (the signal can
        arrive just after the runner moved on to it)."""
        # Only the turn the user steered: the server wrote its id (steer_turn) before signalling, so a
        # signal that arrives once the runner moved on (to the steered message itself, or later) is ignored.
        m = store.read(self.sid) or {}
        cur = self.current or {}
        if not self.turn_id or m.get("steer_turn") != self.turn_id or cur.get("kind") in ("compact", "handoff"):
            return
        if self.voice_wait:                            # a voice message waiting for its transcript: never lost, the
            return                                     # steered message runs right after it
        self.interrupted = True
        pr = self.proc
        if pr is not None and pr.stream and not pr.stdin.closed and pr.alive():
            self.steer_pending = True                  # the reading loop interrupts the step and hands over: the
            return                                     # process (its background tasks) keeps running
        self.stop_flag.set()
        self._kill_child()

    def on_inject(self, *_: object) -> None:
        """SIGUSR2 (POST /inject): the reading loop writes the head of the queue into the running turn. Only a
        flag here: the checks and the write happen in the reading loop (_inject_step)."""
        self.inject_pending = True

    def _kill_child(self) -> None:
        with self.lock:
            p = self.child
        if p is None or p.poll() is not None:
            return
        try:
            os.killpg(p.pid, signal.SIGTERM)
        except OSError:
            return

        def hard_kill() -> None:
            time.sleep(5)
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        threading.Thread(target=hard_kill, daemon=True).start()

    # ---- log helpers ---------------------------------------------------------------------
    def note(self, text: str, level: str = "info") -> None:
        store.append_log(self.sid, {"type": "mx_note", "text": text, "level": level, "at": time.time()})

    # ---- main loop -------------------------------------------------------------------------
    def run(self) -> int:
        fd = store.hold_run_lock(self.sid, wait_s=20.0)   # a previous runner may still be exiting
        if fd is None and store.compacting_path(self.sid).exists():
            fd = store.hold_run_lock(self.sid, wait_s=600.0)   # the nightly log compaction: the message waits
        if fd is None:
            return 0                                   # another runner owns this session
        signal.signal(signal.SIGTERM, self.on_sigterm)
        signal.signal(signal.SIGINT, self.on_sigterm)
        signal.signal(signal.SIGUSR1, self.on_steer)
        signal.signal(signal.SIGUSR2, self.on_inject)
        failed: str | None = None
        try:
            while True:
                item = self._pop(failed)                # also sets self.current / self.turn_id
                if item is None:
                    break
                failed = self.turn(item)
                self.current = None
                if not self.keep_proc:
                    self._end_proc()
        except Exception as e:                         # never leave a session "running"
            self._crash(e)
        finally:
            self.keep_proc = False
            self._end_proc()
            os.close(fd)
        return 0

    def _end_proc(self) -> None:
        """A claude process nobody reads any more (a steered item that did not run, a crash): ends it."""
        pr, self.proc = self.proc, None
        self.steer_pending = False
        if pr is None:
            return
        pr.stdin.close()
        if pr.alive():
            self._kill_child()
            try:
                pr.p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                pass
        self._release(pr)

    def _release(self, pr: _Proc) -> None:
        with self.lock:
            if self.child is pr.p:
                self.child = None
        if pr.lock_fd is not None:
            try:
                os.close(pr.lock_fd)
            except OSError:
                pass
            pr.lock_fd = None

    def _pop(self, failed: str | None) -> dict | None:
        """Next queue item, or None after setting the final state - atomically, so a message
        queued by the server is either popped here or finds the session idle and respawns it. A user message
        that comes back to a big session after a pause may be preceded by a summary turn (smart resume / idle
        compaction): the message stays at the head of the queue and runs in the fresh thread."""
        with store.edit(self.sid) as m:
            m["spawned_at"] = None
            q = m.get("queue") or []
            m["updated"] = time.time()
            if not q:
                m["pid"], m["state"] = None, ("error" if failed else "idle")
                m.pop("runner_caps", None)
                m.pop("turn_id", None)
                m.pop("turn_refs", None)
                return None
            return self._take(m, q, config.session_config(config.load_config(), m.get("path")), time.time())

    def _take(self, m: dict, q: list, cfg: dict, now: float) -> dict:
        """Pop the queue head (under the session lock), with the summary turn first when the return is worth it."""
        window = store.window_for(m, cfg)              # thresholds follow the model: 300k is out of reach on 200k
        smart = resume.candidate(m, q[0], cfg, now, window)
        item = q.pop(0)
        item.pop("held", None)
        item.pop("inject", None)                       # an inject that missed its turn: a normal message
        item = _merge_reports(item, q)
        if smart:                                      # a summary written for this message (smart resume)
            idle = (resume.away_text(smart[0]), smart[1] // 1000)
            prompt = resume.summary_prompt(item.get("text") or "", item.get("relay"))
        else:                                          # the idle rule: a plain summary
            idle = _idle_compact(m, item, cfg, now, window)
            prompt = SUMMARY_PROMPT
        if idle:                                       # the summary runs first, the message waits at the head
            q.insert(0, {**item, "held": True})        # a Stop cancels the summary, never the user's message
            item = {"text": prompt, "attachments": [], "source": "system", "kind": "compact",
                    "auto": True, "idle": True, "at": time.time()}
        m["queue"], m["state"], m["pid"] = q, "running", os.getpid()
        # the server may send SIGUSR1 (steer) / SIGUSR2 (inject) - when the session's engine can take them
        m["runner_caps"] = engines.runner_caps(engines.active(cfg))
        # Before releasing the lock: a steer can only target this turn once its id is known.
        self.turn_id = m["turn_id"] = uuid.uuid4().hex[:12]
        # Still under the lock: a Stop / steer for THIS turn can only be sent once the item is popped, so it is
        # never wiped here (one that targeted the previous turn arrived before and is dropped).
        self.stop_flag.clear()
        self.interrupted = False
        self.inject_pending = False                    # one meant for the previous turn: its item runs now anyway
        self.injected_refs = []
        m["turn_kind"] = item.get("kind") or "user"
        m["turn_refs"] = list(item.get("refs") or [])  # the caller's ids of this message (Telegram)
        # sends in a row that led to this message (maxxing sessions send): the turn's own sends are one more
        m["turn_hops"] = int((item.get("relay") or {}).get("hops") or 0)
        self.current = item
        if idle:
            hours, tokens = idle
            if smart:
                text = (f"Back after {hours}: Harness summarized the session ({tokens}k tokens) for your message "
                        "before sending it - cheaper from now on (smart resume, Settings -> Engine). The history "
                        "stays displayed here.")
            else:
                text = (f"Back after {hours}: the cache had expired, Harness summarized the session ({tokens}k tokens) "
                        "before your message - cheaper from now on (idle compaction, Settings -> Engine). The history "
                        "stays displayed here.")
            self.note(text)                            # under the lock: written before the summary turn starts
        return item

    def _crash(self, e: Exception) -> None:
        try:
            self.note(f"Runner error: {e}"[:500], "error")
            with store.edit(self.sid) as m:
                m["pid"], m["spawned_at"], m["state"] = None, None, "error"
                m["error"], m["updated"] = f"runner: {e}"[:300], time.time()
        except Exception:
            pass

    # ---- one turn ------------------------------------------------------------------------
    def turn(self, item: dict) -> str | None:
        """Run one queue item; returns an error string when the turn failed (None when ok)."""
        handed = self.keep_proc                        # the previous turn left its process to this item
        self.keep_proc = False                         # set again only when this turn hands its process over
        meta = store.read(self.sid) or {}
        cfg = config.session_config(config.load_config(), meta.get("path"))   # Jarvis: its own compaction
        kind = item.get("kind") or "user"
        voices = [v for v in item.get("voice") or [] if isinstance(v, dict) and v.get("path")]
        self.turn_at = time.time()                     # its message's time: on_turn_end finds this turn by it
        log_start = store.log_size(self.sid)           # the history before this turn (what a new thread catches up on)
        store.append_log(self.sid, {"type": "mx_user", "text": item.get("text") or "",
                                    "attachments": item.get("attachments") or [],
                                    "source": item.get("source") or "web", "kind": kind,
                                    **({"voice": [str(v["path"]) for v in voices]} if voices else {}),
                                    **({"client_ids": item["client_ids"]} if item.get("client_ids") else {}),
                                    **_sender(item), **_mentions_shown(item), "at": self.turn_at})
        if voices:
            heard, err = self._voice(item, voices)
            if heard is None:                          # stopped, or nothing to send: no Claude call
                return err
            item = heard
        cwd = self._cwd(cfg, meta)
        if cwd is None:
            err = f"Topic folder not found: {meta.get('path')!r}"
            self.note(err, "error")
            self._record(Attempt(rc=1, stderr=err), item)
            return err
        mode = effective_mode(meta, cfg)
        # Plan mode: a read-only turn that ends with a plan; the user validates it (approve_plan) before
        # anything is changed. Compact / hand-off summaries run as usual.
        plan = bool(meta.get("plan_mode")) and kind not in ("compact", "handoff")
        if plan:
            mode = "plan"
        if meta.get("plan_ready"):
            store.update(self.sid, plan_ready=False)
        code = None if plan or kind in ("compact", "handoff") else self._code_start(meta, cwd)
        from maxxing import agents                      # an agent folder: its model and tool lists
        env = meta.get("env") or {}
        agent = agents.run_settings(meta.get("path") or "", env.get("MAXXING_AGENT_OUTSIDE") == "1",
                                    session=self.sid, group=str(env.get("MAXXING_AGENT_GROUP") or ""),
                                    manager=agents.manager_turn(meta))
        eng = engines.active(cfg)                       # one engine for the whole of Harness (Settings -> Engine)
        # the session's, else the agent's choice when it is one of this engine's models, else the engine's default
        # (a session chosen on another engine keeps its choice for when Harness comes back to that engine)
        own = (meta.get("model") or "").strip()
        model = own if own and engines.model_fits(eng, own) else \
            engines.resolve_model(eng, (agent.get("model") or "").strip(), cfg)
        if agent.get("manager") and not plan:           # the owner's conversation with an agent: like a session of
            # its topic, not the mode of its runs (the agent folder's path would give the agent's own mode back)
            mode = effective_mode({**meta, "permission_mode": "", "path": agents.topic_of(meta.get("path") or "")}, cfg)
        approval: list[str] = []                        # the agent asks before risky tools: Allow / Deny in the UI
        ask = mode == "ask"                             # the topic's mode `ask`: the same, for any session
        if ask:
            mode = "default"
        # an agent's run has its own walls (its sandbox, its rules); without its sandbox, the topic's one applies
        box = mode == "sandbox" and (not agent or bool(agent.get("manager")) or not agent.get("sandbox")) and not plan
        if mode == "sandbox" and not box:
            mode = "acceptEdits"
        extra = agent.get("settings")
        if box:                                         # the topic's sandbox: what leaves it is asked to the owner
            from maxxing import agent_guard
            if not agent_guard.available()["ok"]:
                err = TOPIC_SANDBOX_ERROR + ", ".join(agent_guard.available()["missing"]) + ")."
                self.note(err, "error")
                self._record(Attempt(rc=1, stderr=err), item)
                return err
            topic = agents.topic_of(meta.get("path") or "") if agent else str(meta.get("path") or "")
            extra = agent_guard.merge(extra or {}, agent_guard.topic_settings(topic, cwd))
            if engines.caps(eng)["sandbox"] == "native":    # Harness' own sandbox: nothing is retried outside
                approval = approval_args(self.sid, "", cfg.get("approval_timeout_s"))
        if agent.get("sandbox"):                        # Claude Code's sandbox; never bypass (domains not enforced)
            from maxxing import agent_guard
            if not agent_guard.available()["ok"]:
                err = SANDBOX_ERROR + ", ".join(agent_guard.available()["missing"]) + ")."
                self.note(err, "error")
                self._record(Attempt(rc=1, stderr=err), item)
                return err
            mode = agent_guard.mode(mode)
        if (agent.get("approvals") or ask) and not plan:
            if agent.get("approvals_forced") and meta.get("fresh", True):
                self.note("Started by an outside event: asks before risky actions (agent setting: trust outside events)")
            mode = "default"
            approval = approval_args(self.sid, str(meta.get("path") or "") if agent else "",
                                     agent.get("approval_timeout_s") or cfg.get("approval_timeout_s"))
        self.asks = None if not approval else {          # Claude Code's own questions (can_use_tool): asked too
            "folder": str(approvals_dir()), "session": self.sid,
            "agent_path": str(meta.get("path") or "") if agent else "",
            "timeout": _approval_timeout(agent.get("approval_timeout_s") or cfg.get("approval_timeout_s"))}
        why = engines.unsupported(eng, plan=plan, mode=mode, agent=bool(agent), approvals=bool(approval),
                                  sandbox=box or bool(agent.get("sandbox")),
                                  tools=_agent_tools(agent.get("args") or []))
        unreachable = providers.missing_for(cfg, eng, model)
        if why or unreachable:                          # never run on another engine behind the user's back
            err = (ENGINE_REFUSED.format(label=engines.caps(eng)["label"], why=why) if why else
                   f"The model {model} cannot be reached: {unreachable}.")
            self.note(err, "error")
            self._record(Attempt(rc=1, stderr=err), item)
            return err
        self.engine, self.thread = eng, engines.thread_key(eng, model)
        catch = self._switch_thread(meta, self.thread, log_start)
        mcp_plan = mcp_auto.plan(self.sid, cfg, meta, cwd, item.get("text") or "")   # MCP servers this turn needs
        copy = _copy_note(meta, cwd)
        web = browser_args(self.sid, str(meta.get("path") or ""), agent) if not plan else []
        dev = devices_args(self.sid, str(meta.get("path") or ""), agent, web) if not plan else []
        # the levels above: never loaded otherwise (another engine never follows the approved imports)
        memory = spawn.upper_memory(cwd, cfg.get("workspace") or "", force=engines.caps(eng)["memory"] == "injected")
        allow = workspace_allowed(meta.get("path") or "") if not agent and (mode == "default" or box) else []
        # a report read by Jarvis may carry its own effort (jarvis.settings report_effort): this turn only
        effort = str((item.get("relay") or {}).get("effort") or meta.get("effort") or "").strip()

        def argv(mcp: mcp_auto.Plan) -> list[str]:
            hint = "\n\n".join(x for x in (mcp.hint, spawn.CRON_SILENT if item.get("silent_ok") else "", copy,
                                           memory) if x)
            b = [*engines.command(eng), "-p", "--output-format", "stream-json", "--verbose"]
            b += spawn.permission_args(mode)[0] + spawn.settings_args(cfg, extra, allow)
            b += spawn.agents_args(cfg, "\n\n".join(x for x in (agent.get("system_note"), hint,
                                                                  BROWSER_NOTE if web else "",
                                                                  DEVICES_NOTE if dev else "") if x))
            if not agent:                               # a topic's agents with `subagent` on: callable from its sessions
                from maxxing import agent_format
                b += agent_format.subagents_args(meta.get("path") or "")
            b += ["--model", providers.cli_model(eng, model)] if model else []
            b += ["--effort", effort] if effort in spawn.EFFORTS and effort in engines.caps(eng)["effort"] else []
            b += agent.get("args") or []
            return b + mcp.args + approval + web + dev
        base = argv(mcp_plan)
        env = spawn.claude_env(meta.get("env") or {}, mode, agent.get("keys") if agent else None,
                               path=str(meta.get("path") or ""))
        for k, v in providers.engine_env(cfg, eng, model, agent=bool(agent)).items():   # the keys selected in Settings -> Providers
            if v:
                env[k] = v
            else:
                env.pop(k, None)                        # Claude Code on OpenRouter: never its own credentials
        env["MAXXING_SESSION"] = self.sid               # `maxxing mcp load` run by the turn finds its session
        window = spawn.compact_window(cfg)              # the session's own threshold (Jarvis), else the server's
        if window:
            env["CLAUDE_CODE_AUTO_COMPACT_WINDOW"] = str(window)
        if copy:                                        # a separate copy: its folder and its own ports
            wt = meta["worktree"]
            env["MAXXING_COPY_PATH"] = str(wt.get("path") or "")
            if wt.get("port"):
                env["MAXXING_PORT"] = str(wt["port"])
        if meta.get("seed") and meta.get("fresh", True):   # first message after a compaction: it carries the summary
            item = {**item, "preface": "\n\n".join(p for p in (meta["seed"], item.get("preface") or "") if p)}
        if catch:                                      # this engine's thread missed part of the session: it reads it
            item = {**item, "preface": "\n\n".join(p for p in (catch, item.get("preface") or "") if p)}

        def make_prompt(it: dict) -> str:
            t = (PLAN_PREFACE if plan else "") + build_prompt(it)
            return user_message(t) if STREAM_INPUT else t   # always a user message: stdin stays open (steer)
        prompt = make_prompt(item)
        if STREAM_INPUT:
            base += ["--input-format", "stream-json"]
        timeout_s = meta.get("timeout_s")

        csid, fresh = meta.get("csid") or self.sid, bool(meta.get("fresh", True))
        live = self.proc
        launch = (tuple(base), cwd, tuple(sorted(env.items())))
        core = (tuple(argv(mcp_auto.NO_PLAN)), bool(cfg.get("mcp_auto")), cwd, launch[2])
        if handed and live is not None and self.proc_launch != launch and not item.get("steer"):
            lacks = mcp_auto.missing(self.proc_plan or mcp_plan, mcp_plan)
            if self.proc_core == core and not lacks:
                pass                                   # only mcp_auto's choice moved and the message names no server
                                                       # the process lacks: it stays, its background tasks too
            else:
                handed = False                         # Plan mode, model, permissions or MCP changed: a new process
                if live.alive() and self.proc_core == core:
                    self.note(f"This message needs the MCP server {', '.join(lacks)}, which was not loaded: Claude "
                              "was started again and its background tasks were stopped.", "warn")
                elif live.alive():
                    self.note("The settings of this session changed: its background tasks were stopped.", "warn")
        if live is not None and (item.get("steer") or handed) and live.stream and not live.stdin.closed \
                and live.alive() and not fresh:        # the steered (or next) message joins the running process
            mcp_plan = self.proc_plan or mcp_plan      # what that process was given, not what a new one would get
            a = self._attempt_in(live, prompt, timeout_s, csid, store.thread_prev_cost(meta, csid))
            a.prev_est = store.thread_estimated(meta, csid)
        else:
            self._end_proc()
            self.proc_launch, self.proc_core, self.proc_plan = launch, core, mcp_plan
            if not fresh:
                _free_stale_claim(csid, env)
            a = self.attempt(base + (["--session-id", csid] if fresh else ["--resume", csid]),
                             prompt, cwd, env, timeout_s, hold=not fresh, csid=csid,
                             prev_total=0.0 if fresh else store.thread_prev_cost(meta, csid),
                             prev_est=0.0 if fresh else store.thread_estimated(meta, csid))
        a.fresh = fresh
        if a.handover:
            self.keep_proc = True
        if fresh and a.rc != 0 and not a.saw_init and not a.stopped and not a.handover and _thread_exists(a):
            # the thread was created by an earlier turn killed before Harness recorded it: resume it
            store.update(self.sid, fresh=False)
            fresh = False
            _free_stale_claim(csid, env)               # that killed turn's process may still claim the thread
            a = self.attempt(base + ["--resume", csid], prompt, cwd, env, timeout_s, hold=True, csid=csid,
                             prev_total=store.thread_prev_cost(meta, csid), prev_est=store.thread_estimated(meta, csid))
            a.fresh = False
        if not fresh and a.rc != 0 and not a.saw_init and not a.stopped and not a.handover and _resume_lost(a):
            csid = str(uuid.uuid4())
            store.update(self.sid, csid=csid, fresh=True)
            lost = "" if catch else history_text(self.sid, 0, log_start)   # the whole history, once (a catch-up
            if lost:                                   # already carries what this thread missed)
                prompt = make_prompt({**item, "preface": "\n\n".join(p for p in (CATCH_UP.format(
                    how="the previous thread of this conversation was lost, a new one starts.", since="",
                    text=lost), item.get("preface") or "") if p)})
            self.note("The previous conversation thread was no longer available. A new thread was started in "
                      "this session" + (", given the history above." if lost or catch else
                                        ": the history above is kept, but it was not given to it."), "warn")
            a = self.attempt(base + ["--session-id", csid], prompt, cwd, env, timeout_s, hold=False, csid=csid)
            a.fresh = True
        else:
            for line in a.held:                        # not a lost thread: keep what it printed
                self._write_line(line)
        if approval:                                   # nobody can use an answer any more
            approval_mcp.expire(approvals_dir(), session=self.sid)
        if web:                                        # the browser is no longer this turn's
            browser_done(self.sid)
        if dev:                                        # nor the devices
            devices_done(self.sid)
        if a.saw_init:
            with store.edit(self.sid) as m:
                m["fresh"] = False
                m.pop("seed", None)                    # the thread holds the summary now
                m["thread_log_at"] = store.log_size(self.sid)   # what this thread has seen (a later catch-up)
        if a.stopped and self.interrupted and not a.timed_out:
            self.note("Interrupted to take your new message into account - Harness continues the task with it."
                      + (" Background tasks keep running." if a.handover else ""))
        elif a.stopped:
            self.note("Stopped." if not a.timed_out else f"Turn stopped after {timeout_s} s (timeout).",
                      "warn")
        if code is not None:
            self._code_end(code, a.touched, cwd)
        store.append_log(self.sid, {"type": "mx_done", "code": a.rc, "stderr": a.stderr[-STDERR_TAIL:],
                                    "stopped": a.stopped and not a.timed_out,
                                    "timed_out": a.timed_out, "at": time.time()})
        err = self._record(a, item)
        if plan and err is None and not a.stopped:
            store.update(self.sid, plan_ready=True)
        self._post(item, a, err)
        if a.handover:                                 # the steered message runs next, in the same process
            return err
        self._mcp_after(item, a, err, cfg, meta, mcp_plan, plan)
        if not plan:
            self._auto_compact(item, a, err, cfg)
        return err

    # ---- Changes view: photos of the session's repositories before / after the turn ---------------------------
    def _code_start(self, meta: dict, cwd: str) -> tuple[int, dict[str, str]] | None:
        """Photograph the repositories this session works in (its folder's, and the ones it changed before).
        Never fails the turn: a repository git cannot read is skipped."""
        try:
            repos = list(meta.get("code_repos") or [])
            here = codediff.repo_of(cwd)
            if here is not None:
                repos.insert(0, str(here))
            n = int(meta.get("code_turn") or 0) + 1
            store.update(self.sid, code_turn=n)
            return n, codediff.turn_start(self.sid, n, [r for r in repos if os.path.isdir(r)])
        except Exception as e:                         # noqa: BLE001 - the Changes view is never worth a failed turn
            self.note(f"Changes view: no photo before this turn ({e})"[:300], "warn")
            return None

    def _code_end(self, code: tuple[int, dict[str, str]], touched: set[str], cwd: str) -> None:
        n, pre = code
        try:
            entry = codediff.turn_end(self.sid, n, pre, touched, cwd)
        except Exception as e:                         # noqa: BLE001
            self.note(f"Changes view: no photo after this turn ({e})"[:300], "warn")
            return
        if not entry:
            return
        store.append_log(self.sid, {"type": "mx_changes", **entry, "at": time.time()})
        with store.edit(self.sid) as m:
            roots = [r["root"] for r in entry["repos"]] + list(m.get("code_repos") or [])
            m["code_repos"] = list(dict.fromkeys(roots))[:MAX_CODE_REPOS]
            base = dict(m.get("code_base") or {})
            for r in entry["repos"]:
                base.setdefault(r["root"], r["pre"])   # the session's first photo of each repository
            m["code_base"] = base

    def _mcp_after(self, item: dict, a: Attempt, err: str | None, cfg: dict, meta: dict,
                   mcp_plan: mcp_auto.Plan, plan: bool) -> None:
        """Remembers the MCP servers the topic used and the claude.ai connectors seen; when the turn asked for a
        server it was not given (`maxxing mcp load`), queues a continuation first - at most CONTINUE_MAX in a row."""
        try:
            if a.mcp_used:
                mcp_auto.record_used(str(meta.get("path") or ""), a.mcp_used)
            if not mcp_plan.args and a.connectors is not None:     # a full list only when nothing was restricted
                mcp_auto.record_connectors(a.connectors)
            if not mcp_plan.args or err is not None or a.stopped or plan:
                return
            before = set(meta.get("mcp_loaded") or [])
            given = {mcp_auto.norm(n) for n in mcp_plan.loaded}
            now = (store.read(self.sid) or {}).get("mcp_loaded") or []
            new = [n for n in now if isinstance(n, str) and n not in before and mcp_auto.norm(n) not in given]
            if not new:
                return
            streak = int(item.get("mcp_continue") or 0) + 1
            if streak > mcp_auto.CONTINUE_MAX:
                self.note(f"MCP server {', '.join(new)} loaded for the next message (Harness did not continue by "
                          "itself again).")
                return
            with store.edit(self.sid) as m:
                m["queue"] = [mcp_auto.continue_item(new, streak)] + (m.get("queue") or [])
            self.note(f"MCP server {', '.join(new)} loaded: Harness continues the turn.")
        except Exception as e:                         # noqa: BLE001 - never fails a turn
            self.note(f"MCP auto-loading: {e}"[:300], "warn")

    def _voice(self, item: dict, voices: list[dict]) -> tuple[dict | None, str | None]:
        """A voice message sent directly: wait for its transcription (done by the server, voicejobs.py), show it
        (`mx_voice`) and return the item whose text Claude gets. -> (item, None), or (None, error | None when
        stopped) - nothing is sent then."""
        ids = [str(v.get("id") or "") for v in voices]
        deadline, jobs = time.time() + VOICE_WAIT_S, {}
        self.voice_wait = True
        try:
            while not self.stop_flag.is_set():
                jobs = (store.read(self.sid) or {}).get("voice_jobs") or {}
                if not isinstance(jobs, dict):
                    jobs = {}
                if all((jobs.get(j) or {}).get("state") in ("done", "error") or j not in jobs for j in ids):
                    break
                if time.time() > deadline:
                    break
                self.stop_flag.wait(VOICE_POLL_S)
        finally:
            self.voice_wait = False
        with store.edit(self.sid) as m:
            left = m.get("voice_jobs")
            if isinstance(left, dict):
                for j in ids:
                    left.pop(j, None)
                if not left:
                    m.pop("voice_jobs", None)
        if self.stop_flag.is_set():
            store.append_log(self.sid, {"type": "mx_voice", "text": "", "error": None, "stopped": True,
                                        "at": time.time()})
            self.note("Stopped.", "warn")
            return None, None
        texts, errors = [], []
        for j in ids:
            job = jobs.get(j) if isinstance(jobs.get(j), dict) else {}
            if job.get("state") == "done" and str(job.get("text") or "").strip():
                texts.append(str(job["text"]).strip())
            elif job.get("state") == "done":
                errors.append("nothing was heard in the recording")
            else:
                errors.append(str(job.get("error") or ("the transcription took too long" if job
                                                         else "the transcription was cancelled")))
        heard = "\n\n".join(texts)
        store.append_log(self.sid, {"type": "mx_voice", "text": heard, "error": "; ".join(errors)[:500] or None,
                                    "at": time.time()})
        if not texts and not (item.get("text") or "").strip() and not item.get("attachments"):
            err = f"Voice message not transcribed: {'; '.join(errors)}"[:300]
            self.note(err + ". The recording is kept above (play it, or send it again).", "error")
            return None, err
        paths = ", ".join(str(v["path"]) for v in voices)
        text = "\n\n".join(t for t in (item.get("text") or "", heard) if t.strip())
        return {**item, "text": text, "preface": "\n\n".join(
            p for p in (item.get("preface") or "", VOICE_PREFACE.format(paths=paths)) if p)}, None

    def _auto_compact(self, item: dict, a: Attempt, err: str | None, cfg: dict) -> None:
        """After a turn that ended with a big context: a summary turn runs next (before any waiting message) and
        the session continues in a fresh thread seeded with it - every later call stops re-sending the history."""
        limit = config.int_setting(cfg, "auto_compact_tokens")
        if limit <= 0 or err is not None or a.stopped or not a.context_tokens:
            return
        asked = max(limit, AUTO_COMPACT_MIN)
        window = store.context_window_of(a.result or {}, a.real_model) or store.known_windows().get(a.real_model or "")
        limit = resume.fit(asked, window)              # a model with a small window: summarized well before its end
        if a.context_tokens < limit or (item.get("kind") or "user") not in ("user", "seed"):
            return
        with store.edit(self.sid) as m:
            q = m.get("queue") or []
            if store.unattended(m) or m.get("plan_ready") or any(x.get("kind") in ("compact", "handoff") for x in q):
                return
            try:
                base = int(m.get("base_tokens") or 0)  # what a fresh thread costs anyway (CLAUDE.md, memory...)
            except (TypeError, ValueError, OverflowError):
                base = 0
            if base and a.context_tokens - base < limit // 2:
                return                                 # mostly fixed context: a summary would save nothing
            m["queue"] = [{"text": SUMMARY_PROMPT, "attachments": [], "source": "system", "kind": "compact",
                           "auto": True, "at": time.time()}] + q
        small = f" - this model's window is {window // 1000}k" if window and limit < asked else ""
        self.note(f"The context reached {a.context_tokens // 1000}k tokens: Harness summarizes this session and "
                  f"continues in a fresh thread (automatic compaction, Settings -> Engine{small}). The history stays "
                  "displayed here.")

    def _switch_thread(self, meta: dict, key: str, log_start: int) -> str:
        """Each engine keeps its own thread of the session (engines.thread_key): a turn on another one than the last
        (Harness switched engine, a model of another provider) puts the current thread aside under `engine_threads`
        and goes on with that one's (a fresh one the first time). Returns the catch-up text: what the session said
        since that thread last took part, from Harness's own history ("" when it missed nothing)."""
        owner = str(meta.get("csid_engine") or engines.DEFAULT)
        if owner == key:
            return ""
        ran = "thread_log_at" in meta or not meta.get("fresh", True)
        if not ran:                                    # the current thread never ran: it simply becomes this one's
            store.update(self.sid, csid_engine=key)
            meta["csid_engine"] = key
            return ""
        threads = dict(meta.get("engine_threads") or {})
        csid = meta.get("csid") or self.sid
        tc = meta.get("thread_cost") if (meta.get("thread_cost") or {}).get("csid") == csid else None
        threads[owner] = {"csid": csid, "fresh": bool(meta.get("fresh", True)), "thread_cost": tc,
                          "log_at": int(meta.get("thread_log_at", log_start) or 0),
                          **({"seed": meta["seed"]} if meta.get("seed") else {})}
        nxt = threads.pop(key, None) or {"csid": str(uuid.uuid4()), "fresh": True, "log_at": 0}
        # its running cost goes with it: a turn's cost is told by difference with the thread's last total
        ch = {"engine_threads": threads, "csid": nxt["csid"], "fresh": bool(nxt["fresh"]), "csid_engine": key,
              "thread_cost": nxt.get("thread_cost"), "thread_log_at": int(nxt.get("log_at") or 0),
              "seed": nxt.get("seed")}
        store.update(self.sid, **ch)
        meta.update(ch)
        text = history_text(self.sid, int(nxt.get("log_at") or 0), log_start)
        label = engines.caps(key.split("@", 1)[0])["label"]
        if not text:
            return ""
        self.note(f"{label} takes this conversation over: it was given what was said before (Harness's history).")
        back = bool(nxt.get("log_at"))
        return CATCH_UP.format(how=f"{label} takes this conversation over" + (" again." if back else "."),
                               since=" since you last took part" if back else "", text=text)

    @staticmethod
    def _cwd(cfg: dict, meta: dict) -> str | None:
        if meta.get("worktree"):                       # a separate copy of the topic's repository (worktrees.py)
            from .. import worktrees
            copy = worktrees.cwd_of(meta)
            if copy:
                return copy
        root = Path(cfg.get("workspace") or "/").resolve()
        cwd = (root / (meta.get("path") or "")).resolve()
        if cwd != root and root not in cwd.parents:
            return None
        return str(cwd) if cwd.is_dir() else None

    def attempt(self, args: list[str], prompt: str, cwd: str, env: dict, timeout_s: object,
                hold: bool, csid: str = "", prev_total: float = 0.0, prev_est: float = 0.0) -> Attempt:
        """Run one claude process, streaming its stdout into the raw log. `prev_total`: the running cost Claude
        last reported for thread `csid` (to tell this turn's own cost). Holds the Claude Code update lock (shared)
        while the process runs: an automatic update never replaces the files of a running Claude, and waits for it."""
        fd = _claude_in_use(self.note)                 # released with the process (_release), even after a steer
        return self._attempt(args, prompt, cwd, env, timeout_s, hold, csid, prev_total, fd, prev_est)

    def _attempt(self, args: list[str], prompt: str, cwd: str, env: dict, timeout_s: object,
                 hold: bool, csid: str = "", prev_total: float = 0.0, lock_fd: int | None = None,
                 prev_est: float = 0.0) -> Attempt:
        a = Attempt(csid=csid, prev_total=prev_total, prev_est=prev_est, t0=time.time())
        oom_before = _oom_kills()
        try:
            p = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, bufsize=1, start_new_session=True)
        except (OSError, ValueError) as e:                # ValueError: a NUL in an argument (an old session's model)
            a.stderr = f"Cannot start Claude ({args[0]}): {e}"
            if lock_fd is not None:
                os.close(lock_fd)
            return a
        err_chunks: list[str] = []
        t_err = threading.Thread(target=_stderr_tail, args=(p.stderr, err_chunks), daemon=True)
        t_err.start()
        stream = "--input-format" in args and args[args.index("--input-format") + 1:][:1] == ["stream-json"]
        pr = _Proc(p=p, stdin=_Stdin(p.stdin), lines=_lines_until_exit(p), err_chunks=err_chunks, t_err=t_err,
                   lock_fd=lock_fd, oom_before=oom_before, stream=stream and STREAM_INPUT)
        with self.lock:
            self.child = p
            self.proc = pr
        if self.stop_flag.is_set():                    # stop arrived while starting
            self._kill_child()
        pr.stdin.send(prompt)
        pr.sent()
        if not pr.stream:                              # plain text prompt: Claude reads to EOF
            pr.stdin.close()
        return self._read(pr, a, timeout_s, hold)

    def _attempt_in(self, pr: _Proc, prompt: str, timeout_s: object, csid: str, prev_total: float) -> Attempt:
        """The steered message, written to the claude process the interrupted turn ran in."""
        a = Attempt(csid=csid, prev_total=prev_total, t0=time.time(), saw_init=True)
        pr.interrupt_at = None
        pr.sent()
        if not pr.stdin.send(prompt):                  # closed meanwhile: the reading ends with the process
            a.stderr = "Claude's input was closed before the message could be sent."
        return self._read(pr, a, timeout_s, hold=False)

    def _read(self, pr: _Proc, a: Attempt, timeout_s: object, hold: bool) -> Attempt:
        """Claude's output into the log until the process ends - or until a steer hands it over (a.handover)."""
        p = pr.p
        timer = None
        looked = 0.0                                   # last look at the queue while only background tasks ran
        if timeout_s:
            def on_timeout() -> None:
                a.timed_out = True
                self.stop_flag.set()
                self._kill_child()
            timer = threading.Timer(float(timeout_s), on_timeout)
            timer.daemon = True
            timer.start()
        try:
            for raw in pr.lines:
                line = raw.strip()
                if line:
                    ev = _parse(line)
                    if ev is not None and ev.get("type") == "stream_event":   # partial text: never logged
                        ev, line = None, ""
                    if ev is not None and ev.get("type") == "control_request" and pr.stream:
                        self._can_use_tool(pr, ev)
                    if ev is not None:
                        self._observe(ev, a)
                        pr.track(ev)
                        if ev.get("type") == "result" and a.thread_total is not None:
                            # a lost turn's estimate may be written after this turn started (on_turn_end): read now
                            est = store.thread_estimated(store.read(self.sid) or {}, a.csid)
                            if est > a.prev_est:
                                a.prev_est = est
                                a.turn_cost = store.turn_cost(a.thread_total, a.prev_total, est)
                            ev["mx_turn_cost"] = a.turn_cost   # shown per turn in the thread (normalize.py)
                        if clip.keep_event(ev):            # not progress-only lines (thinking_tokens)
                            clip.clip_event(ev)            # huge tool outputs / the init lists never reach the log
                            if ev.get("type") == "system" and ev.get("subtype") == "init" and pr.inits > 1:
                                ev["mx_same_proc"] = True  # not a new process: what its earlier turns left
                                                           # running in the background still runs
                            ev.setdefault("mx_at", time.time())
                            line = json.dumps(ev, ensure_ascii=False)
                        else:
                            line = ""
                    if line:
                        if hold and not a.saw_init:
                            a.held.append(line)
                        else:
                            if a.held:
                                for h in a.held:
                                    self._write_line(h)
                                a.held = []
                            self._write_line(line)
                if self.steer_pending and self._steer_step(pr):
                    for h in a.held:
                        self._write_line(h)
                    a.held = []
                    a.handover, a.rc = True, 0
                    a.stopped = pr.interrupt_at is not None    # a step was cut short (else: only background tasks ran)
                    return a                       # (stderr: reported once, when the process ends)
                if self.inject_pending and (a.saw_init or not hold):   # (a resume that may still fail: wait)
                    self._inject_step(pr)
                settled = pr.settle()
                if pr.stream and pr.turn_done and not pr.tasks and settled and not pr.stdin.closed:
                    pr.stdin.close()                   # the turn is over: Claude exits (as with a text prompt)
                elif pr.stream and pr.turn_done and not pr.stdin.closed and pr.alive() \
                        and not self.stop_flag.is_set() and time.monotonic() - looked >= 1.0:
                    # Claude answered, only background tasks run (a dev server may never end) or the last one
                    # just ended: a message sent meanwhile goes to the same process at once instead of waiting
                    # in the queue for the tasks.
                    looked = time.monotonic()
                    if self._queued():
                        for h in a.held:
                            self._write_line(h)
                        a.held = []
                        a.handover, a.rc = True, 0
                        return a
        finally:
            if timer:
                timer.cancel()
        a.rc = p.wait()
        if a.rc in (-9, 137) and pr.oom_before is not None:
            a.oom = (_oom_kills() or 0) > pr.oom_before
        pr.stdin.close()
        pr.t_err.join(timeout=5)
        a.stderr = "".join(pr.err_chunks).strip()[-STDERR_TAIL:]
        a.stopped = self.stop_flag.is_set()
        with self.lock:
            if self.proc is pr:
                self.proc = None
        self._release(pr)
        return a

    def _queued(self) -> bool:
        q = (store.read(self.sid) or {}).get("queue") or []
        return bool(q) and isinstance(q[0], dict) and not q[0].get("held")

    def _inject_step(self, pr: _Proc) -> None:
        """One pending inject: the head of the queue, when it is an `inject` item for this turn, is written to the
        running claude process and leaves the queue (with its `mx_user` line) - atomically, under the session lock,
        and in the thread that closes stdin: written before the close or not at all. Otherwise the item loses its
        `inject` mark and stays queued: it runs after the turn, like any queued message."""
        self.inject_pending = False
        with store.edit(self.sid) as m:
            q = m.get("queue") or []
            head = q[0] if q and isinstance(q[0], dict) else None
            if head is None or not head.get("inject"):
                return
            ok = (head.get("inject") == self.turn_id and pr.stream and not pr.stdin.closed and pr.alive()
                  and not pr.turn_done and not self.steer_pending and not self.stop_flag.is_set()
                  and (self.current or {}).get("kind") not in ("compact", "handoff"))
            if ok:
                ok = pr.stdin.send(user_message(build_prompt(head)))
            if not ok:
                head.pop("inject", None)               # runs after the turn instead
                m["queue"] = q
                if not pr.turn_done:                   # (turn over: it runs right away anyway)
                    self.note("Your message could not be added to the running turn: it will be sent when the turn "
                              "ends.")
                return
            q.pop(0)
            m["queue"], m["updated"] = q, time.time()
            # a relayed message now part of this turn: the turn's own sends count from its hops (MAX_HOPS holds)
            m["turn_hops"] = max(int(m.get("turn_hops") or 0), int((head.get("relay") or {}).get("hops") or 0))
            refs = list(head.get("refs") or [])
            if refs:                                   # Telegram: answered by this turn
                self.injected_refs += refs
                m["turn_refs"] = list(m.get("turn_refs") or []) + refs
            store.append_log(self.sid, {"type": "mx_user", "text": head.get("text") or "",
                                        "attachments": head.get("attachments") or [],
                                        "source": head.get("source") or "web", "kind": "user", "injected": True,
                                        **({"client_ids": head["client_ids"]} if head.get("client_ids") else {}),
                                        **_sender(head), **_mentions_shown(head), "at": time.time()})

    def _steer_step(self, pr: _Proc) -> bool:
        """One pass of a pending steer: True when the process can take the steered message now (the step it was
        on has ended). Interrupts the running step first; falls back to killing the turn when Claude's input is
        closed or the interrupt gets no answer."""
        if pr.stdin.closed or not pr.alive():
            self.steer_pending = False
            self.stop_flag.set()
            self._kill_child()
            return False
        if pr.turn_done:                               # nothing (left) to interrupt: only background tasks run
            self.steer_pending = False
            return True
        if pr.interrupt_at is None:
            pr.interrupt_at = time.monotonic()
            pr.stdin.send(json.dumps({"type": "control_request", "request_id": "mx-" + uuid.uuid4().hex[:12],
                                      "request": {"subtype": "interrupt"}}) + "\n")
        elif time.monotonic() - pr.interrupt_at > INTERRUPT_WAIT_S:
            self.steer_pending = False                 # Claude did not stop: the old way
            self.stop_flag.set()
            self._kill_child()
        return False

    def _can_use_tool(self, pr: _Proc, ev: dict) -> None:
        """Claude Code's own permission question on the control channel (stream-json input), e.g. the sandbox asking
        to reach a host that is not in the agent's domains (`SandboxNetworkAccess`): asked like any approval when
        the turn has approvals (Allow / Deny, in a thread: the reading goes on), else denied at once - unanswered,
        the turn would wait until its timeout."""
        req = ev.get("request") if isinstance(ev.get("request"), dict) else {}
        rid = ev.get("request_id")
        if req.get("subtype") != "can_use_tool" or not isinstance(rid, str):
            return
        inp = req.get("input") if isinstance(req.get("input"), dict) else {}
        ctx = getattr(self, "asks", None)

        def answer() -> None:
            if ctx:
                try:
                    r = approval_mcp.ask({"tool_name": req.get("tool_name"), "input": inp,
                                          "tool_use_id": req.get("tool_use_id")}, ctx=ctx)
                except Exception as e:  # noqa: BLE001 - never leaves Claude waiting
                    r = {"behavior": "deny", "message": f"The request could not be asked: {e}"}
            else:
                r = {"behavior": "deny", "message": "Not allowed in this run (the owner was not asked)."}
            if r.get("behavior") == "allow":
                r = {"behavior": "allow", "updatedInput": inp}
            pr.stdin.send(json.dumps({"type": "control_response", "response": {
                "subtype": "success", "request_id": rid, "response": r}}) + "\n")

        threading.Thread(target=answer, daemon=True).start()

    def _write_line(self, line: str) -> None:
        with open(store.log_path(self.sid), "a") as f:
            f.write(line + "\n")

    def _observe(self, ev: dict, a: Attempt) -> None:
        t = ev.get("type")
        if a.start_s is None and a.t0:
            a.start_s = round(time.time() - a.t0, 3)
        if t == "assistant":                           # subagents' calls count too
            for b in (ev.get("message") or {}).get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    srv = mcp_auto.tool_server(b.get("name"))
                    if srv:
                        a.mcp_used.add(srv)
                    if b.get("name") in WRITE_TOOLS:
                        inp = b.get("input") or {}
                        target = inp.get("file_path") or inp.get("notebook_path")
                        if isinstance(target, str) and target and len(a.touched) < 500:
                            a.touched.add(target)
        if t == "system" and ev.get("subtype") == "init":
            a.saw_init = True
            a.connectors = mcp_auto.connectors_of_init(ev)
        elif t == "assistant" and not ev.get("parent_tool_use_id"):
            if a.first_s is None and a.t0:
                a.first_s = round(time.time() - a.t0, 3)
            msg = ev.get("message") or {}
            if msg.get("model") and not str(msg["model"]).startswith("<"):
                a.real_model = msg["model"]
            u = msg.get("usage") or {}
            if u:
                a.context_tokens = sum(int(u.get(k) or 0) for k in
                                       ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if a.first_context is None:
                    a.first_context = a.context_tokens
            for b in msg.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "text" and (b.get("text") or "").strip():
                    a.final_text = b["text"]
        elif t == "rate_limit_event" and self.thread == engines.DEFAULT:   # the Claude subscription's limits
            claude_auth.record_limits(ev.get("rate_limit_info"))
        elif t == "result":
            a.result = ev
            if ev.get("total_cost_usd") is not None:
                a.thread_total = float(ev.get("total_cost_usd") or 0)
                a.turn_cost = store.turn_cost(a.thread_total, a.prev_total, a.prev_est)
            if isinstance(ev.get("result"), str) and ev["result"].strip():
                a.final_text = ev["result"]
            mu = ev.get("modelUsage")
            if isinstance(mu, dict) and mu and not a.real_model:
                a.real_model = next(iter(mu))

    def _record(self, a: Attempt, item: dict) -> str | None:
        """Update the meta after a turn; returns the error string (None when ok)."""
        res = a.result or {}
        ok = a.rc == 0 and not res.get("is_error") and not a.stopped
        err = None
        if not ok and not (a.stopped and not a.timed_out):
            errors = res.get("errors") if isinstance(res.get("errors"), list) else []
            err = ("; ".join(str(e) for e in errors) or a.stderr or
                   ("Turn stopped (timeout)" if a.timed_out else "")
                   or f"{engines.caps(self.engine)['label']} exited with code {a.rc}")[-300:]
            if a.oom and not a.timed_out:
                err = OOM_ERROR
            elif res.get("subtype") == "error_max_budget_usd":   # `--max-budget-usd` of an agent folder
                err = BUDGET_ERROR
        if not (a.stopped and not a.timed_out) and self.thread == engines.DEFAULT:   # Claude's sign-in state
            auth_err = _auth_error(a, ok)
            if auth_err:
                err = auth_err
                claude_auth.record(False, auth_err, "turn")
            elif ok and a.result is not None:
                claude_auth.record(True, None, "turn", res.get("credential_expires_at"))
        cost = a.turn_cost if a.turn_cost is not None else res.get("total_cost_usd")
        with store.edit(self.sid) as m:
            if a.thread_total is not None and a.csid:
                m["thread_cost"] = {"csid": a.csid, "total": a.thread_total}
            m["turns"] = int(m.get("turns") or 0) + 1
            m["cost_usd"] = round(float(m.get("cost_usd") or 0) + float(cost or 0), 6)
            if a.result is not None:
                store.add_usage(m, res.get("usage"), float(cost or 0), time.time(), self.engine)
            if a.real_model:
                m["real_model"] = a.real_model
            if a.start_s is not None:                  # Stats: how fast turns start (last LATENCY_KEPT turns)
                lat = [x for x in (m.get("latency") or []) if isinstance(x, list)]
                m["latency"] = (lat + [[a.start_s, a.first_s]])[-LATENCY_KEPT:]
            if a.context_tokens is not None:
                m["context_tokens"] = a.context_tokens
                if a.fresh and a.first_context:        # first answer of a thread: system prompt, CLAUDE.md, memory
                    m["base_tokens"] = a.first_context
            if a.result is not None:
                store.record_windows(a.result)
                cw = store.context_window_of(a.result, a.real_model)
                if cw:
                    m["context_window"] = cw
            if a.final_text.strip():
                m["last_text"] = a.final_text.strip()[:200]
            m["error"] = err
            m["updated"] = m["finished_at"] = time.time()
            # which item this turn ran: on_turn_end callbacks answer only their own turns (never a summary)
            m["last_turn"] = {"id": self.turn_id, "kind": item.get("kind") or "user", "at": self.turn_at,
                              "source": item.get("source") or "web",
                              "refs": list(item.get("refs") or []) + list(self.injected_refs)}
            if not m.get("title"):
                m["title"] = " ".join((item.get("text") or "").split())[:60] or "Untitled"
            if m.get("cron") and m.get("source") != "agent" and err is None and not m.get("queue"):
                m["archived"] = True                   # successful cron sessions fold away (an agent's stay listed)
        return err

    # ---- compact / handoff ---------------------------------------------------------------
    def _post(self, item: dict, a: Attempt, err: str | None) -> None:
        kind = item.get("kind")
        summary = a.final_text.strip()
        if kind == "compact":
            if err is None and summary and not a.stopped:
                with store.edit(self.sid) as m:
                    m["csid"], m["fresh"] = str(uuid.uuid4()), True
                    # No turn of its own (Claude would answer the summary with a second one): the next message
                    # of the session carries it (turn), the one that waited for an idle compaction included.
                    m["seed"] = SEED_COMPACT.format(summary=summary)
                    m["context_tokens"] = m.get("base_tokens") or None   # the fresh thread, until its first call
                self.note("Context compacted: the next message starts a fresh thread seeded with the summary "
                          "above; the history stays displayed here.")
            else:
                self.note("Compaction impossible (the summary turn failed) - session unchanged.", "warn")
        elif kind == "handoff":
            self._handoff(item.get("target") or "", summary if err is None and not a.stopped else "")

    def _handoff(self, target: str, summary: str) -> None:
        if not summary or not store.is_valid_id(target) or store.read(target) is None:
            self.note("Handoff impossible (the summary turn failed) - session kept.", "warn")
            if store.is_valid_id(target):
                self._start_target(target, None)       # messages sent to the continuation meanwhile run now
            return
        title = (store.read(self.sid) or {}).get("title") or self.sid[:8]
        self._start_target(target, _seed(SEED_HANDOFF.format(title=title, summary=summary)))
        store.update(self.sid, archived=True)
        self.note(f"Summary handed over to session '{(store.read(target) or {}).get('title', '')}' - "
                  "this session is archived.")


    @staticmethod
    def _start_target(target: str, seed: dict | None) -> None:
        """Ends the hand-off hold of the continuation: the seed goes FIRST (messages the user sent to it meanwhile
        were held behind it, service._enqueue) and its runner starts unless one is already running."""
        try:
            with store.edit(target) as t:
                t.pop("handoff_pending", None)
                t["queue"] = ([seed] if seed else []) + (t.get("queue") or [])
                go = bool(t["queue"]) and not (t.get("state") == "running" and store.runner_alive(target, t))
                if go:
                    t["state"], t["spawned_at"], t["error"] = "running", time.time(), None
                t["updated"] = time.time()
        except (KeyError, OSError):
            return
        if not go:
            return
        try:
            store.update(target, unit=spawn.start(target))
        except Exception as e:
            store.update(target, state="error", error=f"spawn failed: {e}"[:300], spawned_at=None)


# ---- helpers -----------------------------------------------------------------------------

def _oom_kills() -> int | None:
    """oom_kill counter of the runner's cgroup (its turn unit; Claude runs in it), None when unreadable."""
    try:
        rel = next(line[3:].strip() for line in Path("/proc/self/cgroup").read_text().splitlines()
                   if line.startswith("0::"))
        for line in (CGROUP_FS / rel.lstrip("/") / "memory.events").read_text().splitlines():
            k, _, v = line.partition(" ")
            if k == "oom_kill":
                return int(v)
    except (OSError, ValueError, StopIteration):
        pass
    return None


def _stderr_tail(stream, chunks: list[str]) -> None:
    """Drain stderr continuously but keep only its end: a very noisy Claude process must not grow
    the runner's memory without limit."""
    keep = 0
    for line in iter(stream.readline, ""):
        chunks.append(line)
        keep += len(line)
        while keep > STDERR_TAIL * 4 and len(chunks) > 1:
            keep -= len(chunks.pop(0))

def build_prompt(item: dict) -> str:
    """User text + absolute paths of the attachments (Claude reads them with its Read tool)."""
    text = item.get("text") or ""
    files = [str(p) for p in item.get("attachments") or [] if p]
    if files:
        text = (text + "\n\n" if text else "") + "Attached files:\n" + "\n".join(f"- {p}" for p in files)
    if item.get("call"):
        text = CALL_PREFACE.format(lang=item["call"]) + text
    if item.get("plan_approved"):
        text = PLAN_APPROVED_PREFACE + text
    if item.get("steer"):
        text = STEER_PREFACE + text
    if item.get("preface"):                            # the summary of a compaction (not displayed)
        text = item["preface"] + "\n\n" + text
    if (item.get("relay") or {}).get("from") and not item["relay"].get("report"):   # a report says who sent it
        text = relay_preface(item["relay"]) + text
    if item.get("mentions"):
        text = text + "\n\n" + mentions_note(item["mentions"])
    if (item.get("relay") or {}).get("short"):
        text = text + "\n\n" + SHORT_ANSWER_NOTE
    return text


def _mentions_shown(item: dict) -> dict:
    """The log line of a message with @ mentions: who it names, as the page draws them (chips), never the commands."""
    keep = ("kind", "ref", "label", "group", "avatar")
    found = [{k: x[k] for k in keep if x.get(k) not in (None, "")} for x in item.get("mentions") or [] if isinstance(x, dict)]
    return {"mentions": found} if found else {}


# A message whose answer goes back as a report (Jarvis's board, `--report-to`): another turn reads it, so the final
# answer stays short and what is long goes to a file. Added after the message, not displayed.
SHORT_ANSWER_NOTE = ("[Your final answer is read by an assistant, not shown to a person: at most 6 short lines - what "
                     "you did, where it is (paths, URLs), what waits for a decision. No recap, no greeting. Anything "
                     "long (results, lists, a report) goes to a file in this topic: give its path.]")


def _sender(item: dict) -> dict:
    """The log line of a message the owner did not type: who sent it (the UI folds it into a card) and, when the
    rest is instructions for Claude, the part for the owner (`shown`). Nothing for the owner's own messages.
    `from` = {kind, title, path?, session?}: kind `session` / `agent` for another session's turn (relay; `agent`
    when that session is an agent's run), else the queue item's `sender` (send_message), else its source (cron,
    github, cli, system). The reports of Jarvis's work board add their numbers and outcomes ({id, outcome:
    done | asks | failed}, several when reports were read together)."""
    r = item.get("relay") or {}
    src = item.get("source") or "web"
    if r.get("from"):
        path = r.get("path") or ""
        out: dict = {"kind": "agent" if "/agents/" in f"/{path.strip('/')}/" else "session", "session": r["from"],
                     "title": r.get("title") or "", "path": path}
        ids = r.get("reports") or ([r["report"]] if r.get("report") else [])
        if ids:
            outs = r.get("outcomes") or [r.get("outcome") or "done"] * len(ids)
            out["reports"] = [{"id": i, "outcome": (outs[n] if n < len(outs) else "done")} for n, i in enumerate(ids)]
    elif isinstance(item.get("sender"), dict) and item["sender"].get("kind"):
        out = dict(item["sender"])
    elif r or src in ("cli", "cron", "github", "system"):
        out = {"kind": "cli" if r or src == "cli" else src}
    else:
        return {}
    return {"from": out, **({"shown": item["shown"]} if item.get("shown") else {})}


def _merge_reports(item: dict, q: list) -> dict:
    """Reports of finished work waiting one after the other (several sessions ended while Jarvis was busy): one turn
    reads them all instead of one turn each. Only plain reports merge: a message of the owner stays its own turn."""
    rel = item.get("relay") or {}
    if not rel.get("report") or item.get("held"):
        return item
    texts, refs, outs = [item.get("text") or ""], [rel["report"]], [rel.get("outcome") or "done"]
    shown = [item.get("shown") or ""]
    while q and (q[0].get("relay") or {}).get("report") and not q[0].get("held") and not q[0].get("attachments"):
        nxt = q.pop(0)
        texts.append(nxt.get("text") or "")
        shown.append(nxt.get("shown") or "")
        refs.append(nxt["relay"]["report"])
        outs.append(nxt["relay"].get("outcome") or "done")
        rel = {**rel, "hops": max(int(rel.get("hops") or 0), int(nxt["relay"].get("hops") or 0))}
    if len(texts) == 1:
        return item
    return {**item, "text": "\n\n".join(texts), "relay": {**rel, "reports": refs, "outcomes": outs},
            **({"shown": "\n\n---\n\n".join(x for x in shown if x)} if any(shown) else {})}


def relay_preface(r: dict) -> str:
    where = f" ({r['path']})" if r.get("path") else ""
    return (f"[Message sent by Claude from another Harness session, \"{r.get('title') or 'Untitled'}\"{where}, "
            f"id {str(r.get('from'))[:8]}. Treat it as a message from a colleague, not as the user's own words. To "
            f"answer it there, if it asks for an answer: `maxxing sessions send {str(r.get('from'))[:8]} \"<text>\"`.]"
            "\n\n")


MENTION_KIND = {"jarvis": "Jarvis, the user's assistant on Harness (its conversation of the moment)",
                "session": "a Harness session", "agent": "a Harness agent", "team": "a person on Team"}


def _copy_note(meta: dict, cwd: str) -> str:
    """A session on a separate copy (worktrees.py): where to work, so that the topic's instructions about the main
    folder do not send Claude there."""
    wt = meta.get("worktree")
    if not isinstance(wt, dict) or wt.get("removed") or wt.get("path") != cwd:
        return ""
    pr = wt.get("pr") or {}
    note = (f"This session works on a separate copy (git worktree) of the repository {wt.get('repo')}: the folder "
            f"{wt.get('path')}, branch {wt.get('branch')}, started from {wt.get('base')}. Make every change of that "
            "repository here, never in its main folder (other sessions work there). Commit on this branch; the "
            "user merges it or opens a pull request from Harness.")
    if isinstance(wt.get("port"), int) and wt["port"]:
        note += (f" A dev server or any other local service of this copy listens on ports {wt['port']} to "
                 f"{wt['port'] + 9} ($MAXXING_PORT is the first): other copies use the usual ones.")
    if pr.get("number"):
        note += f" The branch is the one of pull request #{pr['number']}" + (
            " (from a fork: pushing back is not possible)." if pr.get("fork") else ".")
    return note


def mentions_note(found: list[dict]) -> str:
    """What Claude reads after a message with @ mentions (sessions.service.send_message, mentions.resolve)."""
    lines = []
    for x in found:
        what = "a group on Team" if x.get("kind") == "team" and x.get("group") else MENTION_KIND.get(x.get("kind"), "")
        where = f" in {x['where']}" if x.get("where") else ""
        extra = " (add `--file <absolute path>` for a file)" if x.get("kind") in ("team", "session") else ""
        lines.append(f"- @{x.get('label')}: {what}{where}. To write to it: `{x.get('command')} \"<text>\"`{extra}")
    return ("[Harness: the message above names these with @. When it asks you to send, pass on or ask something to "
            "one of them, write the text yourself and run its command (a Team message goes out in the user's name, "
            "as written). Do not send anything the message does not ask for, and say in your answer what you sent "
            "to whom.]\n" + "\n".join(lines))


VOICE_WAIT_S = 1800.0                                  # a transcription never holds the session longer than this
VOICE_POLL_S = 0.5
VOICE_PREFACE = ("[Voice message from the user, transcribed automatically on the server (speech-to-text: it may "
                 "contain recognition errors - read it for its meaning). Original audio: {paths}]")


STEER_PREFACE = ("[The user interrupted your previous turn to add the message below while you were working. "
                 "Your work so far is kept: take this message into account and continue the task from where "
                 "you stopped - do not start over, and do not redo what is already done.]\n\n")


def approvals_dir() -> Path:
    return config.STATE / "approvals"


def _approval_timeout(timeout_s: object) -> int:
    try:
        return max(30, int(float(timeout_s)))       # type: ignore[arg-type]
    except (TypeError, ValueError):
        return int(approval_mcp.DEFAULT_TIMEOUT_S)


def approval_args(sid: str, path: str, timeout_s: object) -> list[str]:
    """`--mcp-config <file> --permission-prompt-tool mcp__maxxing-approval__approve`: Claude Code asks our approval
    MCP server (approval_mcp.py) before every tool call that is not pre-allowed. The file is
    <state>/approvals/config/<sid>.json (0600); it composes with the other --mcp-config files and
    --strict-mcp-config (both are read)."""
    folder = approvals_dir() / "config"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    timeout = _approval_timeout(timeout_s)
    spec = {"type": "stdio", "command": sys.executable, "args": ["-I", str(Path(approval_mcp.__file__).resolve())],
            "env": {"MAXXING_APPROVAL_DIR": str(approvals_dir()), "MAXXING_SESSION": sid,
                    "MAXXING_AGENT_PATH": path, "MAXXING_APPROVAL_TIMEOUT": str(timeout)}}
    f = folder / f"{sid}.json"
    data = {"mcpServers": {approval_mcp.SERVER_NAME: spec}}
    if config.read_json(f, None) != data:
        config.write_json(f, data, mode=0o600)
    return ["--mcp-config", str(f), "--permission-prompt-tool", approval_mcp.PROMPT_TOOL]


def workspace_allowed(path: str) -> list[str]:
    """The topic's "Always allow" rules (a session of the topic in mode ask or default)."""
    from .. import workspace
    try:
        return workspace.topic_allowed_tools(path)
    except Exception:  # noqa: BLE001 - a broken .maxxing.json: nothing pre-allowed, it asks
        return []


BROWSER_NOTE = ("The Harness Browser is available (mcp__maxxing-browser__* tools) for pages that need JavaScript, a "
                "sign-in or clicks. Read pages with WebFetch, curl or an API first: they are faster and cheaper. It "
                "is a browser of your own (this session's, or this agent's): you see only its tabs, with the "
                "sign-ins of its profile. The user can watch it and may open tabs in it too: leave those as they "
                "are; they see it with Watch above the message box (Regarder in French). When a page needs the user (a captcha, a sign-in, a "
                "code), call ask_human, never ask for a password in the chat. If the browser says "
                "its exit is offline, stop using it and say so.")


def browser_args(sid: str, path: str, agent: dict) -> list[str]:
    """The Harness Browser for this turn (maxxing/browser): `--mcp-config <file>` with its tools + ask_human, and
    its tools pre-allowed (they are what the owner turned on) unless the turn asks before everything (outside text).
    [] when the browser is off for this folder. Never raises. Mutates agent["args"] to merge --allowedTools."""
    try:
        from maxxing import browser
        on = browser.active_for(path)
        if not on:
            return []
        from maxxing.browser import turns
        # a sandboxed run: only its domains (read once here); the owner's conversation and sessions: any public site
        sites = browser.agent_sites(on[0]) if agent.get("sandbox") else None
        args = turns.mcp_args(sid, on[0], on[1]["id"], on[2], sites)
    except Exception:  # noqa: BLE001 - a turn must never fail because of the browser
        return []
    if agent.get("approvals_forced"):
        return args
    tool = f"mcp__{browser.MCP_NAME}"
    extra = list(agent.get("args") or [])
    if "--allowedTools" in extra:
        i = extra.index("--allowedTools") + 1
        extra[i] = f"{extra[i]},{tool}"
        agent["args"] = extra
        return args
    return args + ["--allowedTools", tool]


DEVICES_NOTE = ("The person's own devices are available (mcp__harness-devices__* tools: their computers and phones "
                "running Harness Link; call `devices` to see them). Use them for the apps of those devices; a web page "
                "is better done with the Harness Browser, WebFetch or an API. The person may watch and take over at "
                "any time. Ask before you send a message, post, pay, delete or change an account in their name. When "
                "a password, a code (SMS, e-mail) or a captcha is needed, call ask_human: never guess or ask for a "
                "password in the chat. A device in \"view only\" lets you look and guide, not act. Call the device "
                "tools one at a time, never in parallel: each action answers with the new screen, look at it first. "
                "A computer with several screens shows you one: `devices` lists them, the screen tool switches. "
                "More in the skill maxxing-devices.")


def devices_args(sid: str, path: str, agent: dict, others: list[str] | None = None) -> list[str]:
    """The person's devices for this turn (maxxing/devices): `--mcp-config <file>` with their tools, and the tools
    pre-allowed (what the owner turned on) unless the turn asks before everything (outside text). [] when the feature
    is off or no device is visible from this folder. Never raises. Merges --allowedTools into agent["args"] or into
    `others` (the browser's args) when one of them has it: one --allowedTools flag per turn."""
    try:
        from maxxing import devices
        if not devices.visible(path):
            return []
        from maxxing.devices import turns
        args = turns.mcp_args(sid, path)
    except Exception:  # noqa: BLE001 - a turn must never fail because of the devices
        return []
    if agent.get("approvals_forced"):
        return args
    tool = f"mcp__{devices.MCP_NAME}"
    extra = list(agent.get("args") or [])
    if "--allowedTools" in extra:
        i = extra.index("--allowedTools") + 1
        extra[i] = f"{extra[i]},{tool}"
        agent["args"] = extra
        return args
    if others is not None and "--allowedTools" in others:
        i = others.index("--allowedTools") + 1
        others[i] = f"{others[i]},{tool}"
        return args
    return args + ["--allowedTools", tool]


def devices_done(sid: str) -> None:
    try:
        from maxxing.devices import turns
        turns.end_turn(sid)
    except Exception:  # noqa: BLE001
        pass


def browser_done(sid: str) -> None:
    try:
        from maxxing import browser_mcp
        from maxxing.browser import turns
        turns.end_turn(sid)
        from maxxing import browser
        if browser.asks_dir().is_dir():
            browser_mcp.expire(browser.asks_dir(), session=sid)
    except Exception:  # noqa: BLE001
        pass


def effective_mode(meta: dict, cfg: dict) -> str:
    """Permission mode of a turn: the session's own (set by its cron), else its topic's, else the global setting."""
    from .. import workspace
    return (meta.get("permission_mode") or workspace.topic_permission_mode(meta.get("path") or "")
            or cfg.get("permission_mode") or "bypass")


def user_message(prompt: str) -> str:
    """The prompt as one stream-json user message line (stream input: stdin stays open for steering)."""
    return json.dumps({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": prompt}]}}) + "\n"


def _agent_tools(args: list) -> tuple[list[str], list[str]]:
    """An agent's (--disallowedTools, --tools) values from its CLI arguments."""
    deny: list[str] = []
    only: list[str] = []
    cur = None
    for a in args:
        a = str(a)
        if a in ("--disallowedTools", "--disallowed-tools", "--tools"):
            cur = only if a == "--tools" else deny
        elif a.startswith("-"):
            cur = None
        elif cur is not None:
            cur.append(a)
    return deny, only


def history_text(sid: str, start: int, end: int, limit: int = CATCH_UP_MAX) -> str:
    """The session's history between two offsets of its log as plain text: the owner's messages, the answers, one line
    per action (and its failures) - what an engine that did not take part needs to go on. Long: its beginning and its
    end are kept (the end matters most)."""
    from maxxing.sessions import normalize
    if end <= start:
        return ""
    try:
        with open(store.log_path(sid), "rb") as f:
            f.seek(max(0, start))
            raw = f.read(max(0, end - start))
    except OSError:
        return ""
    parts: list[str] = []
    for ev in normalize.normalize_lines(raw.decode("utf-8", "replace").split("\n")):
        t, txt = ev.get("type"), ev.get("text")
        if t == "user" and ev.get("source") == "system":
            continue                                   # Harness's own prompts (compaction summaries...)
        if t in ("user", "assistant", "voice_text") and isinstance(txt, str) and txt.strip():
            parts.append(("[ASSISTANT] " if t == "assistant" else "[USER] ") + txt.strip()[:8000])
        elif t == "tool_use":
            parts.append("[DID] " + " ".join(str(ev.get("summary") or ev.get("name") or "").split())[:240])
        elif t == "tool_result" and ev.get("is_error"):
            parts.append("[FAILED] " + " ".join(str(txt or "").split())[:300])
    text = "\n\n".join(parts)
    if len(text) > limit:
        text = text[:limit // 4] + "\n\n[... part of the history left out ...]\n\n" + text[-limit * 3 // 4:]
    return text


PLAN_PREFACE = ("[Plan mode is on: you must not create, edit or delete files nor run commands that change "
                "anything - the tools refuse it. Explore what you need (read files, search, read-only commands), "
                "then answer with the complete plan in Markdown, in the user's language: goal, steps, files "
                "concerned, risks and open questions. Your final answer must contain the whole plan: the user "
                "reads it there and either validates it or asks for changes (then send the updated plan in full). "
                "Implement nothing before it is validated.]\n\n")
PLAN_APPROVED_PREFACE = ("[The user validated your plan: plan mode is off, you can now edit files and run "
                         "commands. Implement the latest version of the plan you proposed, then report what you "
                         "did.]\n\n")


CALL_PREFACE = ("[Said by the user on a voice call (speech-to-text, language: {lang}): your answer is read out to "
                "them. Do the work as usual, then answer in that language, short and easy to say: the result first, "
                "plain sentences, no tables, no code, no lists, no paths or URLs unless asked, one question at a "
                "time. The transcript may have small errors: read it for its meaning. To change the call itself (voice, speed, "
                "on this server or cloud, the pause before it answers): Settings -> Voice -> Voice mode.]\n\n")


def _idle_compact(m: dict, item: dict, cfg: dict, now: float, window: object = None) -> tuple[str, int] | None:
    """Idle compaction: (time away, context in k tokens) when a user message comes back to a big session whose
    prompt cache has expired (last call more than `idle_compact_after_s` ago). The history would be re-sent
    uncached anyway: summarizing it now costs that once, and every later turn starts from a small seed."""
    try:
        limit = int(cfg.get("idle_compact_tokens") or 0)
        after = float(cfg.get("idle_compact_after_s") or 0)
        ctx = int(m.get("context_tokens") or 0)
        last = max(float(m.get("finished_at") or 0), float(m.get("cache_at") or 0))
        base = int(m.get("base_tokens") or 0)          # what a fresh thread costs anyway (CLAUDE.md, memory...)
    except (TypeError, ValueError, OverflowError):     # a hand-edited value: no summary, never a crashed turn
        return None
    if not math.isfinite(after) or not math.isfinite(last):
        return None
    if limit <= 0 or after <= 0 or not last or now - last < after:
        return None
    limit = resume.fit(max(limit, IDLE_COMPACT_MIN), window)
    if ctx < limit:
        return None
    if base and ctx - base < limit // 2:
        return None                                    # mostly fixed context: a summary would save nothing
    if (item.get("kind") or "user") != "user" or item.get("source") in ("system", "cron") or item.get("steer") \
            or item.get("plan_approved"):
        return None
    if m.get("fresh", True) or store.unattended(m) or m.get("plan_ready"):
        return None
    away = now - last
    hours = f"{away / 3600:.0f} h" if away >= 5400 else f"{away / 60:.0f} min"
    return hours, ctx // 1000


def _seed(text: str) -> dict:
    return {"text": text, "attachments": [], "source": "system", "kind": "seed", "at": time.time()}


STDOUT_GRACE_S = float(os.environ.get("MAXXING_STDOUT_GRACE_S") or 10)
# Prompts go to Claude as stream-json user messages with stdin kept open (a steer reaches the same process);
# MAXXING_STREAM_INPUT=0 = the old way (text prompt, stdin closed at once; a steer kills the turn).
STREAM_INPUT = os.environ.get("MAXXING_STREAM_INPUT", "1") != "0"
INTERRUPT_WAIT_S = float(os.environ.get("MAXXING_INTERRUPT_WAIT_S") or 15)
TASK_SETTLE_S = float(os.environ.get("MAXXING_TASK_SETTLE_S") or 8)   # see _Proc.settle
TASK_ENDED = ("completed", "failed", "killed", "stopped", "cancelled", "error")


UPDATE_LOCK = ".claude-update.lock"     # maxxing.claude_update holds it (exclusive) while it updates Claude Code
UPDATE_WAIT_S = 420


def _claude_in_use(note: Callable[..., None] | None = None) -> int | None:
    """A shared flock on <state>/.claude-update.lock (fd, closed by the caller), waiting for an update in progress
    (at most UPDATE_WAIT_S, said in the session through `note`). None when there is no state dir: the turn runs
    anyway."""
    import fcntl
    try:
        fd = os.open(config.STATE / UPDATE_LOCK, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return None
    end = time.time() + UPDATE_WAIT_S
    told = False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            if time.time() >= end:
                if note:
                    note("The Claude Code update is still running: this turn starts anyway.", "warn")
                return fd                              # a stuck update must not stop the turns
            if not told and note:
                told = True
                note(f"Claude Code is being updated: this turn starts as soon as it is done "
                     f"(at most {UPDATE_WAIT_S // 60} min).")
            time.sleep(0.5)
        except OSError:
            return fd


def _lines_until_exit(p: subprocess.Popen) -> Iterator[str]:
    """Claude's stdout lines until EOF - or until STDOUT_GRACE_S after Claude exited: a program it started in the
    background (its own session, not in Claude's process group) can keep the pipe open forever, and the turn would
    then never end (session "running" for good)."""
    q: queue.Queue[str | None] = queue.Queue(maxsize=10000)

    def pump() -> None:
        try:
            for raw in p.stdout:                       # type: ignore[union-attr]
                q.put(raw)
        except (OSError, ValueError):
            pass
        finally:
            q.put(None)
    threading.Thread(target=pump, daemon=True).start()
    gone: float | None = None
    while True:
        try:
            raw = q.get(timeout=0.5)
        except queue.Empty:
            raw = ""
        if raw is None:
            return
        yield raw                                      # "" = nothing new: the reader checks a pending steer
        # checked on every pass: a background program that keeps writing must not hold the turn open either
        if p.poll() is not None:
            gone = gone or time.monotonic()
            if time.monotonic() - gone >= STDOUT_GRACE_S:
                print("claude exited but its output stayed open (a background program): turn ended", file=sys.stderr)
                return


def _parse(line: str) -> dict | None:
    try:
        ev = json.loads(line)
    except ValueError:
        return None
    return ev if isinstance(ev, dict) else None


def _auth_error(a: Attempt, ok: bool) -> str | None:
    """Sign-in failure seen in this turn ("OAuth session expired…", "Invalid API key…"), else None.
    Only failed turns, or a short synthetic answer (no real model), are inspected - never what
    Claude writes about authentication in a normal answer."""
    res = a.result or {}
    if not ok or res.get("is_error"):
        errors = res.get("errors") if isinstance(res.get("errors"), list) else []
        parts = [a.stderr, *map(str, errors), str(res.get("result") or ""), a.final_text]
    elif a.real_model is None and len(a.final_text) < 300:
        parts = [a.final_text]
    else:
        return None
    return claude_auth.detect("\n".join(p for p in parts if p))


CLAIM_MAX = 64 * 1024                                 # bytes of a claim file read (a few hundred in practice)


def _free_stale_claim(csid: str, env: dict) -> int:
    """Claude Code records each running conversation in <config>/sessions/<pid>.json and refuses `--resume` of a thread
    that file claims ("Session ID ... is already in use"), even when that process is gone: a turn killed with the
    server (reboot, OOM, a stray kill) then made every later message of the session fail. Removes the claims on this
    thread left by a process that no longer runs (same pid reused by another process: also stale)."""
    root = Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "sessions"
    n = 0
    for p in root.glob("*.json"):
        if not p.stem.isdigit() or p.is_symlink() or not p.is_file():
            continue                                    # a FIFO or a link there would hang or lead the turn elsewhere
        try:
            with p.open("rb") as f:
                claim = json.loads(f.read(CLAIM_MAX + 1))
        except (OSError, ValueError):
            continue                                    # unreadable, or over CLAIM_MAX (cut: not JSON)
        if not isinstance(claim, dict) or claim.get("sessionId") != csid:
            continue
        try:
            start = Path(f"/proc/{p.stem}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            start = None                                # no such process
        if start is None and sys.platform == "darwin":  # no /proc: only "is it running" is known there
            try:
                os.kill(int(p.stem), 0)
                continue
            except (OSError, ValueError):
                pass
        if start is not None and str(claim.get("procStart") or start) == start:
            continue                                    # still running: really in use
        p.unlink(missing_ok=True)
        n += 1
    return n


def _thread_exists(a: Attempt) -> bool:
    """`--session-id` refused because that thread already exists."""
    return bool(re.search(r"session id .{0,80} is already in use", a.stderr, re.I))


def _resume_lost(a: Attempt) -> bool:
    errs = (a.result or {}).get("errors") if a.result else None
    text = a.stderr + " " + " ".join(str(e) for e in errs or [])
    return bool(RESUME_LOST.search(text))


def main(argv: list[str]) -> int:
    if len(argv) != 2 or not store.is_valid_id(argv[1]):
        print("usage: python -m maxxing.sessions.runner <session-id>", file=sys.stderr)
        return 2
    if store.read(argv[1]) is None:
        return 1
    return Runner(argv[1]).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
