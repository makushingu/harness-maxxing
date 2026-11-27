# Engines - one active engine, adapters for other coding agents

An **engine** is the coding agent CLI that runs Harness's turns. **One engine is active for the whole of Harness**
(config `engine`, Settings -> Engine, `maxxing engines use <id>`): every session (archived ones too), agent, Jarvis,
cron, Telegram message and internal one-shot call runs on it. There is no per-session engine and no hidden fallback:
what the active engine cannot do is greyed in the UI and **refused by the server with the reason**, never run on
another engine behind the user's back. Claude Code is the default and the reference. This page is for whoever adds or
maintains an engine or a provider: the protocol, the matrix, threads and catch-up, providers, the adapter, the tests.

Code: `server/maxxing/engines/` (`__init__.py` = registry, matrix, `quick()`; **one module per engine, Claude Code
included**: `claude_code.py`, `opencode.py`, `codex.py`), `providers.py` (who the models are paid to),
`api/engines.py`, `api/providers.py`, `cmd_engines.py`; runner: `sessions/runner.py` (`_switch_thread`,
`history_text`); UI: `web/src/features/engines/` (Settings -> Engine, Settings -> Providers). HTTP contract: API.md,
"Engines" and "Providers". User docs: `docs/user/40-engines.md` and one page per engine (`41-engine-claude-code.md`, `42-engine-codex.md`, `43-engine-opencode.md`).

**An engine = four things, the same for every engine** (Claude Code is the complete example):

| Part | Where | Claude Code | OpenCode | Codex |
|---|---|---|---|---|
| a row of the matrix | `engines.CAPS`, `engines.ORDER` | `claude-code` | `opencode` | `codex` |
| an engine module (section 5.1) | `engines/<id>.py` | `claude_code.py` (no adapter) | `opencode.py` (+ adapter `main`) | `codex.py` (+ adapter `main`) |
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
| `--session-id ID` | new thread with this id (chosen by Harness) | keep a map ID -> the engine's own id (opencode: `threads.json`). If ID is already known: print `Error: Session ID ID is already in use.` on stderr, exit 1 |
| `--resume ID` | go on in that thread | unknown ID: print `No conversation found with session ID: ID` on stderr (and a `result` with `is_error`), exit 1 - Harness starts a new thread and says so |
| `--model M` | model id | only a model of this engine is ever given (`engines.model_fits`, `providers.cli_model`: Claude Code / Codex get `vendor/model` without the `openrouter/` prefix); none = use the engine's default |
| `--append-system-prompt T`, `--system-prompt T` | extra instructions (notes, MCP hints, **the memory of the levels above**) | must reach the model (opencode: an `instructions` file) |
| `--mcp-config F` (repeatable; a path or JSON `{"mcpServers": {name: {command,args,env} \| {type,url,headers}}}`) | MCP servers of this turn: approvals, browser, devices, Settings -> MCP | translate to the engine's MCP config, or declare `mcp: false` |
| `--permission-mode X`, `--dangerously-skip-permissions`, `--settings J`, `--permission-prompt-tool T`, `--allowedTools`, `--disallowedTools`, `--effort E`, `--add-dir D`, `--agents J`, `--max-budget-usd N` | Claude Code's controls | ignore what the matrix says the engine does not do: the runner refuses a turn that needs it (section 3.2) |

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
a `result` with `is_error` and `errors`. Harness only reads sign-in errors and rate limits of a **Claude Code thread on its own provider** (thread key
`claude-code`): another engine's key error, or Claude Code on OpenRouter, never marks the Claude account signed out.

### 2.5 Memory
Workspace memory is `CLAUDE.md` + `@memory.md` at each level (workspace, project, topic). The runner gives the
levels **above** the turn's folder in `--append-system-prompt` (always, for an engine other than Claude Code); the
adapter makes sure the folder's own `CLAUDE.md` and the files it imports reach the model (opencode reads every
`CLAUDE.md` itself but does not follow `@` imports: the adapter adds the imported files as `instructions`; Codex reads `AGENTS.md` only: its adapter gives the folder's `CLAUDE.md`,
its imports and the appended prompt as `developer_instructions`).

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
A resume that fails ("No conversation found") starts a new thread with the whole history the same way.

### 3.2 Refusals, never a hidden fallback

Before starting the process the runner calls `engines.unsupported(engine, plan, mode, agent, approvals, sandbox,
tools)` (`tools` = the agent's `(--disallowedTools, --tools)` values, `runner._agent_tools`) and `providers.missing_for(cfg, engine, model)`. A reason = the turn is not run: the session gets the
error note `ENGINE_REFUSED` ("<engine> cannot do <why>, and Harness never runs it on another engine...") or "The
model M cannot be reached: no key selected for <provider>", and the attempt is recorded failed. The UI greys the same
things from the active engine's caps; `GET /api/engines/{id}/impact` counts what a switch would refuse (sessions in
plan mode, agents, sandboxed / approval agents, permission modes in use) for the confirmation dialog.

### 3.3 Internal one-shot calls: `engines.quick`

Titles, summaries, Team, commit messages, the guide, memory review, feedback call `engines.quick(prompt, system=,
model=, small=, tools=, add_dirs=, extra=)` -> `{ok, text, cost, error, engine, model, raw}`: the active engine, its
small model by default (a Claude alias given to another engine becomes its small / default model,
`resolve_model`), the provider env. `tests/test_engines.py::test_nothing_calls_claude_code_behind_the_active_engine`
fails when a new file calls `spawn.claude_bin()` itself; the allowed list is Claude Code's own (sign-in test, MCP
settings, doctor, side question, voice mode).

### 3.4 Why Claude Code has no adapter
The protocol IS Claude Code's: an adapter for it would only copy its stdin to its stdout, add a process per turn and
a place for bugs. Its row in `CAPS`, its module `engines/claude_code.py` (the same functions as every engine module,
without `main`), `command("claude-code")` (= `spawn.claude_bin()`) and the same checks make it an engine like the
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

## 5. Writing an adapter

### 5.1 The engine module
Every `engines/<id>.py` exposes the same names; `engines.module(id)` finds it, the API and the CLI never test an
engine's id:

| Name | Required | What |
|---|---|---|
| `info(cfg, keys) -> dict` | yes | its state for `GET /api/engines`: `installed` (version or `True`), `pinned`, `needs` (`install`, `signin`, `key`), extras (Codex: `signed_in`); `ready` = no `needs` |
| `SETTINGS` | yes | its config keys (Claude Code's stay top-level: `default_model`...); the common ones are `engines.<id>.{model, small_model, favorites}` (`engines.settings_of` / `settings_changes`) |
| `DEFAULT_MODEL` | optional | its default model when none is set |
| `PIN`, `install() -> (ok, msg)`, `version()` | engines Harness installs | its pinned version, installed under `<state>/engines/<id>/` by `POST /api/engines/{id}/install` / `maxxing engines install <id>` |
| `models()` | optional | the models it lists (the chat list and the catalogue of Settings -> Engine) |
| `main(argv)` + a `Turn` | adapters | the adapter itself (`python -m maxxing.engines.<id>`), stdlib only: one `Turn` per user message (argv, run, `on(event)` translation, `interrupt()`), init / result events |

### 5.2 Steps

1. `server/maxxing/engines/<id>.py`, **stdlib only**, runnable as `python -m maxxing.engines.<id>`; start from
   `opencode.py` or `codex.py` (argument parsing `WITH_VALUE`, threads map, event translation, interrupt, SIGTERM).
2. Run the engine in the turn's folder (set `PWD` too: OpenCode takes its project from `$PWD`). Translate Claude
   Code's path deny rules of `--settings` (the server's secrets, a topic's `.maxxing.json`) and an agent's
   `--tools` / `--disallowedTools` to the engine's own rules (`tool_rules: true`), or rely on the walls
   (`tool_rules: false`: writing / web / MCP become walls, finer rules are refused). Test them with a real run:
   OpenCode matches a path inside the project by its relative path only.
3. Its own data under `<state>/engines/<id>/` (`engines.state()`), never in the user's folders (Codex: `CODEX_HOME`);
   credentials come from the turn's environment (the provider keys selected, `providers.engine_env`), never written
   by the adapter.
4. A pinned version (`PIN`), installed by `install()`; the engine's own self-update switched off.
5. Its entry in `engines.CAPS` and `engines.ORDER` (honest values, section 3), its model format in
   `engines.model_fits`, its providers (`engines` of the `PROVIDERS` entries), its module (5.1), its panel blocks
   in `EnginesSettings.tsx` with its texts (`engines.<id>.*`, both languages), its choice in `install.sh`
   (`choose_engine`, `ENGINE`).
6. A fake CLI in `tests/fake_<id>.py` (shapes copied from real runs) and tests in `tests/test_engines.py`: a turn
   with a tool, a resume, a steer, a provider error, the memory given, a refused turn, a one-shot call.
7. The user docs (`docs/user/40-engines.md`: matrix, and a page `docs/user/4N-engine-<id>.md` with the same
   blocks as the others), CHANGELOG / CHANGES. The checklist of section 6.6.

## 6. The same rules for every engine

### 6.1 Harness's sandbox (`engines/sandbox.py`, `sandbox: "harness"`)

Claude Code's sandbox only wraps its shell commands; an engine without one is wrapped whole by its adapter
(`sandbox.popen` instead of `subprocess.Popen`, after `sandbox.prepare(o)` set `o["_walls"]`; a missing `bwrap` /
`socat` = an error result naming `maxxing agents sandbox-setup`). The walls come from the same source as Claude
Code's: the `sandbox` block of `--settings` written by `agent_guard` (`settings` for an agent, `topic_settings` for a
topic in mode Sandbox), plus an agent's forbidden tools (6.2). `sandbox.walls(o)` -> `{deny_read, allow_read, write,
deny_write, domains, no_web_tool, mcp_off}` or None (no wall: the engine runs as before).

bubblewrap: `--ro-bind / /` (or `--bind / /` when only the network is walled), `--unshare-pid/ipc/uts`,
`--die-with-parent`, a private `/tmp` (tmpfs; the turn's folder stays visible read only when it lives in /tmp), the
`write` folders bound read-write (again after the denied ones, so a writable folder under a hidden one comes back),
`deny_read` hidden (tmpfs on a folder, `/dev/null` on a file; globs expanded), `allow_read` re-bound read only,
`deny_write` re-bound read only, then the engine's own folders writable (`own`: `<state>/engines/<id>`: program,
sessions, sign-in) and the folder of its program read only (`MAXXING_<ID>_BIN` anywhere). Inside, the engine runs in
full access (Codex `--dangerously-bypass-approvals-and-sandbox`, OpenCode `--auto`): nothing is retried outside, so
a topic's sandbox needs no approval tool (the runner adds it only for a `native` sandbox).

Network: `domains` None = the server's network (a topic's sandbox: any public site). A list = `--unshare-net` and a
CONNECT / plain-HTTP proxy of the adapter (`sandbox.Proxy`, allow-list of host names, `*.example.com` allowed) on a
unix socket bound inside, exposed by `socat` on `127.0.0.1:3128` with `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`; the
allow-list = the agent's domains + the engine's `API_DOMAINS` (OpenCode: OpenRouter, Anthropic, OpenAI, models.dev,
opencode.ai; Codex: OpenAI, ChatGPT sign-in, OpenRouter). Known limit: the engine's own sign-in (its folder, its
key in the environment) is readable by its commands, as Claude Code's sign-in variables are.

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
<engine>" (Settings -> MCP, Connect = Claude Code's sign-in, reused by every engine). OpenCode's adapter translates
them (`opencode.translate`); Codex's passes no secret on its command line: header values and stdio env values go in
Codex's environment, named by `mcp_servers.<k>.env_http_headers` / `env_vars`. `servers_of` drops an agent's
`mcp_off` servers.

### 6.5 Cost

An engine that reports no dollars gets an estimate (`cost: "estimated"`): Codex prices its tokens at the list prices
of OpenRouter's public catalogue (`openai/<model>` or the OpenRouter model; fresh input, cached input and output
priced apart), cached a day in `<state>/engines/codex/prices.json` (`MAXXING_CODEX_PRICES_URL`, a `file://` URL in
tests); an unknown model costs 0. Also on a ChatGPT plan (paid by the month): the agents' budgets stay measurable.

### 6.6 Checklist to add an engine

| Item | Where |
|---|---|
| Module: `PIN`, `install()`, `version()`, `info(cfg, keys)` (`installed, pinned, signed_in, needs`), `models()`, `SETTINGS`, the adapter (`Turn`, `main`) | `engines/<id>.py` (5.1) |
| Matrix row, honest; `sandbox: "harness"` unless it has its own fed by Harness | `engines.CAPS`, `ORDER` |
| `API_DOMAINS` (its providers' APIs and sign-in) | the module |
| Spawn through `sandbox.popen` after `sandbox.prepare` | the adapter |
| Forbidden tools: its own rules (`tool_rules: true`) or walls only | the adapter, the matrix |
| Memory and skills in its instructions (`skills.catalogue`) | the adapter |
| MCP servers: `opencode.servers_of(o, cwd, "<id>")` translated to its format, secrets never on its command line | the adapter |
| Cost: reported, else `estimated` from a price list | the adapter's result event |
| Providers (`engines` of `PROVIDERS`), model format (`model_fits`), panel and texts, `install.sh` choice | 4, 5.2 |
| Fake CLI + tests (turn, tool, resume, steer, error, memory, skills, MCP, sandbox, refusal) | `tests/` |
| User page `docs/user/4N-engine-<id>.md`, the matrix of `40-engines.md`, the help index | docs |

## 7. The installer

`install.sh` asks which engine runs the sessions (`choose_engine`: Claude Code recommended, Codex, OpenCode; `ENGINE=`
without a terminal, default `claude-code`; a re-run keeps the configured `engine`). Claude Code is installed in every
case (the reference engine, the voice mode uses it). Another engine: step "Engine (<id>)" = `maxxing engines install
<id>` then `maxxing engines use <id> --before-sign-in`; the web onboarding's "Connect" step shows that engine's panel
and Settings -> Providers.

## 8. Bumping a pinned version

Engines move fast (OpenCode: ~15 releases a month, renamed tools and permissions; Codex: weekly). For each bump: read
the release notes, run a real turn (text, a tool, a resume, an interrupt) with `MAXXING_STATE=/tmp/…`, compare its
JSON with the fake's shapes, update the fake and the translation if a tool or a field was renamed, run
`tests/test_engines.py`, then move `PIN`.

## 9. Engines today

| Engine | Adapter | Status | Notes |
|---|---|---|---|
| Claude Code | none (native) | ready | the reference; Claude plan or Anthropic key; `openrouter/...` models through OpenRouter's Anthropic API (own thread `claude-code@openrouter`) |
| OpenCode | `engines/opencode.py` | preview | `opencode run --standalone --format json` per message (message on stdin), XDG folders under `<state>/engines/opencode/home`, thread map `threads.json`; any `provider/model` with its provider's key selected; permissions v2 `[{action, resource, effect}]` (last rule wins) carry the path deny rules and an agent's forbidden tools; budget `--max-budget-usd` enforced (interrupt, `error_max_budget_usd`); Harness's sandbox (6.1); no approvals, no Add to plan, no side question, no plan mode |
| Codex | `engines/codex.py` | preview | below |
| Gemini CLI | – | not planned | Google moved consumer accounts to another CLI (June 2026); Gemini models are reachable through OpenCode with a key |

### 9.1 Codex

- **Program**: `@openai/codex` `PIN` 0.172.0, this platform's npm package only (`--ignore-scripts`) under
  `<state>/engines/codex/npm`; binary `node_modules/@openai/codex-<plat>/vendor/<rust triple>/bin/codex`
  (`MAXXING_CODEX_BIN` in tests).
- **Per message**: `codex exec -C <cwd> --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
  [-c ...] [-m model] [resume <thread>] -`, the message on stdin; `--ephemeral` for a one-shot call. Harness's thread
  id -> Codex's `thread_id` in `<state>/engines/codex/threads.json`.
- **Events** (`exec --json`) -> protocol: `thread.started` (thread id), `item.completed` `agent_message` -> text,
  `reasoning` -> thinking, `command_execution` -> `Bash` + result (exit code), `file_change` -> one `Write` (add) /
  `Edit` per file, `mcp_tool_call` -> `mcp__<server>__<tool>`, `web_search` -> `WebSearch`, `todo_list` ->
  `TodoWrite`, `error` items ignored (notices); `turn.completed` usage (cached / reasoning tokens added);
  `turn.failed` -> `API Error (codex): ...` + `result` `is_error`. Cost estimated (6.5).
- **Config by `-c`**: `developer_instructions` (folder `CLAUDE.md` + imports + appended prompt + skills catalogue +
  MCP note), `mcp_servers.<name>` (6.4, secrets in the environment), `web_search="disabled"` (web forbidden), `model_reasoning_effort`, `check_for_update_on_startup=false`,
  `features.memories=false`, the OpenRouter `model_providers` entry for `openrouter/...`.
- **Sign-in**: `CODEX_HOME=<state>/engines/codex/codex-home` (never `~/.codex`). ChatGPT plan: `codex login
  --device-auth` (`POST/GET /api/engines/codex/login`: the URL and the code to enter, then `auth.json`); else the
  OpenAI key selected (`OPENAI_API_KEY` -> `CODEX_API_KEY`); or an `openrouter/...` model with the OpenRouter key.
- **Steer**: SIGINT to the running exec, the next message resumes the thread.
- **Limits** (matrix): no approvals, no plan mode, no Add to plan, no side question; sandbox and an agent's forbidden
  writing / web / MCP servers by Harness's sandbox (6.1-6.2), finer tool rules refused (`tool_rules: false`); no
  images.
