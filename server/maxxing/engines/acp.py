"""Agent Client Protocol (ACP): the shared half of an engine whose CLI is an ACP agent (docs/dev/ENGINES.md, 5.2).

ACP is a public JSON-RPC protocol over stdin/stdout that several coding agents serve (`<cli> acp`): the client opens
or loads a session, sends a prompt, and reads `session/update` notifications (text, thoughts, tool calls) until the
prompt's reply. An engine module built on it gives only what is its own (its command line, its environment, its tool
names): `class Turn(acp.Turn)` with `argv`, and optionally `MODE`, `AUTH`, `TOOLS`, `LOST` and the hooks below
(`before_prompt`, `name_of`, `question`, `replied`, `price`).

One run of the agent per user message, like every helper engine (helper.Turn.run_cli starts it, inside Harness's
walls when the policy has some):

    -> initialize
    -> authenticate {methodId}            when the module names one (`AUTH`: a key of the environment, never a sign-in)
    -> session/new {cwd, mcpServers}      or  session/load {sessionId, cwd, mcpServers}   (the thread to go on with)
                                          or  session/fork {sessionId, cwd, mcpServers}   (a side question on a copy,
                                          `TurnSpec.fork`, for a module whose agent forks: `FORKS`)
    -> session/set_mode {modeId}          when the module names one (its "never ask" mode), or what its
                                          `before_prompt` gives (an agent whose mode is a config option)
    -> session/prompt {prompt}            the message: never on a command line
    <- session/update ...                 translated to Harness events as they come
    <- session/request_permission         a turn with Harness's approvals (mode Ask, an agent's approvals: CAPS
                                          approvals, `TurnSpec.approval_tool`): Allow / Deny of the user, through
                                          the approval server's files (approval_mcp.ask). Otherwise answered
                                          "allow" (once: "always" makes some agents write a settings file) when the
                                          turn asks nothing (bypass, or Harness's walls), "reject" when its mode
                                          asks and nobody can answer. A question to the user (`question`) is asked
                                          the same way when the turn has approvals, else "cancelled"; a finished
                                          plan (`plan`) ends a plan-mode turn: it is the answer
    -> session/prompt (again)             a message written while the turn runs (`INJECT`: an agent that reads a
                                          prompt sent during a turn before its next model call); its reply is waited
                                          for before the pipe is closed
    <- the prompt's reply {stopReason}    end of turn: the pipe is closed, the agent exits

What ACP does not carry is declared, not guessed: it gives the size of the context (`usage_update`), not the tokens
of each model call nor a cost. An agent that says more says it its own way: the module reads it and calls `tokens`
(one model call) or `total` (the whole turn), and gives `price` when those tokens can be priced. Otherwise a turn's
`usage` is the context it ended with and `COST_KIND` is "none".

Stdlib only (a helper runs without the server's dependencies).
"""
from __future__ import annotations

import base64
import json
import os
import re
import signal
import threading
import time
from pathlib import Path

from maxxing import approval_mcp
from maxxing.engines import contract, helper

PROTOCOL = 1                                 # ACP's own version number (initialize)
# ACP's tool kinds -> Harness's (contract.TOOL_KINDS); a module's TOOLS is more exact when it knows the tool's name
KINDS = {"read": "read", "edit": "edit", "search": "search", "execute": "shell", "fetch": "fetch"}
END_GRACE_S = 0.5                            # after the prompt's reply: the last notifications (usage) come in
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}
IMAGE_MAX = 5_000_000                        # bytes of one picture sent with the message (bigger: its path only)
ATTACHED = re.compile(r"^Attached files:\n((?:- .+\n?)+)", re.M)     # runner.build_prompt's list of the attachments
STOPS = {"max_tokens": "the model reached its output limit", "max_turn_requests": "the agent reached its limit of "
         "model calls for one turn", "refusal": "the model refused to go on"}


def servers(found: dict) -> list[dict]:
    """helper.servers_of's servers -> ACP's `mcpServers` (a command with its environment, or a URL with its
    headers: sent on the agent's stdin, never on a command line)."""
    out = []
    for name, s in found.items():
        if s.get("type") == "remote" and s.get("url"):
            kind = "sse" if str(s["url"]).rstrip("/").endswith("/sse") else "http"
            out.append({"type": kind, "name": name, "url": s["url"],
                        "headers": [{"name": k, "value": str(v)} for k, v in (s.get("headers") or {}).items()]})
        elif s.get("command"):
            cmd = list(s["command"])
            out.append({"name": name, "command": cmd[0], "args": cmd[1:],
                        "env": [{"name": k, "value": str(v)} for k, v in (s.get("environment") or {}).items()]})
    return out


def _text(content) -> str:
    """The text of ACP content: one block, or the list a tool call carries."""
    if isinstance(content, dict):
        inner = content.get("content") if content.get("type") == "content" else content
        return str(inner.get("text") or "") if isinstance(inner, dict) else ""
    if isinstance(content, list):
        return "\n".join(t for t in (_text(c) for c in content) if t)
    return ""


class Turn(helper.Turn):
    """One user message run by an ACP agent. A subclass gives `argv(binary)` (the agent's ACP command)."""

    MODE = ""                                # the session mode to select (the agent's "ask nothing" mode), if any
    AUTH = ""                                # the auth method to select (a key given by environment), if it must be
    TOOLS: dict[str, tuple[str, dict[str, str]]] = {}    # its tool names -> (kind, {its input field: Harness's})
    LOST = re.compile(r"unknown session|session\b.*not found|not found: session|no such session|does not exist", re.I)
    IMAGES = False                           # the message's pictures go as ACP image blocks (CAPS images)
    approval: dict | None = None             # Harness's approval files of the turn (__init__), None = no approvals
    plan_given = False                       # a plan-mode turn ended with its plan (`plan`)
    INJECT = False                           # a message written during the turn goes as a prompt (CAPS inject)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._lock = threading.Lock()
        self._ids = threading.Lock()         # request ids: the reader of a message (inject) calls too
        self._next = 0
        self._wait: dict[int, str] = {}      # request id -> what it was
        self.live = False                    # the prompt is sent: updates are this turn's (before: a replayed history)
        self.ended = False
        self.context = 0                     # tokens in the context when the turn ended (usage_update)
        self.counted = False                 # the agent said this turn's tokens (tokens / total), not only its context
        self._calls = 0                      # `usage` events sent (one per model call the agent told of)
        self._todo: list[tuple[str, dict]] = []    # what is left to ask before the prompt (before_prompt)
        self._say: list[str] = []
        self._think: list[str] = []
        self._tools: dict[str, dict] = {}
        self.mcp = dict(helper.servers_of(self.run))
        # Harness's approval server is not the agent's tool: its permission requests are asked through its files
        srv = self.mcp.pop(approval_mcp.SERVER_NAME, None)
        if self.spec.approval_tool and srv is not None:
            env = contract.mcp_servers(self.spec).get(approval_mcp.SERVER_NAME, {}).get("env") or {}
            if env.get("MAXXING_APPROVAL_DIR"):
                self.approval = {"folder": env["MAXXING_APPROVAL_DIR"], "session": env.get("MAXXING_SESSION") or "",
                                 "agent_path": env.get("MAXXING_AGENT_PATH") or "",
                                 "timeout": env.get("MAXXING_APPROVAL_TIMEOUT") or approval_mcp.DEFAULT_TIMEOUT_S}
        self._injects = 0                    # messages sent during the turn whose reply has not come
        self._inject_text: dict[int, str] = {}   # their texts, by request id
        self.unsent: list[str] = []          # those the agent refused: run as the next messages (helper.main)

    # -- the wire ---------------------------------------------------------------------------------------------------
    def _send(self, msg: dict) -> None:
        with self._lock:
            p = self.proc
            if p is None or p.stdin is None or p.stdin.closed:
                return
            try:
                p.stdin.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
                p.stdin.flush()
            except (OSError, ValueError):
                pass

    def _call(self, what: str, method: str, params: dict, sent: str = "") -> None:
        with self._ids:
            self._next += 1
            rid = self._next
            self._wait[rid] = what
            if what == "inject":
                self._injects += 1
                self._inject_text[rid] = sent
        self._send({"id": rid, "method": method, "params": params})

    def _close_when_done(self) -> None:
        """After the prompt's reply: closed unless a message sent during the turn still waits for its reply."""
        with self._ids:
            if self._injects:
                return
        self._close()

    def _close(self) -> None:
        """End of input: the agent saves its session and exits; killed if it is still there after the grace."""
        with self._lock:
            p = self.proc
            try:
                if p is not None and p.stdin is not None and not p.stdin.closed:
                    p.stdin.close()
            except (OSError, ValueError):
                pass

        def hard() -> None:
            time.sleep(helper.GRACE_S)
            if p is not None and p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        threading.Thread(target=hard, daemon=True).start()

    def feed(self) -> None:
        self._call("initialize", "initialize", {
            "protocolVersion": PROTOCOL,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "harness", "version": str(getattr(self.eng, "ADAPTER_VERSION", "1"))}})

    def seen(self, msg: dict) -> None:
        if "method" in msg:
            if "id" in msg:
                self._asked(msg)
            elif msg["method"] == "session/update" and self.live:
                self.start()
                self.on((msg.get("params") or {}).get("update") or {})
        else:
            with self._ids:
                what = self._wait.pop(msg.get("id"), None) if msg.get("id") in self._wait else None
            if what is not None:
                self._reply(what, msg)

    # -- the handshake ----------------------------------------------------------------------------------------------
    def _reply(self, what: str, msg: dict) -> None:
        err, res = msg.get("error"), msg.get("result") or {}
        text = str((err or {}).get("message") or "")
        data = (err or {}).get("data")
        if isinstance(data, dict) and (data.get("details") or data.get("message")):
            # "Internal error": what the provider said (a refused key, an unknown model) is in the error's data
            said = str(data.get("details") or data.get("message")).strip()
            text = said if said.startswith(text) or text.lower() in ("", "internal error") else f"{text}: {said}"
        if what == "initialize":
            if err:
                return self._fail(text or "it refused the protocol")
            if self.AUTH:
                return self._call("auth", "authenticate", {"methodId": self.AUTH})
            self._open()
        elif what == "auth":
            if err:
                return self._fail(text or "it refused the key")
            self._open()
        elif what == "session":
            if err and self.thread and self.LOST.search(text):
                self.lost = True             # said before any event: Harness starts a new thread with the history
                return self._close()
            if err:
                return self._fail(text or "it could not open the session")
            self.thread = res.get("sessionId") or self.thread
            self._todo = list(self.before_prompt())
            self._next_step()
        elif what.startswith("before "):
            if err:                          # it would then ask before each tool: answered "allow" (below)
                helper.emit(contract.ev("note", level="warn", text=f"{self.eng.LABEL} refused {what[7:]}: "
                                                                   f"{text[:200]}"))
            self._next_step()
        elif what == "prompt":
            self._flush()
            stop = str(res.get("stopReason") or "")
            if not err:
                self.replied(res)
            if err:
                self._fail(text or "the turn failed", close=False)
            elif stop == "cancelled" and self.plan_given and not self.interrupted:
                self.finished = True         # cut by us once the plan was given: the plan is the answer
            elif stop == "cancelled":
                self.interrupted = True
            else:
                self.finished = True
                if stop in STOPS:
                    helper.emit(contract.ev("note", level="warn", text=f"{self.eng.LABEL}: {STOPS[stop]}."))
            self.ended = True
            threading.Timer(END_GRACE_S, self._close_when_done).start()
        elif what == "inject":               # (one that came too late became a turn of its own: waited for)
            with self._ids:
                self._injects -= 1
                sent = self._inject_text.pop(msg.get("id"), "")
            if not err:
                self.replied_inject(res)
            elif sent:                       # never lost: it runs as the next message
                self.unsent.append(sent)
                helper.emit(contract.ev("note", level="warn", text=f"{self.eng.LABEL} did not take the message "
                                        f"written during the turn ({text[:200] or 'refused'}): it runs next."))
            if self.ended:
                threading.Timer(END_GRACE_S, self._close_when_done).start()

    def _open(self) -> None:
        p = {"cwd": self.cwd, "mcpServers": servers(self.mcp)}
        if self.spec.fork and self.thread:   # a side question: a copy of the session (ACP session/fork)
            self._call("session", "session/fork", {"sessionId": self.thread, **p})
        elif self.thread:
            self._call("session", "session/load", {"sessionId": self.thread, **p})
        else:
            self._call("session", "session/new", p)

    def _next_step(self) -> None:
        if self._todo and not self.interrupted:
            method, params = self._todo.pop(0)
            return self._call(f"before {method}", method, {"sessionId": self.thread, **params})
        self._prompt()

    # -- what a module may give ---------------------------------------------------------------------------------------
    def before_prompt(self) -> list[tuple[str, dict]]:
        """The requests to send once the session is open, before the message: [(method, params)] (the session id is
        added). By default the module's MODE, which a short internal call does not get (`allows`): a module that
        gives its own keeps that rule for what makes the agent ask nothing."""
        return [("session/set_mode", {"modeId": self.MODE})] if self.MODE and self.allows() else []

    def name_of(self, up: dict) -> str:
        """The name of the tool of a tool call (the key of TOOLS). By default its title."""
        return str(up.get("title") or "")

    def question(self, msg: dict) -> bool:
        """Whether a permission request is in fact a question to the user (some agents ask them that way)."""
        return False

    def replied(self, res: dict) -> None:
        """The prompt's reply, for an agent that says there what the turn used (`self.total`)."""

    def replied_inject(self, res: dict) -> None:
        """The reply to a message sent during the turn (`INJECT`)."""

    def blocks(self) -> list[dict]:
        """The message's ACP content: its text, then (`IMAGES`) the pictures of its attachments as image blocks."""
        out: list[dict] = [{"type": "text", "text": self.prompt}]
        return out + (self.pictures(self.prompt) if self.IMAGES else [])

    def pictures(self, text: str) -> list[dict]:
        """The attached pictures (runner.build_prompt's list) as image blocks: only files inside the turn's folder
        (a list typed by hand never reads elsewhere), under IMAGE_MAX bytes, not under a hidden folder of the
        policy. A picture left out stays a path: the agent can read it with its own tool, under its rules."""
        out: list[dict] = []
        m = ATTACHED.search(text)
        if not m:
            return out
        try:
            root = os.path.realpath(self.cwd)
        except OSError:
            return out
        hidden = [os.path.realpath(h) for h in self.spec.policy.hidden]
        for line in m.group(1).splitlines():
            path = line[2:].strip()
            mime = IMAGE_TYPES.get(os.path.splitext(path)[1].lower())
            if not mime:
                continue
            try:
                real = os.path.realpath(path)
                inside = os.path.commonpath([real, root]) == root
                if not inside or any(os.path.commonpath([real, h]) == h for h in hidden) \
                        or not os.path.isfile(real) or os.path.getsize(real) > IMAGE_MAX:
                    continue
                with open(real, "rb") as fh:
                    data = base64.b64encode(fh.read()).decode()
            except (OSError, ValueError):
                continue
            out.append({"type": "image", "mimeType": mime, "data": data})
        return out

    def inject(self, text: str) -> bool:
        """A message written while the turn runs (`INJECT`): sent as a prompt the agent reads before its next model
        call. False when it cannot be (not supported, the turn not started, ending or cut): it then runs as the
        next message."""
        if not self.INJECT or not self.live or self.ended or self.interrupted or self.plan_given:
            return False
        p = self.proc
        if p is None or p.poll() is not None:
            return False
        self._call("inject", "session/prompt", {"sessionId": self.thread, "prompt": [{"type": "text", "text": text}]},
                   text)
        return True

    def price(self) -> float | None:
        """This turn's cost so far from `self.usage`, when the module can price its tokens (None: it cannot)."""
        return None

    def tokens(self, u: dict) -> None:
        """One model call's tokens (contract.usage), as the agent told them: a `usage` event, added to the turn."""
        if not any(u.values()):
            return
        self.counted = True
        self._calls += 1
        for k, v in u.items():
            self.usage[k] += v
        helper.emit(contract.ev("usage", model=self.real_model or self.model, **u))
        self._priced()

    def total(self, u: dict) -> None:
        """The whole turn's tokens (contract.usage), for an agent that tells them once at the end: a budget is checked
        then, the turn could not be cut sooner (said when it went past it)."""
        if any(u.values()):
            self.counted = True
            self.usage = dict(u)
            was = self.over_budget
            self._priced()
            if self.over_budget and not was:
                helper.emit(contract.ev("note", level="warn", text=f"{self.eng.LABEL} says what a turn used only "
                                        "when it ends: this turn went past its budget before it could be stopped."))

    def _priced(self) -> None:
        cost = self.price()
        if cost is not None:
            self.spend(cost)

    def _prompt(self) -> None:
        if self.interrupted:                 # cut short while the session was opening: nothing was asked
            return self._close()
        self.live = True
        self._call("prompt", "session/prompt", {"sessionId": self.thread, "prompt": self.blocks()})

    def _fail(self, text: str, close: bool = True) -> None:
        self.start()
        self.errors.append(text[:2000])
        helper.emit(contract.ev("assistant", text=f"API Error ({self.eng.ID}): {text[:1500]}", error=self.eng.ID))
        if close:
            self._close()

    def allows(self) -> bool:
        """Whether what the agent asks permission for is allowed. A short internal call (`only_kinds`: a title, a
        summary, on text Harness did not write) is refused everything it has to ask for."""
        return self.spec.only_kinds is None

    def asks(self) -> bool:
        """Whether the turn's mode asks before what is not pre-allowed (Harness's mode `default`, `acceptEdits` or
        `plan` outside its walls): with no approvals, nobody can answer and the request is refused."""
        return self.spec.mode in ("default", "acceptEdits", "plan") and not self.spec.policy.walled

    def plan(self, msg: dict) -> str | None:
        """The finished plan, when a permission request is the agent's "plan ready" (else None)."""
        return None

    def answers(self, msg: dict) -> list[str]:
        """The answers offered by a question (`question`), in their order."""
        return [str(o.get("name") or "") for o in (msg.get("params") or {}).get("options") or [] if isinstance(o, dict)]

    def _asked(self, msg: dict) -> None:
        """A request of the agent. A permission: asked to the user when the turn has Harness's approvals, else
        allowed when the turn asks nothing (its limits are Harness's walls, not questions), refused when its mode
        asks; anything else is a client capability Harness did not declare."""
        if msg["method"] != "session/request_permission":
            return self._send({"id": msg["id"], "error": {"code": -32601, "message": "not supported"}})
        if self.interrupted:
            return self._answer(msg, None)
        plan = self.plan(msg)
        if plan is not None:
            return self._planned(msg, plan)
        if self.question(msg):
            if self.approval is None or not self.allows():
                return self._answer(msg, None)
            return self._ask(msg, question=True)
        if not self.allows():
            return self._answer(msg, False)
        if self.approval is not None:
            return self._ask(msg)
        self._answer(msg, not self.asks())

    def _answer(self, msg: dict, allow: bool | None, option: str = "") -> None:
        """Select the first option of that kind (allow / reject), or `option`; None (or no such option): cancelled."""
        opts = [o for o in (msg.get("params") or {}).get("options") or [] if isinstance(o, dict)]
        if option:
            pick = next((o for o in opts if o.get("optionId") == option), None)
        elif allow is None:
            pick = None
        else:
            kinds = ("allow_once", "allow_always") if allow else ("reject_once", "reject_always")
            pick = next((o for k in kinds for o in opts if o.get("kind") == k), None)
        if pick is None or self.interrupted:
            return self._send({"id": msg["id"], "result": {"outcome": {"outcome": "cancelled"}}})
        self._send({"id": msg["id"], "result": {"outcome": {"outcome": "selected", "optionId": pick.get("optionId")}}})

    def _ask(self, msg: dict, question: bool = False) -> None:
        """Harness's Allow / Deny (approval_mcp.ask: the card in the session, Telegram), in a thread of its own: the
        turn's other messages and an interrupt are read meanwhile. A question: its answer is the option the user
        names in the reason of a Deny (its label or its number); anything else leaves the agent to decide."""
        p = msg.get("params") or {}
        call = p.get("toolCall") if isinstance(p.get("toolCall"), dict) else {}
        if question:
            labels = self.answers(msg)
            args = {"tool_name": "ask_user", "tool_kind": "ask_user", "tool_use_id": str(call.get("toolCallId") or ""),
                    "input": {"question": str(call.get("title") or ""), "options": labels,
                              "how": "Deny with the option's label or number as the reason to answer it."}}
        else:
            uid = str(call.get("toolCallId") or "")
            t = self._tools.get(uid) or {}
            name = t.get("name") or self.name_of(call) or "tool"
            raw = call.get("rawInput") if isinstance(call.get("rawInput"), dict) else (t.get("raw") or {})
            kind, inp, _srv = self.tool(name, str(call.get("kind") or t.get("kind") or ""), raw)
            args = {"tool_name": name, "tool_kind": kind, "input": inp, "tool_use_id": uid}

        def wait() -> None:
            try:
                got = approval_mcp.ask(args, ctx=self.approval)
            except Exception:  # noqa: BLE001 - never leave the agent waiting
                got = {"behavior": "deny"}
            if not question:
                return self._answer(msg, got.get("behavior") == "allow")
            said = str(got.get("message") or "").partition(":")[2].strip().rstrip(".").strip().lower()
            labels = [x.lower() for x in self.answers(msg)]
            opts = [o for o in p.get("options") or [] if isinstance(o, dict)]
            n = labels.index(said) if said in labels else int(said) - 1 if said.isdigit() else -1
            self._answer(msg, None, str(opts[n].get("optionId")) if 0 <= n < len(opts) else "")
        threading.Thread(target=wait, daemon=True).start()

    def _planned(self, msg: dict, plan: str) -> None:
        """A plan-mode turn whose plan is ready: Harness's plan mode lets the user validate it after the turn (the
        next message is in another mode), so the plan is the answer and the turn ends here."""
        if self.spec.mode != "plan":
            return self._answer(msg, None)
        self._flush()
        if plan.strip():
            self._say.append(plan.strip())
            self._flush()
        self.plan_given = True
        self._answer(msg, None)
        self._send({"method": "session/cancel", "params": {"sessionId": self.thread}})

    # -- the translation --------------------------------------------------------------------------------------------
    def on(self, up: dict) -> None:
        t = up.get("sessionUpdate")
        if t == "agent_message_chunk":
            if self._think:
                self._flush()
            self._say.append(_text(up.get("content")))
        elif t == "agent_thought_chunk":
            if self._say:
                self._flush()
            self._think.append(_text(up.get("content")))
        elif t in ("tool_call", "tool_call_update"):
            self._flush()
            self._tool(up)
        elif t == "usage_update":
            self.context = int(up.get("used") or 0) or self.context
            self.window = int(up.get("size") or 0) or self.window

    def _flush(self) -> None:
        think, say = "".join(self._think).strip(), "".join(self._say).strip()
        self._think, self._say = [], []
        if think:
            helper.emit(contract.ev("thinking", text=think))
        if say:
            self.text = say
            helper.emit(contract.ev("assistant", text=say))

    def tool(self, name: str, acp_kind: str, raw: dict) -> tuple[str, dict, str]:
        """(kind, input, MCP server) of a tool call: the module's TOOLS by name, else a server of the turn by its
        prefix, else ACP's own kind."""
        if name in self.TOOLS:
            kind, fields = self.TOOLS[name]
            return kind, {fields.get(k, k): v for k, v in raw.items()}, ""
        for s in sorted(self.mcp, key=len, reverse=True):
            if name.startswith((f"mcp__{s}__", f"{s}__", f"{s}_")):
                return "mcp", dict(raw), s
        return KINDS.get(acp_kind, "other"), dict(raw), ""

    def _tool(self, up: dict) -> None:
        uid = str(up.get("toolCallId") or "")
        if not uid:
            return
        t = self._tools.setdefault(uid, {"name": "", "kind": "", "raw": None, "used": False, "done": False})
        t["name"] = t["name"] or self.name_of(up)
        t["kind"] = str(up.get("kind") or t["kind"])
        status = up.get("status")
        if isinstance(up.get("rawInput"), dict) and (up["rawInput"] or status != "pending"):
            t["raw"] = up["rawInput"]            # (some agents announce a call with an empty input, filled next)
        over = status in ("completed", "failed")
        if not t["used"] and (t["raw"] is not None or over):
            t["name"] = t["name"] or "tool"
            kind, inp, srv = self.tool(t["name"], t["kind"], t["raw"] or {})
            paths = [inp["file_path"]] if kind in contract.WRITE_KINDS and isinstance(inp.get("file_path"), str) else []
            helper.emit(contract.tool_use(uid, t["name"], kind, inp, server=srv, paths=paths))
            t["used"] = True
        if over and not t["done"]:
            t["done"] = True
            out = up.get("rawOutput")
            if not isinstance(out, str):
                out = _text(up.get("content")) or ("" if out is None else json.dumps(out))
            helper.emit(contract.ev("tool_result", tool_use_id=uid, text=contract.clip_text(out),
                                    is_error=status == "failed"))

    def done(self) -> None:
        self._flush()
        for uid, t in self._tools.items():   # a tool the agent never closed (the turn was cut): closed here
            if t["used"] and not t["done"]:
                helper.emit(contract.ev("tool_result", tool_use_id=uid, text="(interrupted)", is_error=True))
        if self.context and self.started and not self._calls:    # the context it ended with: all ACP itself says
            u = contract.usage(self.context)
            if not self.counted:
                self.usage = u
            helper.emit(contract.ev("usage", model=self.real_model or self.model, **u))

    def interrupt(self) -> None:
        """Cut the turn short: ACP's own cancel (the agent ends its turn and keeps the session); before the prompt
        is sent there is nothing to keep, and after its reply nothing to cut - but a message written during the turn
        whose reply has not come (it outlived the prompt)."""
        p = self.proc
        if p is not None and p.poll() is not None or self.ended and not self._injects:
            return
        self.interrupted = True
        if self.approval is not None:        # a card still waiting: nobody can use its answer any more
            with approval_mcp._mine_lock:
                mine = set(approval_mcp._mine)
            if mine:
                try:
                    approval_mcp.expire(Path(self.approval["folder"]), self.approval["session"] or None, mine)
                except Exception:  # noqa: BLE001
                    pass
        if p is None:
            return
        if not self.live:
            return self._close()
        self._send({"method": "session/cancel", "params": {"sessionId": self.thread}})

        def hard() -> None:
            time.sleep(helper.GRACE_S)
            if p.poll() is None:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
        threading.Thread(target=hard, daemon=True).start()
