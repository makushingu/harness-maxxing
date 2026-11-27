# Engines - writing an adapter for another coding agent

An **engine** is the coding agent CLI that runs a session's turns. Claude Code is the default and the reference;
Settings -> Engine -> **Other engines** (`engines_feature`, off by default) lets a session run on another one. This page is
for whoever adds or maintains one: the protocol, the capability matrix, the adapter, the tests, a version bump.

Code: `server/maxxing/engines/` (`__init__.py` = registry and matrix, **one module per engine, Claude Code
included**: `claude_code.py`, `opencode.py`), `api/engines.py`, `cmd_engines.py`; UI: `web/src/features/engines/`
(Settings -> Engine). HTTP contract: API.md, "Engines". User docs: `docs/user/40-engines.md`.

**An engine = four things, the same for every engine** (Claude Code is the complete example):

| Part | Where | Claude Code | OpenCode |
|---|---|---|---|
| a row of the matrix | `engines.CAPS`, `engines.ORDER` | `claude-code` | `opencode` |
| an engine module (section 4.1) | `engines/<id>.py` | `claude_code.py` (no adapter: it speaks the protocol) | `opencode.py` (+ its adapter, `main`) |
| a panel in Settings -> Engine | `web/src/features/engines/EnginesSettings.tsx` (`Panel`) | sign-in + Claude Code settings | install, model, key |
| a fake CLI + tests | `tests/fake_<id>.py`, `tests/test_engines.py` | `fake_claude.py` | `fake_opencode.py` |

## 1. The idea: one protocol, adapters at the process boundary

The turn runner (`sessions/runner.py`) starts **one process per turn** (kept for the next messages while it can) and
speaks Claude Code's headless protocol to it. Everything after it (the session log, costs, the Changes view, the UI,
Telegram, Jarvis, the search) reads that protocol's events. So an engine is plugged in **without touching any of
it**: a small program, the adapter, takes the same flags and stdin as `claude -p`, drives its own CLI, and prints the
same events. `engines.command(engine)` gives the argv that replaces `claude`
(`python -m maxxing.engines.<id>`).

```
runner ──flags + stdin (stream-json)──▶ adapter ──its own API──▶ opencode / codex / …
runner ◀──stdout events (stream-json)── adapter ◀──its events───┘
```

Engines off, or an engine that cannot do what a turn needs (section 3), and the turn runs Claude Code exactly as
before. A session keeps the engine it was created with (meta `engine`); changing the server default never moves a
session.

## 2. The engine protocol

What an adapter MUST handle - nothing else is ever asked of it. `tests/fake_claude.py` is the executable reference
of the whole protocol; `tests/fake_opencode.py` + `tests/test_engines.py` show an adapter tested end to end.

### 2.1 Command line
Always: `-p --output-format stream-json --verbose --input-format stream-json`. Then, depending on the turn:

| Flag | Meaning | If the engine cannot |
|---|---|---|
| `--session-id ID` | new thread with this id (chosen by Harness) | keep a map ID -> the engine's own id (opencode: `threads.json`). If ID is already known: print `Error: Session ID ID is already in use.` on stderr, exit 1 |
| `--resume ID` | go on in that thread | unknown ID: print `No conversation found with session ID: ID` on stderr (and a `result` with `is_error`), exit 1 - Harness starts a new thread and says so |
| `--model M` | model id | only a model of this engine is ever given (`engines.model_fits`); none = use the engine's default |
| `--append-system-prompt T`, `--system-prompt T` | extra instructions (notes, MCP hints, **the memory of the levels above**) | must reach the model (opencode: an `instructions` file) |
| `--mcp-config F` (repeatable; a path or JSON `{"mcpServers": {name: {command,args,env} \| {type,url,headers}}}`) | MCP servers of this turn: approvals, browser, devices, Settings -> MCP | translate to the engine's MCP config, or declare `mcp: false` |
| `--permission-mode X`, `--dangerously-skip-permissions`, `--settings J`, `--permission-prompt-tool T`, `--allowedTools`, `--disallowedTools`, `--effort E`, `--add-dir D`, `--agents J`, `--max-budget-usd N` | Claude Code's controls | ignore what the matrix says the engine does not do: the runner never relies on it (section 3) |

Unknown flags must be ignored, and the value of a flag that takes one must never be read as a prompt
(`WITH_VALUE` in `engines/opencode.py`).

### 2.2 stdin
One JSON object per line:
- `{"type":"user","message":{"role":"user","content":[{"type":"text","text":"…"}]}}` - a user message: one turn;
- `{"type":"control_request","request_id":R,"request":{"subtype":"interrupt"}}` - cut the running turn short (Steer):
  answer `{"type":"control_response","response":{"subtype":"success","request_id":R}}`, end the turn with a `result`
  (`subtype: error_during_execution`), then wait for the next user message;
- end of file: finish the running turn, then exit 0.

### 2.3 stdout (one JSON object per line, flushed)
Per turn, in order:
1. `{"type":"system","subtype":"init","cwd","session_id":ID,"model","engine":"<id>","claude_code_version":"<adapter + engine version>", "mcp_servers":[{name,status}]}` - the turn started (a resume that fails prints no init);
2. any number of
   - `{"type":"assistant","message":{"model","content":[blocks],"usage":{input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens}},"parent_tool_use_id":null}`
     with blocks `{"type":"text","text"}`, `{"type":"thinking","thinking"}`, `{"type":"tool_use","id","name","input"}`;
     `usage` is the context of that model call (the compaction gauge sums the three input fields);
   - `{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id","content":"…","is_error":bool}]}}`;
3. `{"type":"result","subtype":"success"|"error_during_execution","is_error","result":"<final text>","total_cost_usd":<RUNNING TOTAL of the thread>,"usage":{…},"modelUsage":{"<model>":{…,"costUSD","contextWindow"}},"duration_ms","errors":[…]?}`.

`total_cost_usd` is cumulative over the thread, like Claude Code: Harness computes a turn's cost by difference. No cost:
`0` and the matrix says `cost: "tokens"` or `"none"`.

**Tool names**: the UI draws Claude Code's tools (cards, diffs, file links, the Changes view). Map the engine's tools
to `Bash {command}`, `Read {file_path}`, `Write {file_path, content}`, `Edit {file_path, old_string, new_string}`,
`Glob {pattern}`, `Grep {pattern, path}`, `WebFetch {url}`, `WebSearch {query}`, `TodoWrite {todos:[{content,status,activeForm}]}`,
`Task {description, prompt}`, `Skill {skill}`, MCP tools as `mcp__<server>__<tool>`; anything else keeps its own name
(shown as a generic card).

### 2.4 Exit codes and errors
0 after a normal end of stdin; 1 when the thread cannot be resumed or the turn failed; 143 when stopped (SIGTERM:
stop the engine's process too). A provider error (quota, key, model) is an `assistant` text `API Error (…): …` plus
a `result` with `is_error` and `errors`. Harness only reads sign-in errors of **Claude Code** (another engine's key
error never marks the Claude account signed out).

### 2.5 Memory
Workspace memory is `CLAUDE.md` + `@memory.md` at each level (workspace, project, topic). The runner gives the
levels **above** the turn's folder in `--append-system-prompt` (always, for an engine other than Claude Code); the
adapter makes sure the folder's own `CLAUDE.md` and the files it imports reach the model (opencode reads every
`CLAUDE.md` itself but does not follow `@` imports: the adapter adds the imported files as `instructions`).

## 3. The capability matrix

`engines.CAPS[<id>]` says what Harness does **today** with each engine (not what the CLI might do one day). It is
served by `GET /api/engines`, printed by `maxxing engines list` and shown in Settings -> Engine. **Claude Code has
its row like the others and goes through the same code** (`for_session`, `command`, `caps`, `model_fits`): only its
values differ. A `planned` engine is not selectable; its values are the target of its adapter (greyed in the UI) and
are checked again when the adapter is written.

**Rule: code never asks "is it Claude Code?", it asks the matrix.** The only exceptions are about Claude itself:
the Claude account's sign-in state (only a Claude Code turn can mark it signed out), side questions (a fork of a
Claude thread), and the internal one-shot calls (`oneshot`). Where each key is enforced - keep this table true, a key
nobody reads is a promise:

| Key | Read by | Effect when missing |
|---|---|---|
| `status` | `usable()`: `service._check_engine`, `for_session`, `default_engine`, API / CLI `default` | `planned`: `400 bad_engine`, never chosen |
| `agents` | `Runner._engine` | the agent's turn runs on Claude Code, with a note |
| `plan_mode` | `Runner._engine` | the plan-mode turn runs on Claude Code, with a note |
| `modes` | `Runner._engine` | a topic in a missing mode (Ask, Sandbox...) runs on Claude Code: walls never dropped |
| `steer`, `inject` | `runner_caps` -> `service.steer` / `inject`; UI `useSessionEngine` | no inject: "Add to plan" hidden (server: `unsupported`); no steer: a steer stops the turn |
| `aside` | `aside.ask` (owner of the thread: `thread_engine`); UI | `409 engine_unsupported`, button hidden |
| `effort` | runner (`--effort` only if listed); UI new session | effort dropped / hidden |
| `models` | `model_fits` (runner); UI model picker | a model of another engine is never passed: the engine's default runs |
| `memory` | runner: `injected` = the levels above always given (`spawn.upper_memory(force=True)`) | - |
| `oneshot` | none: internal calls (titles, summaries, Team, commit messages) always use Claude Code | stays true only for Claude Code |
| `auth`, `resume`, `approvals`, `sandbox`, `skills`, `mcp`, `cost`, `quotas`, `images`, `thinking` | descriptive: the matrix of the UI and the user docs (`approvals`/`sandbox` are enforced through `modes`) | told to the user |

### 3.1 One thread per engine
A thread id means nothing to another engine. The session's current thread (`csid`) belongs to `csid_engine`; a turn
on another engine (a plan-mode turn of an OpenCode session, Engines switched off) puts it aside in `engine_threads`
with its `fresh` flag and running cost, and goes on with that engine's own thread - a new one the first time, with
the note "<engine> starts its own thread in this session". Coming back resumes the engine's thread where it was, and
a turn's cost is still told by difference with that thread's own running total (`Runner._switch_thread`).

### 3.2 Why Claude Code has no adapter
The protocol IS Claude Code's: an adapter for it would only copy its stdin to its stdout, add a process per turn and
a place for bugs. Its row in `CAPS`, its module `engines/claude_code.py` (the same functions as every engine module,
without `main`), `command("claude-code")` (= `spawn.claude_bin()`) and the same checks make it an engine like the
others; `tests/fake_claude.py` is the reference every adapter is compared with.

| Key | Values |
|---|---|
| `status` | `ready` / `preview` (usable) / `planned` (in the matrix, not selectable) |
| `auth` | `subscription`, `api_key` |
| `resume`, `steer`, `inject`, `aside`, `plan_mode`, `approvals`, `skills`, `mcp`, `quotas`, `images`, `thinking`, `agents`, `oneshot` | bool |
| `modes` | permission modes that work: `bypass`, `acceptEdits`, `default`, `plan`, `sandbox`, `ask` |
| `sandbox` | `native` / `none` |
| `memory` | `native` / `injected` |
| `cost` | `reported` / `tokens` / `none` |
| `effort` | reasoning levels passed as `--effort` (others are dropped by the runner) |
| `models` | `default` (the engine's list) / `provider` (`provider/model`, any model of a provider) |

A new capability: add it to every engine (with the honest value), to the table above (who reads it), to API.md, to
the matrix of the user docs and to the UI (`ROWS` of `EnginesSettings.tsx`, `engines.cap.*` texts), and hide what it
lacks with `useSessionEngine`, never with a test on the engine's id.

## 4. Writing an adapter

### 4.1 The engine module
Every `engines/<id>.py` exposes the same functions; `engines.module(id)` finds it, the API and the CLI never test an
engine's id:

| Name | Required | What |
|---|---|---|
| `info(cfg, keys) -> dict` | yes | its state for `GET /api/engines`: `installed` (version or `True`), `pinned`, `settings` (`{model}`), `needs` (`install`, `key`, `signin`), optional `key` `{provider, names, ok}` |
| `model_changes(cfg, model) -> dict` | yes | the config changes for its default model (`PUT /api/engines {models}`, `maxxing engines model <id> <m>`); `ValueError` if the model is not one of its own |
| `SETTINGS` | yes | its config keys (documentation of who owns what; Claude Code's stay top-level for compatibility) |
| `PIN`, `install() -> (ok, msg)`, `version()` | engines Harness installs | its pinned version, installed by `POST /api/engines/{id}/install` / `maxxing engines install <id>` |
| `models()` | optional | the models it can list (`GET /api/engines/opencode/models` today) |
| `main(argv)` | adapters | the adapter itself (`python -m maxxing.engines.<id>`), stdlib only |

### 4.2 Steps

1. `server/maxxing/engines/<id>.py`, **stdlib only**, runnable as `python -m maxxing.engines.<id>`; start from
   `opencode.py` (argument parsing, threads map, the event translation, interrupt, SIGTERM).
2. Run the engine in the turn's folder: set `PWD` too (OpenCode takes its project from `$PWD`, and the runner's
   environment carries the server's own). Translate Claude Code's path deny rules of `--settings` (the server's
   secrets, a topic's `.maxxing.json`) to the engine's own rules, and test them with a real run: OpenCode matches a
   path inside the project by its relative path only.
3. Its own data under `<state>/engines/<id>/` (`engines.state()`), never in the user's folders; credentials come
   from the turn's environment (the vault keys exposed to sessions), never written by the adapter.
4. A pinned version (`PIN`), installed by `install()` (`maxxing engines install <id>`, Settings -> Engine); the
   engine's own self-update switched off.
5. Its entry in `engines.CAPS` and `engines.ORDER` (honest values, section 3), its model format in
   `engines.model_fits`, its module functions (4.1), its panel in `EnginesSettings.tsx` (`Panel`) with its texts
   (`engines.<id>.*`, both languages).
6. A fake CLI in `tests/fake_<id>.py` (shapes copied from real runs) and tests like `tests/test_engines.py`:
   a turn with a tool, a resume, a steer, a provider error, the memory given, a mode it cannot do.
7. The user docs (`docs/user/40-engines.md`: matrix, sign-in, what is missing), CHANGELOG / CHANGES.

## 5. Bumping a pinned version

Engines move fast (OpenCode: ~15 releases a month, renamed tools and permissions). For each bump: read the release
notes, run a real turn (text, a tool, a resume, an interrupt) with `MAXXING_STATE=/tmp/…`, compare its JSON with the
fake's shapes, update the fake and `TOOLS` if a tool or a field was renamed, run `tests/test_engines.py`, then move
`PIN`.

## 6. Engines today

| Engine | Adapter | Status | Notes |
|---|---|---|---|
| Claude Code | none (native) | ready | the reference |
| OpenCode | `engines/opencode.py` | preview | `opencode run --standalone --format json` per message (message on stdin), XDG folders under `<state>/engines/opencode/home`, thread map `threads.json`; any `provider/model` with its key in the vault (`OPENROUTER_API_KEY`, `OPENAI_API_KEY`, …); bypass mode only (no approvals, no sandbox), no Add to plan, no side question |
| Codex | – | planned | `codex app-server` (JSON-RPC over stdio: steer, interrupt, approvals, quotas) is the target; needs a ChatGPT account to test |
| Gemini CLI | – | not planned | Google moved consumer accounts to another CLI (June 2026); Gemini models are reachable through OpenCode with a key |
