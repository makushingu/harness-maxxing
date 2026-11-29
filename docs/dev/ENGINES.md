# Engines - one active engine, adapters for other coding agents

An **engine** is the coding agent CLI that runs Harness's turns. **One engine is active for the whole of Harness**
(config `engine`, Settings -> Engine, `maxxing engines use <id>`): every session (archived ones too), agent, Jarvis,
cron, Telegram message and internal one-shot call runs on it. There is no per-session engine and no hidden fallback:
what the active engine cannot do is greyed in the UI and **refused by the server with the reason**, never run on
another engine behind the user's back. Claude Code is the default and the reference. This page is for whoever adds or
maintains an engine or a provider: the protocol, the matrix, threads and catch-up, providers, the adapter, the tests.

Code: `server/maxxing/engines/` (`__init__.py` = registry, matrix, `quick()`; **one module per engine, Claude Code
included**: `claude_code.py`, `opencode.py`, `codex.py`; `adapter.py` = the half every adapter shares), `providers.py` (who the models are paid to),
`api/engines.py`, `api/providers.py`, `cmd_engines.py`; runner: `sessions/runner.py` (`_switch_thread`,
`history_text`); UI: `web/src/features/engines/` (Settings -> Engine, Settings -> Providers). HTTP contract: API.md,
"Engines" and "Providers". User docs: `docs/user/40-engines.md` and one page per engine (`41-engine-claude-code.md`, `42-engine-codex.md`, `43-engine-opencode.md`).

**An engine = four things, the same for every engine** (Claude Code is the complete example):

| Part | Where | Claude Code | OpenCode | Codex |
|---|---|---|---|---|
| a row of the matrix | `engines.CAPS`, `engines.ORDER` | `claude-code` | `opencode` | `codex` |
| an engine module (section 5.2) | `engines/<id>.py` | `claude_code.py` (no adapter) | `opencode.py` (+ adapter on `adapter.py`) | `codex.py` (+ adapter on `adapter.py`) |
| a panel in Settings -> Engine | `EnginesSettings.tsx` (`Panel`, same blocks for all) | sign-in + Claude Code settings | install, models | install, ChatGPT sign-in, models |
| a fake CLI + tests | `tests/fake_<id>.py`, `tests/test_engines.py` | `fake_claude.py` | `fake_opencode.py` | `fake_codex.py` |

Three notions are kept apart: the **engine** (the agent that works), the **provider** (who the model is paid to: a
subscription the engine signs in to, or an API key of the vault, section 4) and the **model** (a bare id of the
engine's own provider, or `provider/model`).

## 1. The idea: one protocol, adapters at the process boundary

The turn runner (`sessions/runner.py`) starts **one process per turn** (kept for the next messages while it can) and
speaks Claude Code's headless protocol to it. Everything after it (the session log, costs, the Changes view, the UI,
Telegram, Jarvis, the search) reads that protocol's events. So an engine is plugged in **without touching any of
it**: a small program, the adapter, takes the same flags and stdin as `claude -p`, drives its own CLI, and prints the
same events. `engines.command(engine)` gives the argv that replaces `claude` (`python -m maxxing.engines.<id>`;
tests: `MAXXING_ENGINE_<ID>_CMD`).

```
runner ──flags + stdin (stream-json)──▶ adapter ──its own CLI──▶ opencode / codex / …
runner ◀──stdout events (stream-json)── adapter ◀──its events──┘
```

`engines.active(cfg)` is the only place the engine of a turn comes from (an unknown or `planned` id in the config =
Claude Code, the one then shown as active). Switching (`api/engines.switch`) checks the engine is `ready` (installed,
signed in or its model's provider key selected), else `409 not_ready`; the installer may set it before the sign-in
(`maxxing engines use <id> --before-sign-in`, never without its program).

## 2. The engine protocol

What an adapter MUST handle - nothing else is ever asked of it. `tests/fake_claude.py` is the executable reference
of the whole protocol; `tests/fake_opencode.py`, `tests/fake_codex.py` + `tests/test_engines.py` show adapters tested end to end.

### 2.1 Command line
Always: `-p --output-format stream-json --verbose --input-format stream-json`. Then, depending on the turn:

| Flag | Meaning | If the engine cannot |
|---|---|---|
| `--session-id ID` | new thread with this id (chosen by Harness) | keep a map ID -> the engine's own id (`adapter.Threads`: `<state>/engines/<id>/threads.json`, with the thread's running cost). If ID is already known: print `Error: Session ID ID is already in use.` on stderr, exit 1 |
| `--resume ID` | go on in that thread | unknown ID, **or a thread the engine itself no longer has**: print `No conversation found with session ID: ID` on stderr and a `result` with `is_error`, **no init event**, exit 1 - Harness starts a new thread with the whole history (section 3.1) and says so |
| `--model M` | model id | only a model of this engine is ever given (`engines.model_fits`, `providers.cli_model`: Claude Code / Codex get `vendor/model` without the `openrouter/` prefix); none = use the engine's default |
| `--append-system-prompt T`, `--system-prompt T` | extra instructions (notes, MCP hints, **the memory of the levels above**) | must reach the model (opencode: an `instructions` file) |
| `--mcp-config F` (repeatable; a path or JSON `{"mcpServers": {name: {command,args,env} \| {type,url,headers}}}`) | MCP servers of this turn: approvals, browser, devices, Settings -> MCP | translate to the engine's MCP config, or declare `mcp: false` |
| `--permission-mode X`, `--dangerously-skip-permissions`, `--settings J`, `--permission-prompt-tool T`, `--allowedTools`, `--disallowedTools`, `--effort E`, `--add-dir D`, `--agents J`, `--max-budget-usd N` | Claude Code's controls | ignore what the matrix says the engine does not do: the runner refuses a turn that needs it (section 3.2) |

Unknown flags must be ignored, and the value of a flag that takes one must never be read as a prompt
(`adapter.WITH_VALUE`). An engine with `agents: true` must enforce `--max-budget-usd` (the agent's budget left: stop the turn
past it, `subtype: error_max_budget_usd`; `adapter.Turn.spend`).

### 2.2 stdin
One JSON object per line:
- `{"type":"user","message":{"role":"user","content":[{"type":"text","text":"…"}]}}` - a user message: one turn;
- `{"type":"control_request","request_id":R,"request":{"subtype":"interrupt"}}` - cut the running turn short (Steer):
  answer `{"type":"control_response","response":{"subtype":"success","request_id":R}}`, end the turn with a `result`
  (`subtype: error_during_execution`), then wait for the next user message;
- end of file: finish the running turn, then exit 0.

### 2.3 stdout (one JSON object per line, flushed)
Per turn, in order:
1. `{"type":"system","subtype":"init","cwd","session_id":ID,"model","engine":"<id>","claude_code_version":"<adapter + engine version>", "mcp_servers":[{name,status}]}` - the turn started. **It is printed when the engine prints its first event** (or, for an engine that fails before printing anything, just before the error `result`), never before the engine has shown the thread is there: the runner holds a resumed turn's lines until the init and treats a failure without one as a lost thread;
2. any number of
   - `{"type":"assistant","message":{"model","content":[blocks],"usage":{input_tokens, output_tokens, cache_read_input_tokens, cache_creation_input_tokens}},"parent_tool_use_id":null}`
     with blocks `{"type":"text","text"}`, `{"type":"thinking","thinking"}`, `{"type":"tool_use","id","name","input"}`;
     `usage` is the context of that model call (the compaction gauge sums the three input fields);
   - `{"type":"user","message":{"content":[{"type":"tool_result","tool_use_id","content":"…","is_error":bool}]}}`;
3. `{"type":"result","subtype":"success"|"error_during_execution","is_error","result":"<final text>","total_cost_usd":<RUNNING TOTAL of the thread>,"usage":{…},"modelUsage":{"<model>":{…,"costUSD","contextWindow"}},"duration_ms","errors":[…]?}`.

`total_cost_usd` (and `modelUsage[..].costUSD`) is cumulative over the thread, **across processes** (one process per
turn: the running total is kept in `threads.json`), like Claude Code: Harness computes a turn's cost by difference
(`store.turn_cost`). `usage` is this turn's tokens, Claude Code's way: `input_tokens` = fresh input only,
`cache_read_input_tokens` apart, `output_tokens` with the reasoning in it, never counted twice. The `modelUsage` key is
the model that answered (`real_model` of the session) and its `contextWindow` the context gauge's limit. No cost: `0`
and the matrix says `cost: "tokens"` or `"none"`.

**Tool names**: the UI draws Claude Code's tools (cards, diffs, file links, the Changes view). Map the engine's tools
to `Bash {command}`, `Read {file_path}`, `Write {file_path, content}`, `Edit {file_path, old_string, new_string}`,
`Glob {pattern}`, `Grep {pattern, path}`, `WebFetch {url}`, `WebSearch {query}`, `TodoWrite {todos:[{content,status,activeForm}]}`,
`Task {description, prompt}`, `Skill {skill}`, MCP tools as `mcp__<server>__<tool>`; anything else keeps its own name
(shown as a generic card).

### 2.4 Exit codes and errors
0 after a normal end of stdin; 1 when the thread cannot be resumed or the turn failed; 143 when stopped (SIGTERM: the
engine ends its turn - its thread kept - within `adapter.GRACE_S`, else its group is killed). A provider error (quota,
key, model) is an `assistant` text `API Error (…): …` plus a `result` with `is_error` and `errors`; an engine that
exits on an error says it in `errors` (`adapter.stderr_error`: its error lines, `Error: …`, never only "exited with
code 1"). Harness only reads sign-in errors and rate limits of a **Claude Code thread on its own provider** (thread key
`claude-code`): another engine's key error, or Claude Code on OpenRouter, never marks the Claude account signed out.

### 2.5 Memory
Workspace memory is `CLAUDE.md` + `@memory.md` at each level (workspace, project, topic). The runner gives the
levels **above** the turn's folder in `--append-system-prompt` (always, for an engine other than Claude Code); the
adapter makes sure the folder's own `CLAUDE.md` and the files it imports reach the model (opencode reads every
`CLAUDE.md` itself but does not follow `@` imports: the adapter adds the imported files as `instructions`; Codex reads `AGENTS.md` only: its adapter gives the folder's `CLAUDE.md`,
its imports and the appended prompt as `developer_instructions`, in a profile file, never on its command line).

### 2.6 One-shot calls
Short internal calls (titles, summaries, Team, commit messages, proposals, memory review, feedback) go through
`engines.quick()`: `-p --output-format json --no-session-persistence --strict-mcp-config --disable-slash-commands`,
`--model` (the engine's small model by default), `--tools` / `--system-prompt` / `--add-dir` when given, the prompt
on stdin, one JSON `result` on stdout. An adapter treats a call without `--session-id` / `--resume` as a throwaway
thread (`oneshot-*`: nothing kept; Codex runs it `--ephemeral`). An engine without it declares `oneshot: false`.


## 3. The capability matrix

`engines.CAPS[<id>]` says what Harness does **today** with each engine (not what the CLI might do one day). It is
served by `GET /api/engines`, printed by `maxxing engines list` and shown in Settings -> Engine. **Claude Code has
its row like the others and goes through the same code** (`active`, `command`, `caps`, `model_fits`, `quick`): only
its values differ. A `planned` engine is not selectable; its values are the target of its adapter (greyed).

**Rule: code never asks "is it Claude Code?", it asks the matrix.** The only exceptions are about Claude itself: the
Claude account's sign-in state and rate limits (read only on a `claude-code` thread), side questions (a fork of a
Claude thread: `aside`), and the voice mode (its own setting). Where each key is enforced - keep this table true, a
key nobody reads is a promise:

| Key | Read by | Effect when missing |
|---|---|---|
| `status` | `usable()`: `active`, `switch`, `_engine` (`needs: planned`) | `planned`: never active, `409 not_ready` |
| `agents` | `engines.unsupported` (runner); `impact` | the agent's turn is refused with the reason |
| `plan_mode` | `unsupported` (runner); UI (plan toggle greyed); `impact` | plan-mode turn refused |
| `approvals` | `unsupported` (mode Ask, an agent's approvals) | refused |
| `sandbox` | `unsupported` (a topic in mode Sandbox, a sandboxed agent); runner (a topic's sandbox asks before a retry outside only when `native`) | `none`: refused, walls are never dropped; `harness`: the adapter runs the engine in Harness's sandbox (section 6) |
| `modes` | `unsupported` (the turn's permission mode; acceptEdits / default of a sandboxed turn pass on a `harness` sandbox: the walls stand in) | refused |
| `tool_rules` | `unsupported` (an agent with `--disallowedTools` / `--tools`) | false: what the walls cannot express (`sandbox.unenforceable`) is refused; writing, the web and MCP servers are walls (section 6.2) |
| `steer`, `inject` | `runner_caps` -> `service.steer` / `inject`; UI | no inject: "Add to plan" greyed; no steer: a steer stops the turn |
| `aside` | `aside.ask`; UI; `impact` | `409 engine_unsupported`, button greyed |
| `effort` | runner (`--effort` only if listed); UI model picker | effort dropped / hidden |
| `models`, `via` | `model_fits`, `thread_key`, `providers.cli_model`, the chat list (`/api/engines/models`) | a model of another engine is never passed: the engine's default runs |
| `memory` | runner: `injected` = the levels above always given (`spawn.upper_memory(force=True)`) | - |
| `oneshot` | `engines.quick` callers | (all three: true) |
| `quotas` | UI sidebar (the plan's 5-hour / weekly usage) | the provider's credits are shown instead (OpenRouter), or nothing |
| `cost` | descriptive: `estimated` = the adapter prices the tokens (section 6.5), `tokens` = `total_cost_usd` 0 (agents' budgets cannot be measured) | told to the user |
| `auth`, `resume`, `skills`, `mcp`, `images`, `thinking` | descriptive: the matrix of the UI and the user docs (skills and MCP servers are given by the adapters, sections 6.3-6.4) | told to the user |

A new capability: add it to every engine (honest value), to the table above, to API.md, to the matrix of the user
docs and to the UI (`ROWS` of `EnginesSettings.tsx`, `engines.cap.*` texts), and grey what it lacks from the active
engine's caps (`useActiveEngine`), never with a test on the engine's id.

### 3.1 Threads: one per engine (and per outside provider), catch-up from Harness's history

A thread id means nothing to another engine. `engines.thread_key(engine, model)` names the thread a turn continues:
`<engine>`, or `<engine>@<provider>` for an engine with its own provider whose model goes through another one
(Claude Code on `openrouter/...`: Anthropic's signed reasoning blocks do not cross providers). The session's current
thread (`csid`) belongs to meta `csid_engine` (a thread key); `engines.thread_engine(meta)` = its engine.

`Runner._switch_thread(meta, key, log_start)`: when the turn's key differs from `csid_engine`, the current thread is
parked in `engine_threads[<owner>]` (`csid`, `fresh`, `thread_cost`, `log_at`, `seed`) and the key's own thread comes
back (a new one the first time). A thread that never ran just changes owner. `thread_log_at` (log offset) is saved
after every turn with an init: what that thread has seen.

**Catch-up, one mechanism for every case** (a switch, a return, a lost resume): the engine taking the session over is
given what it missed, read from Harness's own log between its `log_at` and the turn's start (`history_text`:
owner's messages `[USER]`, answers `[ASSISTANT]`, one line per action `[DID]`, failures `[FAILED]`; Harness's own
prompts left out; capped at `CATCH_UP_MAX` = 60 000 characters, first quarter + last three quarters kept). It goes as
the `preface` of the message (`CATCH_UP` text) and the session gets the note "<engine> takes this conversation over".
A resume that fails ("No conversation found", printed by the adapter before any init) starts a new thread with the
whole history the same way - also when the engine itself lost the thread (Codex: `no rollout found for thread id`;
OpenCode: its session gone from its database, checked before `opencode run -s`, which would silently start an empty
one); the map entry is dropped. A thread lost between two messages of the same process fails that turn; the next
message starts a process that finds no thread and catches up.

### 3.2 Refusals, never a hidden fallback

Before starting the process the runner calls `engines.unsupported(engine, plan, mode, agent, approvals, sandbox,
tools)` (`tools` = the agent's `(--disallowedTools, --tools)` values, `runner._agent_tools`) and `providers.missing_for(cfg, engine, model)`. A reason = the turn is not run: the session gets the
error note `ENGINE_REFUSED` ("<engine> cannot do <why>, and Harness never runs it on another engine...") or "The
model M cannot be reached: no key selected for <provider>", and the attempt is recorded failed. The UI greys the same
things from the active engine's caps; `GET /api/engines/{id}/impact` counts what a switch would refuse (sessions in
plan mode, agents, sandboxed / approval agents, permission modes in use) for the confirmation dialog.

### 3.3 Internal one-shot calls: `engines.quick`

Titles, summaries, Team, commit messages, the guide, memory review, feedback call `engines.quick(prompt, system=,
model=, small=, tools=, add_dirs=, append_system=, guarded=)` -> `{ok, text, cost, duration_ms, error, engine, model}`: the active engine, its
small model by default (a Claude alias given to another engine becomes its small / default model,
`resolve_model`), the provider env. `tests/test_engines.py::test_nothing_calls_claude_code_behind_the_active_engine`
fails when a new file calls `claude_code.claude_bin()` itself; the allowed list is Claude Code's own (sign-in test, MCP
settings, doctor, side question, voice mode).

### 3.4 Why Claude Code has no adapter
The protocol IS Claude Code's: an adapter for it would only copy its stdin to its stdout, add a process per turn and
a place for bugs. Its row in `CAPS`, its module `engines/claude_code.py` (the same functions as every engine module,
without `main`), `command("claude-code")` (= `claude_code.claude_bin()`) and the same checks make it an engine like the
others; `tests/fake_claude.py` is the reference every adapter is compared with.

| Key | Values |
|---|---|
| `status` | `ready` / `preview` (usable) / `planned` (in the matrix, not selectable) |
| `auth` | `subscription`, `api_key` |
| `resume`, `steer`, `inject`, `aside`, `plan_mode`, `approvals`, `skills`, `mcp`, `quotas`, `images`, `thinking`, `agents`, `tool_rules`, `oneshot` | bool |
| `modes` | permission modes that work: `bypass`, `acceptEdits`, `default`, `plan`, `sandbox`, `ask` |
| `sandbox` | `native` (its own, fed by Harness) / `harness` (Harness's bubblewrap around the engine: the default of a new engine) / `none` |
| `memory` | `native` / `injected` |
| `cost` | `reported` / `estimated` / `tokens` / `none` |
| `effort` | reasoning levels passed as `--effort` (others are dropped by the runner) |
| `models` | `default` (the engine's list) / `provider` (`provider/model`, any model of a provider) |
| `via` | providers other than its own its models may go through (`openrouter`) |

## 4. Providers

`providers.py` is data: `PROVIDERS`, one entry each - `id`, `label`, `kind` (`subscription`: signed in by its engine,
Claude / ChatGPT; `key`: an API key of the vault), `env` (the variable the engines read), `engines` (who may use it),
`anthropic` / `openai` (its compatible API URLs), `quota` (`claude` | `chatgpt` | `openrouter` | ""), `catalog` (public
model list), `url` (where to get a key). Today: Claude subscription, ChatGPT subscription, OpenRouter, Anthropic API,
OpenAI API.

- **Keys are selected, never taken**: `config.providers.<id>.key` = the NAME of the vault entry chosen in
  Settings -> Providers (`PUT /api/providers/{id}`, `maxxing engines provider <id> <KEY>`). A vault entry named like
  `env` is only offered (`suggested`).
- A turn gets every selected key its engine may use under `env` (`providers.engine_env`), whatever the vault entry is
  called; Claude Code on `openrouter/...` also gets `ANTHROPIC_BASE_URL` = the provider's `anthropic` URL,
  `ANTHROPIC_AUTH_TOKEN` = the key, `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` emptied, `ANTHROPIC_DEFAULT_*_MODEL`
  = the model. Codex on `openrouter/...`: `-c model_provider=openrouter` (Responses API, `OPENROUTER_API_KEY`).
- `providers.missing_for` refuses a model of a key provider without its key; `connected` = a selected key that still
  exists; `openrouter_usage` (credits, `GET /api/v1/key`, cached 2 min) feeds Settings -> Providers and the sidebar.

**Adding a provider** (Grok, Gemini, Kimi, DeepSeek...): one entry in `PROVIDERS` (its `env`, the `engines` that can
use it, its compatible URLs); if an engine with its own provider must go through it, add the id to that engine's
`via` and handle it in `engine_env` (Claude Code: an Anthropic-compatible URL) or the adapter (Codex: an
OpenAI Responses-compatible `model_providers` entry); a `quota` reader in `providers.py` if it has one; tests in
`test_engines.py`. Nothing else changes: Settings -> Providers and the model lists read the registry.

## 5. Adding another engine

A step-by-step guide for a contributor who plugs in a new coding agent CLI (call it `acme`, its module
`engines/acme.py`). Read sections 2 (the protocol) and 3 (the matrix) first; `opencode.py` (a provider-agnostic engine
with an API key) and `codex.py` (a subscription engine with its own sign-in) are the two complete examples.

### 5.1 What the runner reads (the exact events)

The runner starts `python -m maxxing.engines.acme -p --output-format stream-json --verbose --input-format stream-json
[--session-id ID | --resume ID] [--model M] [...]` (section 2.1) and writes one user message per line on stdin. Per
message the adapter prints, one JSON object per line:

```json
{"type":"system","subtype":"init","cwd":"/ws/acme/blog","session_id":"ID","model":"m-1","engine":"acme",
 "claude_code_version":"acme-adapter 1 (Acme 1.2.3)","mcp_servers":[{"name":"browser","status":"connected"}],
 "tools":[],"permissionMode":"bypassPermissions","apiKeySource":"env"}
{"type":"assistant","parent_tool_use_id":null,"session_id":"ID","message":{"model":"m-1","role":"assistant",
 "content":[{"type":"thinking","thinking":"..."},{"type":"text","text":"..."},
            {"type":"tool_use","id":"t1","name":"Bash","input":{"command":"ls"}}],
 "usage":{"input_tokens":400,"cache_read_input_tokens":800,"cache_creation_input_tokens":0,"output_tokens":30}}}
{"type":"user","parent_tool_use_id":null,"session_id":"ID","message":{"role":"user",
 "content":[{"type":"tool_result","tool_use_id":"t1","content":"a.txt","is_error":false}]}}
{"type":"result","subtype":"success","is_error":false,"result":"final text","session_id":"ID",
 "total_cost_usd":0.0025,"duration_ms":5000,"num_turns":1,"usage":{"input_tokens":400,"output_tokens":30,
 "cache_read_input_tokens":800,"cache_creation_input_tokens":0},
 "modelUsage":{"m-1":{"inputTokens":400,"outputTokens":30,"cacheReadInputTokens":800,
                      "cacheCreationInputTokens":0,"costUSD":0.0025,"contextWindow":272000}},"engine":"acme"}
```

- `init` first, once per message, only once the engine printed something (section 2.3);
- `assistant.usage` = the context of the model call that wrote the message (the three input fields add up to it):
  the session's context gauge and Harness's auto-compaction read the last one; `{}` = unknown (no gauge);
- a tool may show running: its `tool_use` first, its `tool_result` later (same `id`), each sent once;
- `result.total_cost_usd` = the thread's running total (section 2.3), `subtype` `success`,
  `error_during_execution` (failure, interrupt) or `error_max_budget_usd`, `errors: [text]` on a failure;
- a provider error: an `assistant` text `API Error (acme): <what it said>` and the failed `result`;
- a lost thread: `No conversation found with session ID: ID` on stderr + the failed `result`, no init, exit 1;
- `control_request` `interrupt` on stdin: answer `control_response`, end the turn (thread kept), wait for the next.

### 5.2 The engine module

Every `engines/<id>.py` exposes the same names; `engines.module(id)` finds it, the API and the CLI never test an
engine's id:

| Name | Required | What |
|---|---|---|
| `ID`, `LABEL`, `PIN`, `ADAPTER_VERSION`, `WINDOW`, `API_DOMAINS` | adapters | its id, its name in messages, the version tested, the adapter's own version, the context window when the engine does not say, the hosts it needs from a walled sandbox (its model API, its sign-in) |
| `info(cfg, keys) -> dict` | yes | its state for `GET /api/engines`: `installed` (version or `True`), `pinned`, `needs` (`install`, `signin`, `key`), extras (Codex: `signed_in`); `ready` = no `needs` |
| `SETTINGS` | yes | its config keys (Claude Code's stay top-level: `default_model`...); the common ones are `engines.<id>.{model, small_model, favorites}` (`engines.settings_of` / `settings_changes`) |
| `DEFAULT_MODEL` | optional | its default model when none is set |
| `home()`, `binary()`, `install() -> (ok, msg)`, `version()` | engines Harness installs | its folder `<state>/engines/<id>/`, its program (`MAXXING_<ID>_BIN` in tests), installed by `POST /api/engines/{id}/install` / `maxxing engines install <id>` (`adapter.npm_install`), `adapter.version_of(binary())` |
| `models()` | optional | the models it lists (the chat list and the catalogue of Settings -> Engine) |
| `model_of(o)` | adapters | the model of the turn: `--model` if it is one of its own, else its setting, else `DEFAULT_MODEL` |
| `setup(o, cwd, tid) -> (env, servers)` | adapters | once per process: its environment (its own folders, keys, MCP secrets) and its config files (instructions, MCP servers, rules), the names of the MCP servers given |
| `Turn(adapter.Turn)` | adapters | `argv(binary)` (one message), `on(event)` (its JSON events -> section 5.1), optionally `done()`, `STOP_SIGNAL`, `LOST` |
| `thread_alive(thread)`, `cleanup(tid)` | optional | whether the engine still has a thread (when its CLI would not say: OpenCode starts an empty session on an unknown id); what to remove when the process ends |
| `main(argv)` | adapters | `return adapter.main(argv, sys.modules[__name__])`, plus `if __name__ == "__main__": sys.exit(main(sys.argv[1:]))` |

### 5.3 What `engines/adapter.py` gives for free

`adapter.main` does everything that is the same for every engine: the arguments (`parse`, `WITH_VALUE`: a flag's value
is never read as a prompt, unknown flags ignored, `--version`), "not installed" (an error result naming Settings ->
Engine), the thread map (`Threads`: Harness id -> `{thread, cost, cwd, model}`, locked, atomic; `--session-id` of a
known id refused, `--resume` of an unknown or dead one answered as a lost thread), `sandbox.prepare` (walls),
the stdin reader (user messages queued, `interrupt` -> `Turn.interrupt()`, end of file), the loop (one `Turn` per
message, the init printed by the turn's first event, the result with the running total saved after each turn, a
one-shot call `oneshot-*` keeps nothing), Stop (SIGTERM: the turn interrupted, exit 143 after `GRACE_S`).

`adapter.Turn.run` starts the engine through `sandbox.popen` (Harness's walls when the turn has some) in its own
process group that dies with the adapter, writes the message on its stdin, reads its stdout as JSON lines into
`on()`, keeps its stderr, and after it ended: `done()`, then the failure text (`stderr_error`: its `Error: …` lines,
warnings left out) or, when it printed nothing and its stderr matches `LOST`, a lost thread. `interrupt()` sends
`STOP_SIGNAL` (SIGINT by default) to **the engine's own process** - found by its program among the descendants, so
bubblewrap, its init and socat are not the ones hit - and kills the group after `GRACE_S` if it is still there; an
interrupt before the engine started cancels the run. `spend(cost)` records the turn's cost and interrupts it past an
agent's budget (`--max-budget-usd`: `subtype: error_max_budget_usd`). Also: `imported_files(cwd)` (the `@` imports of
the folder's CLAUDE.md), `servers_of(o, cwd, engine)` (the MCP servers of section 6.4, translated to
`{type: remote, url, headers} | {type: local, command, environment}`, an agent's forbidden ones dropped),
`init_event`, `result_event`, `error_result`, `emit`, `machine()`, `npm_install`, `version_of`, `safe_name`.

### 5.4 Steps

1. **The CLI**: find its headless mode with JSON events (one process per message, the message on stdin), how it
   resumes a thread by id, what it prints for an unknown thread, how it is interrupted (signal) and stopped, where it
   keeps its data (an env variable to point it under `<state>/engines/<id>/`), how it reads instructions, MCP servers
   and its model. Record a real run of each case (text, a tool, a resume, an unknown resume, an interrupt, a provider
   error): the fake CLI copies those shapes.
2. **The module**, stdlib only (`engines/acme.py`): the constants and functions of 5.2. `setup` puts the engine's data
   under `home()` (never the user's own config folder), its credentials from the turn's environment (the provider keys
   selected, `providers.engine_env`; never written by the adapter), its instructions and MCP servers in files or its
   environment - **never on its command line** (`ps` shows it to every user, and Linux refuses an argument over
   128 KiB). Its own self-update off (the version is pinned).
3. **The translation** (`Turn.on`): text, reasoning (`thinking`), each tool to Claude Code's tool names (section 2.3:
   the UI draws `Bash`, `Read`, `Write`, `Edit`, `WebSearch`, `TodoWrite`, `mcp__<server>__<tool>`...), the usage of
   each model call (fresh input / cached / output, the reasoning counted once), the turn's cost (`spend`), its
   errors (`errors` + `API Error` text; a notice the engine retries after is not an error unless it gives up).
4. **Memory and skills**: the folder's CLAUDE.md and its imports (`adapter.imported_files`) if the engine does not read
   them, `--system-prompt` / `--append-system-prompt` (the levels above, Harness's notes), `skills.catalogue(cwd)`,
   `mcp_bridge.note(...)` (servers to reconnect) - all in the engine's instructions (section 2.5, 6.3).
5. **MCP servers**: `adapter.servers_of(o, cwd, ID)` translated to its format; header and env values in its
   environment, named by its config (section 6.4).
6. **Rules and sandbox**: `sandbox: "harness"` is the default of a new engine - the adapter runs it whole inside
   Harness's bubblewrap (section 6.1, nothing to write: `Turn.run` uses `sandbox.popen`), full access inside, its
   `API_DOMAINS` reachable. Translate Claude Code's path deny rules of `--settings` and an agent's `--tools` /
   `--disallowedTools` to the engine's own rules if it has some (`tool_rules: true`, test them with a real run), else
   `tool_rules: false` (writing, the web and MCP servers become walls, finer rules are refused: section 6.2).
7. **Cost**: reported by the engine (`cost: "reported"`), else estimated from a price list (`"estimated"`, section
   6.5), else `"tokens"` (agents' budgets cannot be measured: say so).
8. **Threads and catch-up**: nothing to write - Harness keeps one thread per engine and gives the history the engine
   missed (section 3.1). Make sure a lost thread is reported (5.1), never silently replaced by an empty one
   (`thread_alive` when the CLI does not say).
9. **Sign-in, install, version**: `install()` (pinned, `adapter.npm_install` for an npm package, no install scripts),
   `version()`; a subscription sign-in like Codex's (`login_device`: a URL and a code shown in Settings -> Engine,
   with a timeout and a clear error) and `signed_in()` that checks more than a file being there.
10. **The registry**: its row in `engines.CAPS` and `ORDER` (honest values, section 3), its model format in
    `engines.model_fits`, its providers (`engines` of the `PROVIDERS` entries, section 4), its choice in `install.sh`
    (`choose_engine`, `ENGINE`).
11. **The fake CLI** `tests/fake_acme.py`: the shapes of step 1, a thread store (an unknown resume fails like the real
    one), and prompt words for each case - a tool (with a started then completed event if the engine has them), a
    provider error, an error on stderr with exit 1, retry notices, a slow turn that records the stop signal it got.
12. **Tests** in `tests/test_engines.py` (the Codex and OpenCode ones are the models): a turn with a tool, a resume,
    the cost of two turns (the second one priced alone), the context, a lost thread restarted with the history, a
    steer and a Stop (the engine got its stop signal, the next message resumes), the same inside the sandbox, an
    agent's budget, the errors said, the memory and skills given, MCP servers (secrets never on the command line), a
    refused turn, a one-shot call, the sign-in.
13. **UI and docs**: its panel blocks in `EnginesSettings.tsx` and its texts (`engines.<id>.*`, both languages in
    `web/src/i18n/en.ts` and `fr.ts`); the user docs - the matrix of `docs/user/40-engines.md`, a page
    `docs/user/4N-engine-<id>.md` with the same blocks as the others, the help index -, CHANGELOG / CHANGES.

### 5.5 Checklist

| Item | Where |
|---|---|
| Module: the names of 5.2, stdlib only | `engines/<id>.py` |
| Matrix row, honest; `sandbox: "harness"` unless it has its own fed by Harness | `engines.CAPS`, `ORDER` |
| `API_DOMAINS` (its providers' APIs and sign-in) | the module |
| Init only after the engine's first event; a lost thread said, never replaced by an empty one | `adapter.main`, `LOST` / `thread_alive` |
| Running cost across processes, usage counted once, context per model call | `Turn.on`, `spend`, `threads.json` |
| Interrupt reaches the engine itself (inside the sandbox too), Stop ends the turn | `STOP_SIGNAL`, a real run |
| Forbidden tools: its own rules (`tool_rules: true`) or walls only | the module, the matrix |
| Memory and skills in its instructions (`skills.catalogue`), never on its command line | `setup` |
| MCP servers: `adapter.servers_of(o, cwd, "<id>")` translated, secrets in its environment | `setup` |
| Cost: reported, else `estimated` from a price list; an agent's budget enforced | the module |
| Providers (`engines` of `PROVIDERS`), model format (`model_fits`), panel and texts, `install.sh` choice | 4, 5.4 |
| Fake CLI + tests (5.4 steps 11-12) | `tests/` |
| User page `docs/user/4N-engine-<id>.md`, the matrix of `40-engines.md`, the help index | docs |

## 6. The same rules for every engine

### 6.1 Harness's sandbox (`engines/sandbox.py`, `sandbox: "harness"`)

Claude Code's sandbox only wraps its shell commands; an engine without one is wrapped whole by its adapter
(`sandbox.popen` instead of `subprocess.Popen`, after `sandbox.prepare(o)` set `o["_walls"]`; a missing `bwrap` /
`socat` = an error result naming `maxxing agents sandbox-setup`). The walls come from the same source as Claude
Code's: the `sandbox` block of `--settings` written by `agent_guard` (`settings` for an agent, `topic_settings` for a
topic in mode Sandbox), plus an agent's forbidden tools (6.2). `sandbox.walls(o)` -> `{deny_read, allow_read, write,
deny_write, domains, no_web_tool, mcp_off}` or None (no wall: the engine runs as before).

bubblewrap: `--cap-drop ALL` (no mount, no ptrace), `--unshare-pid/ipc/uts/cgroup-try`, `--die-with-parent`, its
own `/proc` (the server's processes and their environment are invisible) and `/dev`, `/sys` read only, `/run` masked
(tmpfs: no systemd, D-Bus or Docker socket; only the target of `resolv.conf` re-bound), `--ro-bind / /` (or
`--bind / /` when only the network or MCP is walled), a private `/tmp` (tmpfs; the turn's folder stays visible read
only when it lives in /tmp), the `write` folders bound read-write (again after the denied ones, so a writable folder
under a hidden one comes back), `deny_read` hidden (tmpfs on a folder, `/dev/null` on a file; globs expanded),
`allow_read` re-bound read only, `deny_write` re-bound read only, then the engine's own folders writable (`own`:
`<state>/engines/<id>`: sessions, sign-in) and its program read only (`<own>/npm`, `MAXXING_<ID>_BIN` anywhere).

`sandbox.PERSIST`, one list, stays read only even where writing is allowed: whatever would run later outside the
sandbox (`/etc`, `/usr`, `/boot`, `/var/spool`, `/var/lib/{systemd,dpkg,apt}`, the shell start-up files, `~/.ssh`,
`~/.gitconfig`, `~/.npmrc`, `~/.config/{git,systemd,autostart,environment.d}`, `~/.local/bin`, Claude Code's program
and `~/.claude.json`; Harness's code, state, extensions, the `.claude` / `.mcp.json` / `.maxxing.json` / `agent.json`
of topics and agents, the `.git/hooks` and `.git/config` of clones). A missing `~/` entry is kept missing: its folder
is sealed read only and its other entries re-bound writable.

Last, a launcher (`SECCOMP_EXEC`, `python -I -S`) sets `no_new_privs` and a seccomp filter (`socket(AF_UNIX)` and
`io_uring_setup` -> EPERM, x32 refused, a foreign ABI killed) and execs the engine, after `socat` (network walls) is
already listening: no local service can be asked to run something outside. x86-64 and ARM64 only
(`sandbox.ARCHES`); elsewhere `prepare` refuses a walled turn with the reason, never runs it unfiltered. Inside, the
engine runs in full access (Codex `--dangerously-bypass-approvals-and-sandbox`, OpenCode `--auto`): nothing is
retried outside, so a topic's sandbox needs no approval tool (the runner adds it only for a `native` sandbox).

Known limits: a missing persistent file inside the workspace can still be created (a topic's `.claude/settings.json`
when it has none); clones deeper than `topics/*/*` are not covered; with no writing wall `/tmp` is the server's (its
unix sockets stay unreachable); without capabilities, files of other system users become unreadable inside.

Network: `domains` None = the server's network (a topic's sandbox: any public site). A list = `--unshare-net` and a
CONNECT / plain-HTTP proxy of the adapter (`sandbox.Proxy`, allow-list of host names, `*.example.com` allowed) on a
unix socket bound inside, exposed by `socat` on `127.0.0.1:3128` with `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`; the
allow-list = the agent's domains + the engine's `API_DOMAINS` (OpenCode: OpenRouter, Anthropic, OpenAI, models.dev,
opencode.ai; Codex: OpenAI, ChatGPT sign-in, OpenRouter). The proxy opens CONNECT to port 443 and plain HTTP to port
80 only. An MCP server the agent may not use is never handed to the engine (`mcp_bridge.servers` filters it).

`maxxing` inside the walls (`sandbox.CliRelay`): as a plain `maxxing …` in Claude Code's sandbox (`excludedCommands`),
it runs outside them. Every `maxxing` of the turn's PATH (resolved: `/usr/local/bin/maxxing` is a link) is covered
by a read-only client (`CLI_SHIM`, `python -IS`, stdlib); it connects to `127.0.0.1:$MX_CLI_PORT` (3129 inside a
network of its own, else a free port of the server's loopback), exposed by `socat` (started before the seccomp
filter) on the relay's unix socket. The relay, in the adapter (so in the turn's unit), checks the sandbox's token
(`MX_CLI_TOKEN`, 32 random bytes, only in the engine's environment), then runs the real first `maxxing` of the PATH
with the turn's environment and folder (a folder that exists only inside, its own `/tmp`, falls back to the turn's)
and streams stdin / stdout / stderr / the exit code (frames: kind byte + 4-byte length; in `H` `I` `E`, out `O` `R`
`X`). The agent guard then finds the turn by its cgroup, as for Claude Code. Without it, the command ran inside: the
state hidden or read only, the agent "not found", and an agent's own conversation refused `maxxing agents cron
<itself>`. A dropped client kills its command; the relay closes with the engine.

MCP servers: Claude Code starts its own outside its sandbox; an engine starts them itself, so inside. The adapter
makes the relay before the engine's config (`sandbox.make_relay` -> `o["_relay"]`, its environment set by `use_env`
after `setup`); `adapter.servers_of` then gives the engine, for each local server, the shim instead
(`relay.add_mcp(name, command, environment)` -> `python -IS <shim> --mx-relay PORT TOKEN --mx-mcp NAME`: on the
command line, Codex filters the environment of its servers). The relay starts only a server registered for the
turn, with no extra argument, with the turn's environment plus the server's own (its secrets never reach the
engine's environment). So `npx` servers (their cache in `~/.npm`, read only inside), the Harness Browser's
"take over" (its requests are files in the state) and the Browser / Devices tools of an agent with a network of its
own (Harness's server on 127.0.0.1) work as on Claude Code. Remote servers are reached by the engine: their host
names join the proxy's allow-list (`sandbox.mcp_hosts`).

"Protect the secrets" on an engine without tool rules (matrix `tool_rules` false: Codex, `TOOL_RULES` of its
module): its `Read(//path)` deny rules (`spawn.protected_paths`) become hidden files (`sandbox.protected`), in its
walls or, without walls, in light ones (`sandbox.light`: `--dev-bind / /` + the hidden files + the relay, no other
limit, no seccomp: a session with full access). `~/.ssh` stays visible (git and ssh of its commands), as for Claude
Code's commands. Without bubblewrap the light walls are skipped (the rest of the protection is then the engine's
instructions only). A file hidden this way reads as "Permission denied" (`/dev/null` on a `nodev` folder) or empty.

What an engine does by itself is turned off where Harness does it: OpenCode's automations (`automations: false`)
and image / video tools (permissions `generate_image`, `generate_video`: billed apart from the turn's cost); Codex's
`codex.FEATURES_OFF` (memories, ChatGPT apps and plugins, browser and computer use, hooks, MCP dependency install,
the daemon, image generation, tool suggestions). OpenCode's cache warming runs only while its process lives (one
turn) and is not configured: nothing to turn off.

Environment (`providers.engine_env`, `providers.CREDENTIALS`): an engine other than Claude Code loses every known
credential (Claude Code's sign-in, keys exposed from the vault, an agent's named keys) and gets only the key selected
in Settings -> Providers for the provider of its model; Claude Code on a subscription never gets a provider key.
Known limit: the engine's own sign-in (its folder, that one key) is readable by its commands, as Claude Code's
sign-in variables are.

Tests: `MAXXING_SANDBOX_WRITABLE` (colon-separated folders) adds writable folders (the fake CLIs' records);
`tests/test_engine_sandbox.py` runs real walls where bubblewrap exists.

### 6.2 An agent's forbidden tools as walls

`sandbox.tool_walls(disallowed, tools)`: Write and Edit forbidden (or absent from `--tools`) -> `write: []` (every
folder read only but the engine's own); WebFetch and WebSearch -> `domains: []` (no site but the engine's API) and
`no_web_tool` (Codex `-c web_search="disabled"`); `mcp__<server>[__tool]` -> the server is not given (`mcp_off`).
Bash forbidden with writing and the web also forbidden = a shell that only reads: accepted. What is left
(`unenforceable`: a fine rule such as `Bash(rm:*)`, Bash alone, Read) needs the engine's rules (`tool_rules: true`:
Claude Code, OpenCode's permissions); otherwise `engines.unsupported` refuses the agent and names the tools.

### 6.3 Skills (`engines/skills.py`)

`skills.catalogue(cwd)`: the SKILL.md files of Claude Code's `skills` folder, then of `.claude/skills` in every folder
from the workspace down to `cwd` (the nearer wins on a name), as a short list (name, description, path; at most 120)
appended to the engine's instructions (Codex `developer_instructions`, OpenCode's instructions file). The engine
reads a SKILL.md when a task matches, as Claude Code does.

### 6.4 MCP servers (`engines/mcp_bridge.py`)

`mcp_bridge.servers(o, cwd, engine)` -> Claude Code configs: those of `--mcp-config` (Harness's own servers; with
`mcp_auto`, the servers chosen for the turn), plus, when the turn is not `--strict-mcp-config`, every server Claude
Code would load in the folder (`mcp_auto.candidates`: user scope, local and approved project ones). `${VAR}` /
`${VAR:-default}` are expanded from the turn's environment (the Keys vault). An http/sse server without an
`Authorization` header that has an OAuth token in Claude Code's `.credentials.json` (`mcpOAuth`, matched on
`serverName` and `serverUrl`) gets `Authorization: Bearer` while the token is valid (> 60 s left); an expired one is
not passed, marked in `<state>/engines/mcp-auth.json` (`{server: {engine: time}}`, cleared at the next valid use),
named in the instructions (`mcp_bridge.note`) and shown by `GET /api/mcp` (`engine_auth`) as "To reconnect for
<engine>" (Settings -> MCP, Connect = Claude Code's sign-in, reused by every engine). `adapter.servers_of` translates
them (`adapter.translate`, OpenCode's own format) and drops an agent's `mcp_off` servers. Codex's adapter writes no
secret anywhere: header values go in Codex's environment as `MX_MCP_<n>_H<i>`, named by
`mcp_servers.<k>.env_http_headers`; a stdio server's env values as `MX_MCP_<n>_<NAME>` (two servers may both want
`API_KEY`), forwarded by `env_vars` and renamed back by `/bin/sh -c 'NAME="$MX_MCP_<n>_NAME" exec "$0" "$@"'` in front
of its command.

### 6.5 Cost

An engine that reports no dollars gets an estimate (`cost: "estimated"`): Codex prices its tokens at the list prices
of OpenRouter's public catalogue (`openai/<model>` or the OpenRouter model; fresh input, cached input and output
priced apart), cached a day in `<state>/engines/codex/prices.json` (`MAXXING_CODEX_PRICES_URL`, a `file://` URL in
tests); an unknown model costs 0. The model priced is the one that answered (Codex's record of the turn), so a
session without a model set (Codex's own default) is priced too. Also on a ChatGPT plan (paid by the month): the
agents' budgets stay measurable and enforced (`Turn.spend`, checked every second while Codex works).

## 7. The installer

`install.sh` asks which engine runs the sessions (`choose_engine`: Claude Code recommended, Codex, OpenCode; `ENGINE=`
without a terminal, default `claude-code`; a re-run keeps the configured `engine`). Claude Code is installed in every
case (the reference engine, the voice mode uses it). Another engine: step "Engine (<id>)" = `maxxing engines install
<id>` then `maxxing engines use <id> --before-sign-in`; the web onboarding's "Connect" step shows that engine's panel
and Settings -> Providers.

## 8. Bumping a pinned version

Engines move fast (OpenCode: ~15 releases a month, renamed tools and permissions; Codex: weekly). For each bump: read
the release notes, run a real turn (text, a tool, a resume, an unknown resume, an interrupt, a provider error) with
`MAXXING_STATE=/tmp/…`, compare its JSON (and, for Codex, its rollout file: `turn_context`, `token_count`) with the
fake's shapes, update the fake and the translation if a tool, a field or an error text was renamed, run
`tests/test_engines.py`, then move `PIN`.

## 9. Engines today

| Engine | Adapter | Status | Notes |
|---|---|---|---|
| Claude Code | none (native) | ready | the reference; Claude plan or Anthropic key; `openrouter/...` models through OpenRouter's Anthropic API (own thread `claude-code@openrouter`) |
| OpenCode | `engines/opencode.py` | preview | `opencode run --standalone --format json` per message (message on stdin), XDG folders under `<state>/engines/opencode/home`, thread map `threads.json` (a session gone from its database = lost, `thread_alive`); interrupt = SIGTERM to OpenCode itself; any `provider/model` with its provider's key selected; permissions v2 `[{action, resource, effect}]` (last rule wins) carry the path deny rules and an agent's forbidden tools; budget `--max-budget-usd` enforced (interrupt, `error_max_budget_usd`); Harness's sandbox (6.1); no approvals, no Add to plan, no side question, no plan mode |
| Codex | `engines/codex.py` | preview | below |
| Gemini CLI | – | not planned | Google moved consumer accounts to another CLI (June 2026); Gemini models are reachable through OpenCode with a key |

### 9.1 Codex

- **Program**: `@openai/codex` `PIN` 0.172.0, this platform's npm package only (`--ignore-scripts`) under
  `<state>/engines/codex/npm`; binary `node_modules/@openai/codex-<plat>/vendor/<rust triple>/bin/codex`
  (`MAXXING_CODEX_BIN` in tests).
- **Per message**: `codex exec -C <cwd> --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
  -c cli_auth_credentials_store="file" -c check_for_update_on_startup=false -c features.memories=false
  -p mx-<thread> [-m model] [resume <thread>] -`, the message on stdin; `--ephemeral` for a one-shot call (no rollout).
  Harness's thread id -> Codex's `thread_id` + the running cost in `<state>/engines/codex/threads.json`.
- **Profile** `$CODEX_HOME/mx-<thread>.config.toml` (0600, written by `setup` for the process, removed at its end;
  left ones go after two days): `developer_instructions` (folder `CLAUDE.md` + imports + appended prompt + skills
  catalogue + MCP note), `mcp_servers.<name>` (6.4), `web_search = "disabled"` (web forbidden),
  `model_reasoning_effort`, the OpenRouter `model_providers` entry for `openrouter/...`. Nothing of it on the command
  line (`ps`, the 128 KiB limit of one argument). `$CODEX_HOME/config.toml` (written when missing): the sign-in in
  `auth.json` (`cli_auth_credentials_store = "file"`: no keyring on a server, and the sandbox sees only this folder),
  no update check, no memories of its own.
- **Events** (`exec --json`) -> protocol: `thread.started` (thread id; the init event follows it), `item.started` /
  `item.updated` of `command_execution`, `mcp_tool_call`, `web_search` -> the `tool_use` at once (running card), its
  `item.completed` -> the `tool_result`; `agent_message` -> text (held until the next item so it carries its usage),
  `reasoning` -> thinking, `file_change` -> one `Write` (add) / `Edit` per file, `mcp_tool_call` ->
  `mcp__<server>__<tool>` (an error: its message), `web_search` -> `WebSearch` ("Searched: <query>"), `todo_list`
  (started / updated / completed) -> `TodoWrite` when the list changed; `error` items and top-level `error` events
  ("Reconnecting… 2/5") are notices - the last one is the error when Codex gives up without `turn.failed`;
  `turn.failed` -> `API Error (codex): ...` + `result` `is_error`. Exit 1 with nothing printed: its `Error: …` line
  (`no rollout found for thread id` = a lost thread, section 3.1).
- **Tokens, model, context** (`codex.Rollout`): read from Codex's own record of the thread,
  `$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl` (tailed while the turn runs): `turn_context.model` = the
  model that answered (also when none was given: Codex's default, else the first of `codex debug models` by
  `priority`), `token_count.info.total_token_usage` = the thread's totals (the turn = the difference with the totals
  before it), `last_token_usage` = the last model call (the context: its `input_tokens` hold the cached ones,
  `output_tokens` the reasoning ones - neither is added again), `model_context_window`. Without a rollout (a one-shot
  call): `turn.completed.usage`. Cost estimated (6.5).
- **Sign-in**: `CODEX_HOME=<state>/engines/codex/codex-home` (never `~/.codex`). ChatGPT plan: `codex login
  --device-auth` (`codex.login_device(timeout)`: the URL and the code to enter, killed after 15 minutes or by
  `login_cancel`; `login_error` turns its output into what to tell - the code expired, or "Device code authorization"
  to turn on in ChatGPT -> Settings -> Security, by an admin on a Team / Enterprise / Edu workspace); else the OpenAI
  key selected (`OPENAI_API_KEY` -> `CODEX_API_KEY`); or an `openrouter/...` model with the OpenRouter key.
  `signed_in()`: an `auth.json` with a refresh token or a key, accepted by `codex login status` (run again when the
  file changes), and no turn refused for the sign-in since it was written (`mark_signed_out`: a 401, a refresh token
  expired, revoked or already used). Codex refreshes its token itself, under its own `auth.lock` in `CODEX_HOME`;
  Harness adds no lock (one around every turn would run them one at a time) - a refresh lost to a race shows as
  "refresh token already used" and the sign-in is asked again.
- **Steer / Stop**: SIGINT to the Codex process itself (inside the sandbox too: `adapter.engine_pids`), which records
  the turn as aborted and exits; its group is killed after `GRACE_S` if it is still there. The next message resumes
  the thread.
- **Limits** (matrix): no approvals, no plan mode, no Add to plan, no side question; sandbox and an agent's forbidden
  writing / web / MCP servers by Harness's sandbox (6.1-6.2), finer tool rules refused (`tool_rules: false`); no
  images.
