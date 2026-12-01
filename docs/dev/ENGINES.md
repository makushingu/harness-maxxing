# Engines - a gateway, one driver per coding agent

An **engine** is the coding agent CLI that runs Harness's turns. **One engine is active for the whole of Harness**
(config `engine`, Settings -> Engine, `maxxing engines use <id>`): every session (archived ones too), agent, Jarvis,
cron, Telegram message and short internal call runs on it. There is no per-session engine and no hidden fallback:
what the active engine cannot do is greyed in the UI and **refused by the server with the reason**, never run on
another engine behind the user's back. Claude Code is the default. This page is for whoever adds or maintains an
engine or a provider: the contract, the matrix, threads and catch-up, providers, the walls, the tests.

## The rule

**Outside `server/maxxing/engines/` and `web/src/engines/`, no code names an engine or knows its CLI, its files, its
tool names or its prices.** Harness has its own words for a turn, for what a turn may do and for what an engine says;
each engine has a **driver** that translates them. Claude Code is a driver like the others, and no engine imitates
another one.

- Whatever an engine cannot do is **declared** (its `CAPS`, section 3), **refused with a reason**
  (`engines.unsupported`, section 3.2) or **said in a note** (`engines.limits`; a module's `NOTE` is shown in its
  panel), never silently ignored.
- A ratchet enforces the rule: `server/tests/test_engine_boundary.py` counts, file by file, the places outside the two
  folders that still know an engine (`tests/engine_boundary.json`, section 11). A file may only know **less** than its
  count: a new leak, or a new file in the list, fails the test. After a cleanup, lower the counts with
  `cd server && uv run python tests/test_engine_boundary.py --write` and commit the list. It only shrinks.
- The same file has `test_no_capability_is_a_silent_promise`: every key of `CAPS` is either enforced by the server
  (`CAP_ENFORCED`) or a row of the matrix shown to the user (`CAP_SHOWN`), and the UI shows every `CAP_SHOWN` key.
- In the interface the only place that names an engine is `web/src/engines/index.tsx` (`ENGINE_UI`: optional cards
  of an engine's own; an engine without an entry gets the generic panel of Settings -> Engine).

Code: `server/maxxing/engines/`

| File | What it is |
|---|---|
| `contract.py` | the contract: events, `TurnSpec`, `Policy`, commands, the driver interface `Engine` (section 2) |
| `rules.py` | tool rules in Harness's words (`shell(git push:*)`, `edit(/srv/**)`) |
| `__init__.py` | the registry: it finds the engines (`registry`, `problems`, `reload`), holds their matrix (`CAPS`, `CAP_KEYS`) and the common calls: `active`, `driver`, `unsupported`, `limits`, `quick`, `mcp_store`, `legacy` |
| `__main__.py` | `python -m maxxing.engines <id>`: the helper of any engine, shipped or dropped in the workspace |
| `claude_code.py` | Claude Code's driver: it translates in the runner's process (+ `claude_costfix.py`, `claude_tokenreport.py`: its old journals, its transcripts; `claude_doctor.py`: its checks) |
| `claude_mcp.py`, `claude_mcp_auto.py` | the MCP store, kept by Claude Code (section 6.4) |
| `helper.py` | the shared half of the engines driven by a helper program, and their driver base `HelperEngine` |
| `opencode.py`, `codex.py` | OpenCode's and Codex's drivers and helper programs |
| `sandbox.py` | Harness's walls around an engine that has none good enough (section 6.1) |
| `mcp_bridge.py`, `skills.py` | the MCP servers and the skills given to a helper engine |

Around it: `providers.py` (who the models are paid to), `api/engines.py`, `api/providers.py`, `cmd_engines.py`;
the runner `sessions/runner.py` (`spec_of`, `attempt`, `_event`, `_switch_thread`, `history_text`); the journal
readers `sessions/journal.py` and `sessions/normalize.py`; the policies `agent_guard.py`; UI
`web/src/features/engines/` (Settings -> Engine, Settings -> Providers) and `web/src/engines/`. HTTP contract: API.md,
"Engines", "Providers" and the **Event** block. User docs: `docs/user/40-engines.md` and one page per engine
(`41-engine-claude-code.md`, `42-engine-codex.md`, `43-engine-opencode.md`). A starting point for a new engine:
`docs/dev/engine-template/`.

**An engine = four things, the same for every engine:**

| Part | Where | Claude Code | OpenCode | Codex |
|---|---|---|---|---|
| a row of the matrix, declared by its own module (no list to edit) | `CAPS` in `engines/<id>.py` | `claude-code` | `opencode` | `codex` |
| a driver (section 2.5) | `class Driver` in the same module | translates in the runner | helper program | helper program |
| a panel in Settings -> Engine | the generic panel of `EnginesSettings.tsx` (same blocks for all); `ENGINE_UI` only for cards of its own | sign-in + its settings | install, models | install, ChatGPT sign-in, models |
| a fake CLI + the conformance suite | `tests/fake_<id>.py`, `tests/test_engine_conformance.py` | `fake_claude.py` | `fake_opencode.py` | `fake_codex.py` |

Three notions are kept apart: the **engine** (the agent that works), the **provider** (who the model is paid to: a
subscription the engine signs in to, or an API key of the vault, section 4) and the **model** (a bare id of the
engine's own provider, or `provider/model`).

## 1. The idea: Harness speaks its own language, a driver translates

```
                 TurnSpec + Policy                       its own command line, config, stdin
 Harness  ────────────────────────────▶   driver   ────────────────────────────────────────▶  the engine's CLI
 (runner, journal,  commands (message,   (engines/<id>.py)        its own output
  UI, Telegram,     interrupt, answer)                    ◀────────────────────────────────────
  agents, costs) ◀────────────────────────
                 Harness events (v2)
```

- The turn runner (`sessions/runner.py`) starts **one process per turn** (kept for the next messages while it can).
  It describes the turn in a `TurnSpec` and what the turn may do in a `Policy`, asks the driver for the process
  (`Engine.launch`), writes Harness commands to it (`Engine.encode_*`) and reads **Harness events** from it
  (`Engine.stream().feed(line)`).
- Those events are what a session's journal stores (`<state>/sessions/<id>.log`), what the API serves and what the
  UI draws. Costs, tokens, the Changes view, Telegram, Jarvis and the search read events, never an engine's output.
- A driver may translate **in the runner's process** (Claude Code: `claude -p` is started directly, its lines are
  translated as they come) or be a **helper program** that drives the CLI and already prints Harness events
  (OpenCode, Codex: `python -m maxxing.engines.<id>`, built on `helper.py`). The runner does not know which.

`engines.active(cfg)` is the only place the engine of a turn comes from (an unknown or `planned` id in the config =
Claude Code, the one then shown as active). `engines.driver(id)` gives its driver. Switching (`api/engines.switch`)
checks the engine is `ready` (installed, signed in or its model's provider key selected), else `409 not_ready`; the
installer may set it before the sign-in (`maxxing engines use <id> --before-sign-in`, never without its program).

## 2. The contract (`engines/contract.py`)

Five things, all Harness's. The file is the source of truth (its docstrings are kept exact); this section explains.

### 2.1 Events: what an engine says

One JSON object per line, built with `contract.ev(type, ...)`, `contract.tool_use(...)`, `contract.result(...)`,
checked by `contract.check(event)` ("" = valid; an invalid line is dropped, never stored). A journal line of an
event carries `"v": 2` and `at`.

| Event | Fields | Notes |
|---|---|---|
| `init` | `model`, `cwd`, `engine`, `same?` | a turn starts; `same` (set by the runner): in a process that already ran one, its background tasks still run |
| `assistant` | `text`, `error?` | markdown; `error` = the API refused the call (a short code) |
| `thinking` | `text` | |
| `tool_use` | `id`, `name`, `kind`, `input`, `summary`, `server?`, `paths?`, `input_lines?` | `name` = the engine's own tool name (a label); `kind` = what it does (below); `server` = the MCP server (kind `mcp`); `paths` = files written (kinds `write`, `edit`: the Changes view) |
| `tool_result` | `tool_use_id`, `text`, `is_error` | `text` clipped at 20 000 characters (`contract.clip_text`) |
| `task` | `id`, `state?`, `kind?`, `background?`, `description?`, ... | background work (a command, a sub-agent), partial updates merged on `id` |
| `note` | `text`, `level` | something the engine tells the reader (a retry, its own compaction) |
| `usage` | `model`, `input`, `output`, `cache_read`, `cache_write`, `id?` | one call to the model; stored, not served; gives the context size (`contract.context_of`) and prices a turn that died |
| `result` | `ok`, `stop_reason`, `cost_usd` or `thread_cost_total`, `cost_kind`, `usage`, `model`, `duration_ms`, `context_window?`, `final_text?`, `errors?`, `auto?`, `windows?`, `expires_at?` | the turn ends; exactly one per turn |

Transient events are read by the runner and never stored: `limits {info}` (the plan's quotas, handed back to the
driver: `record_limits`), `tasks {running: [id]}` (the whole set of background tasks still alive), `ask {id, tool,
kind, input, tool_use_id?}` (the engine asks before a tool: the runner answers with `encode_answer`), and any event
with `sub: true` (said inside a sub-agent: only its `tool_use` and `usage` are kept in the journal, never served).
A key starting with `_` is for the runner only and is not stored.

- **`kind`** (`contract.TOOL_KINDS`): `shell, read, write, edit, search, fetch, web_search, mcp, subagent, todo,
  skill, plan, ask_user, other`. The UI draws a tool call by its kind and shows the engine's `name` as the label;
  rules and approvals reason by kind. A tool that fits nothing is `other`.
- **`input`** (`contract.INPUT_FIELDS`): for the kinds listed there the driver gives Harness's field names whatever
  its engine calls them (`command`; `file_path`; `content`; `old_string` / `new_string` or `edits`; `pattern`,
  `path`; `url`; `query`; `todos`; `skill`...). Other fields, and other kinds, pass as the engine gives them.
- **`result`**: `stop_reason` is `done | error | interrupted | budget | auth | rate_limit | resume_lost`.
  Cost: give `cost_usd` (this turn's dollars), or `thread_cost_total` when the engine only knows the thread's
  running total (Claude Code: the runner takes the difference, `store.turn_cost`), with `cost_kind` `reported`
  (the engine said dollars), `estimated` (computed from tokens at list prices) or `none`. `auto: true` marks the
  end of a turn the engine started by itself (a background task ended), not the answer to the last message.
  `windows {model: tokens}` feeds the known context windows. The runner adds `context_tokens` before storing.
- The runner follows the engine's turns and background tasks on these events only (`_Proc.track`: `init`, `result`,
  `task`, `tasks`) and reads what the meta keeps of a turn from them (`Runner._observe`).

Old journals (written before the contract) hold Claude Code's raw lines: `claude_code.legacy_events` translates them
line by line, so `sessions/normalize.py` (the API) and `sessions/journal.py` (figures: `journal.events`,
`journal.read`, `journal.last`) give the same events for both. **Nothing else may parse a journal.** A journal line
whose `v` is above `contract.VERSION` was written by a later version of Harness: `contract.newer(ev)` says so and it
is never read as something else (a rollback to an older version). What an engine printed is kept apart for a few days
(`<state>/engine-raw/<sid>.log`, `Stream.raw`, config `engine_raw_log_days`): debugging only.

### 2.2 `TurnSpec`: what Harness asks

Built by `Runner.turn` (`spec_of`). No field holds a flag of any CLI.

| Field | Meaning |
|---|---|
| `session`, `cwd`, `path` | Harness's session id, the working folder, the session's folder in the workspace |
| `thread`, `fresh` | the engine's thread in this session; start it, or go on in it |
| `model`, `effort` | "" = the engine's default; `provider/model` when through a provider; effort only if `CAPS` lists it |
| `mode` | `bypass`, `acceptEdits`, `default`, `plan` (Harness's `sandbox` and `ask` modes are `acceptEdits` / `default` plus a walled policy / the approval tool: `spawn.engine_mode`) |
| `system` | instructions added to the engine's own (Harness's notes, the memory of the levels above) |
| `subagents` | `{name: {description, prompt, tools?, model?}}`: the topic's agents callable from the turn |
| `mcp_configs`, `mcp_strict` | files (0600) of the turn's MCP servers in the `{"mcpServers": {...}}` form, read with `contract.mcp_servers(spec)`; strict = only those |
| `approval_tool` | the MCP tool the engine calls before a tool that is not pre-allowed ("" = the turn does not ask) |
| `tools_free`, `tools_off` | tool rules that never ask in this turn; tool rules the model is not given at all |
| `budget_usd`, `add_dirs`, `compact_window` | the turn stops past it; folders besides `cwd`; tokens after which the engine may compact inside the turn |
| `stream` | the process stays open for more commands (steer, inject) |
| `ephemeral`, `instructions`, `only_kinds` | a short internal call (`Engine.quick`): nothing saved, its own instructions, only these kinds of tools |
| `policy` | what the turn may do (2.3) |
| `env`, `keys`, `agent` | what Harness adds to the environment; the only vault keys the turn sees; an agent's turn |

`Engine.launch(spec)` returns a `LaunchPlan`: `argv`, `env`, `cwd`, and `first` (a line written to stdin before
the first message: a helper's `start` command).

### 2.3 `Policy`: what a turn may do

Made by Harness, never by an engine: `spawn.base_policy` (what every turn is refused: folder settings, "Protect the
secrets"), `agent_guard.policy` / `chat_policy` (an agent), `agent_guard.topic_policy` (a topic in mode Sandbox),
merged with `Policy.merged`.

| Field | Meaning |
|---|---|
| `deny`, `allow` | tool rules never allowed (whatever the mode); tool rules that pass without asking |
| `guard` | the agent whose own rules (`agent.json` `rules`) are checked before each tool call |
| `walled` | the turn's commands run inside walls; the fields below are their shape |
| `write`, `read_only` | folders written to; inside them, never written |
| `hidden`, `read` | never read (secrets, the home folder); inside them, read all the same (tools, runtimes) |
| `network` | `None` = any site; a list = only these hosts |
| `retry_outside`, `auto_shell` | what cannot work inside is tried again outside after asking the owner; a command inside the walls is not asked |
| `outside` | commands that always run outside the walls (`maxxing`) |

**Tool rules** (`engines/rules.py`) are strings: `kind`, `kind(pattern)` (`shell(git push:*)`, `edit(/srv/site/**)`,
`read(/home/me/.ssh/**)`, `fetch(domain:example.com)`, `mcp(github)`, `mcp(github/create_issue)`), or a **native**
rule in an engine's own words (`Bash(npm test:*)`, `mcp__github__create_issue`), given as it is to the engine that
has such a tool and counted by the kind of that tool elsewhere (`rules.parse`). Harness writes neutral rules;
what users stored before (an agent's tool lists, a topic's "Always allow" list, config `claude_deny`) are native
rules and stay valid, no file is migrated.

Each driver declares how it applies a policy: `Engine.enforces()` -> `{key: how}` for `contract.ENFORCE_KEYS`
(`walled, hidden, read_only, network, deny, allow, guard, budget`), `how` being `native` (the engine's own means:
Claude Code's settings, sandbox and hook, `claude_code.policy_settings`), `walls` (Harness encloses the engine:
`sandbox.walls_of(spec)`, section 6.1), `helper` (the helper program does it: the budget) or `none`. A rule nobody
enforces must be **refused up front** by `engines.unsupported` (the turn does not start, with the reason) unless it
grants nothing. The conformance suite checks the declaration.

### 2.4 Commands: what Harness says while a turn runs

| Command | Driver method | Native form (helpers) |
|---|---|---|
| a user message | `encode_message(text)` | `{"cmd":"message","text"}` |
| stop the running step, keep the process (Steer) | `encode_interrupt()` (None: the runner kills the turn instead) | `{"cmd":"interrupt"}` |
| the answer to an `ask` event | `encode_answer(ask, allow, message)` | `{"cmd":"answer","id","allow","message","input?"}` |
| Stop | SIGTERM to the process group, SIGKILL 5 s later | the helper stops the turn, keeps the thread, exits 143 |

The first line of a helper's input is the `start` command: `{"cmd":"start","protocol":2,"spec":{...}}`
(`contract.cmd_start`). The helper compares `protocol` with its own `contract.VERSION` and, when they differ, prints
`harness: this helper speaks protocol N, Harness sent M` on stderr and exits 2: a module and a Harness that are not
the same version are said, never guessed.

A message written while a turn runs is an inject ("Add to plan", `CAPS` `inject`); written after an interrupt it is
a steer. Closing stdin ends the process once its turn is over.

### 2.5 The driver: `contract.Engine`

One subclass per engine, `class Driver` in the engine's module, reached with `engines.driver(id)`. The defaults of
`Engine` suit a helper-based engine (`helper.HelperEngine` fills in more); every method carries its contract in its
docstring.

| Method | What it does |
|---|---|
| `launch(spec)` | the process that runs the turn (and the next messages of the session): a `LaunchPlan` |
| `stream()` | a `Stream`: `feed(line)` turns one output line into Harness events, `raw(line)` says what the raw log keeps |
| `encode_message(text)`, `encode_interrupt()`, `encode_answer(ask, allow, message)` | the commands of 2.4 in the engine's form (`encode_interrupt` None: the runner kills the turn) |
| `quick(prompt, ...)` | a short internal call (the default runs an ephemeral turn through `launch`: free for a helper engine) |
| `converse(system, model, cwd)` | a `Conversation`: a process kept to answer short messages in a row, no tools, no saved thread (the voice mode, `CAPS` `voice`); it fails with `ConversationError` (`stopped`, `failed`, `timeout`); the default drives the engine through its own `launch` and `stream` |
| `fork_ask(thread, question, ...)` | the side question on a copy of the thread (`CAPS` `aside` only) |
| `enforces()` | how each rule of a `Policy` is applied (2.3) |
| `unenforceable(tools_off, deny)` | the forbidden-tool rules this engine cannot apply as written: the turn is refused naming them |
| `mcp_tools(server)` | how the model sees the tools of an MCP server, for the notes added to its instructions (Claude Code: `mcp__x__*`) |
| `new_thread(session)`, `release_thread`, `move_thread`, `copy_thread`, `loads_upper_memory(cwd)` | threads: a new id; free what a killed process left; follow a session that moved folder; follow an agent run that becomes a session; does the engine itself read the `memory.md` imported by the CLAUDE.md files above `cwd` |
| `start_failure(rc, stderr, errors)` | why a process ended before its first event: `thread_lost`, `thread_exists` or "" |
| `hold(note)` | a file descriptor kept while a process runs (a shared lock against an update of the CLI) |
| `auth_error(text)`, `record_auth(ok, error, expires_at)`, `record_limits(info)` | sign-in failures and the `limits` event of the engine |
| `account()` | can the engine reach its models now: `{ok, method, error, detail, ends, fix}` (health alert, `maxxing status`, `maxxing doctor`) |
| `doctor(live, fetch)` | the checks of `maxxing doctor` when this engine is active: `[{id, level, title, detail, fix}]` |
| `failure_kind(text, error)` | why a turn failed when it is worth retrying (scheduled jobs, agents): `limit`, `transient` or None; `TRANSIENT_ERROR` is the default pattern |
| `limit_reset(text, now)` | when a usage limit that stopped a turn resets (epoch seconds), None when unknown |
| `estimate_cost(model, usage)` | the dollars of tokens at the engine's list prices, for a turn that died without a reported cost (0.0: no price list) |
| `stopped_cost_saved(rc)` | True when a turn stopped with this exit code has its cost in the thread's next reported total |
| attribute `plain_prompt` | the CLI can read the prompt as plain text when the process does not stay open |

Next to the driver, the engine's **module** says who it is and what it needs (section 5.3): its `CAPS` and the names
that the registry, the settings page, the providers and the health checks read by name.

## 3. The capability matrix

`CAPS` in an engine's module says what Harness does **today** with that engine (not what the CLI might do one day).
`engines.CAPS` is the registry's view of all of them; it is served by `GET /api/engines`, printed by `maxxing engines
list` and shown in Settings -> Engine. **Claude Code has its row like the others and goes through the same code**
(`active`, `caps`, `model_fits`, `quick`): only its values differ. A `planned` engine is not selectable; its values are
the target of its helper (greyed).

**Rule: code never asks "is it Claude Code?", it asks the matrix** (what still does is counted and may only shrink,
section 11). Every key of `engines.CAP_KEYS` is required: a module whose `CAPS` lack one is not loaded (`problems()`).
A key is either **enforced** (the server refuses or says what the engine cannot do, at the place named in
`engines.CAP_ENFORCED`) or **shown** (`engines.CAP_SHOWN`: a row of the matrix of Settings -> Engine, read by the user
before choosing an engine). Keep this table true: a key nobody reads is a promise.

| Key | Claude Code | OpenCode | Codex | Enforced (where) or shown |
|---|---|---|---|---|
| `label`, `vendor` | Claude Code, Anthropic | OpenCode, open source (MIT) | Codex, OpenAI | shown |
| `status` | ready | preview | preview | enforced: `active()`; `planned` is never active, `409 not_ready` |
| `auth` | subscription, api_key | api_key | subscription, api_key | shown |
| `resume` | yes | yes | yes | shown |
| `steer` | yes | yes | yes | enforced: `runner_caps` (no steer: a steer stops the turn) |
| `inject` | yes | no | no | enforced: `runner_caps` ("Add to plan" greyed) |
| `aside` | yes | no | no | enforced: `sessions/aside.py` (`409 engine_unsupported`, button greyed) |
| `plan_mode` | yes | no | no | enforced: `unsupported` (a plan-mode turn is refused) |
| `approvals` | yes | no | no | enforced: `unsupported` (mode Ask, an agent's approvals) |
| `modes` | bypass, acceptEdits, default, plan, sandbox, ask | bypass, sandbox | bypass, sandbox | enforced: `unsupported` (a mode not listed is refused, except acceptEdits / default of a sandboxed turn on a `harness` sandbox: the walls stand in) |
| `sandbox` | native | harness | harness | enforced: `unsupported` (`none`: refused, walls are never dropped); `native` = the engine's own, fed by Harness; `harness` = the helper runs the engine in Harness's sandbox (section 6) |
| `memory` | native | injected | injected | shown: the engine reads CLAUDE.md itself, or its helper gives it (the levels above go with the turn unless `Engine.loads_upper_memory`) |
| `skills` | yes | yes | yes | shown (helper engines get the list, 6.3) |
| `mcp` | yes | yes | yes | enforced: `limits` (a note when the engine takes no MCP server: Harness Browser, devices, Settings -> MCP) |
| `cost` | reported | reported | estimated | enforced: `unsupported` (a budget is refused when it is `none`); `reported` = dollars said by the engine, `estimated` = priced from tokens (6.5), `tokens` / `none` = no dollars |
| `quotas` | yes | no | no | shown (the plan's 5-hour / weekly usage in the sidebar; else the provider's credits, or nothing) |
| `effort` | low, medium, high, xhigh, max | none | low, medium, high, xhigh | enforced: `api/engines` (only these levels are offered) and the runner (a level not listed is dropped) |
| `models` | default | provider | default | enforced: `model_fits`, `thread_key`, `providers.cli_model` (a model of another engine is never passed: the engine's default runs) |
| `via` | openrouter | none | openrouter | enforced: `model_fits` (the providers a model may go through) |
| `images` | yes | no | no | enforced: `limits` (a note: pictures are given as files) |
| `thinking` | yes | yes | yes | shown |
| `agents` | yes | yes | yes | enforced: `unsupported` (the agent's turn is refused with the reason) |
| `subagents` | yes | no | no | enforced: `limits` (a note: the topic's agents are not offered) |
| `ask_user` | yes | yes | no | shown |
| `oneshot` | yes | yes | yes | enforced: `quick` (an error naming Settings -> Engine) |
| `voice` | yes | yes | yes | enforced: `voicecall` (refused with the reason; the voice mode's talker is the active engine's `converse`, 2.5) |

What the values mean for the code that reads them:

- `unsupported(engine, plan=, mode=, agent=, approvals=, sandbox=, tools=, guard=, budget=)` refuses, in this order: a
  tool rule Harness cannot read, a budget on an engine with `cost: none`, plan mode, agents, approvals, the sandbox,
  the forbidden tools its driver's `unenforceable` returns, an agent's own rules when `enforces()["guard"]` is `none`,
  a permission mode not in `modes`.
- `limits(engine, images=, subagents=, mcp=)` returns the notes for what a turn asks and the engine does less well
  than the user may think (the turn still runs); the session shows them.
- `memory` and `skills` refuse nothing: where an engine lacks native support, its helper injects the files (section
  10). `auth`, `resume`, `thinking`, `quotas` and `ask_user` are only told to the user.

A new capability: add it to every engine (honest value), to `CAP_KEYS` and to `CAP_ENFORCED` or `CAP_SHOWN`, to the
table above, to API.md, to the matrix of the user docs and to the UI (`ROWS` of `EnginesSettings.tsx`, `engines.cap.*`
texts), and grey what it lacks from the active engine's caps (`useActiveEngine`), never with a test on the engine's id.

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
A resume that fails before any event (`Engine.start_failure` -> `thread_lost`: a helper prints the marker `harness:
thread lost` on stderr and exits 1; Claude Code's driver reads "No conversation found" in its output) starts a new
thread with the whole history the same way. A helper says it also when the engine itself lost the thread (Codex:
`Turn.LOST`, `no rollout found for thread id`; OpenCode: `thread_alive`, its session gone from its database, checked
before `opencode run -s`, which would silently start an empty one); the map entry is dropped. The opposite case
(`thread_exists`: a new thread whose id already exists, created by an earlier turn killed before Harness recorded
it) goes on in that thread. `thread_cost` (the running total of a thread) is only kept for Claude Code, the one
engine that reports a thread's total (`thread_cost_total`); the others report each turn's cost. A thread lost between two
messages of the same process fails that turn; the next message starts a process that finds no thread and catches up.

### 3.2 Refusals, never a hidden fallback

Before starting the process the runner calls `engines.unsupported(engine, plan=, mode=, agent=, approvals=, sandbox=,
tools=, guard=)` (`tools` = `(the agent's tools_off, the policy's deny rules)`; `guard` = the policy has an agent
whose own rules are checked before each tool call, refused when the driver's `enforces()["guard"]` is `none`) and
`providers.missing_for(cfg, engine, model)`. A reason = the turn is not run: the session gets the
error note `ENGINE_REFUSED` ("<engine> cannot do <why>, and Harness never runs it on another engine...") or "The
model M cannot be reached: no key selected for <provider>", and the attempt is recorded failed. The UI greys the same
things from the active engine's caps; `GET /api/engines/{id}/impact` counts what a switch would refuse (sessions in
plan mode, agents, sandboxed / approval agents, permission modes in use) for the confirmation dialog.

### 3.3 Internal one-shot calls: `engines.quick`

Titles, summaries, Team, commit messages, the guide, memory review, feedback call `engines.quick(prompt, system=,
model=, small=, timeout=, cwd=, tools=, add_dirs=, append_system=, guarded=, env_extra=)` -> `{ok, text, cost,
duration_ms, error, engine, model}`: the active engine, its
small model by default (a Claude alias given to another engine becomes its small / default model,
`resolve_model`), the provider env. `tests/test_engines.py::test_nothing_calls_claude_code_behind_the_active_engine`
fails when a new file calls `claude_bin()` itself; the allowed list is Claude Code's own account pages (`api/claude.py`,
the sign-in test, and `cmd_core.py`, its doctor checks). `tools` are kinds (`contract.TOOL_KINDS`): `()` none, `None`
the engine's usual
set; `guarded` runs under `spawn.base_policy` (the secrets stay unread).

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
`via` and handle it in `engine_env` (Claude Code: an Anthropic-compatible URL) or the helper (Codex: an
OpenAI Responses-compatible `model_providers` entry); a `quota` reader in `providers.py` if it has one; tests in
`test_engines.py`. Nothing else changes: Settings -> Providers and the model lists read the registry.

## 5. Adding another engine

### Your first engine in 10 minutes

1. **Copy a template** into your workspace, the whole folder: `cp -r docs/dev/engine-template <workspace>/engines/acme`
   (the engine of a CLI you drive) or `docs/dev/engine-template-api` (a loop of your own, section "Two kinds of
   engines" below). `<workspace>` is `/root/maxxing` by default; the file inside stays named `engine.py`.
2. **Change four or five things** in `engine.py`: the id and label (`ID`, `LABEL`), the environment variable and the
   program of `binary()`, the command line of one message (`Turn.argv`), what its output lines mean (`Turn.on`, with
   the map `TOOLS` of its tool names to Harness's kinds), and the error text of a lost thread (`Turn.LOST`). Keep
   `CAPS` low (section 3) and raise a value only when the test below passes with it.
3. **Describe a fake in `conformance.json`** next to it (the template's file is the model: the fake CLI or model, the
   prompt words that make it use a tool, run a shell command, be slow, fail, forget a thread).
4. **Test it**, one command, nothing of yours is touched (the scenarios run in a temporary state and workspace):

   ```
   maxxing engines test acme            # an id of <workspace>/engines, or a folder, or its conformance.json
   ```

   It prints one line per scenario (`ok`, `n/a` with the reason, or `FAIL` with what was seen) and exits 1 on a
   failure. In the repository, `MAXXING_ENGINE_CONFORMANCE=<folder>[:<folder>]` adds engines to
   `uv run pytest tests/test_engine_conformance.py`.
5. **Restart Harness** and select it in Settings -> Engine (`maxxing engines use acme`). `maxxing doctor` names
   an engine that does not load, with the reason.

### Two kinds of engines

| | A CLI you drive | A loop of your own |
|---|---|---|
| What it is | a vendor's agent CLI (one process per message, JSON lines out) | a program you write that calls a model API itself: no CLI |
| Template | `docs/dev/engine-template/` (`engine.py`, `fake_acme.py`) | `docs/dev/engine-template-api/` (`engine.py`, `loop.py`, `fake_model.py`) |
| What you write | `Turn.argv` and `Turn.on` | the same two, plus the loop (history, tools, interrupt, prices) |
| Tools, MCP, approvals | the CLI's | yours: the template has three tools; no MCP client unless you write one |

Both are the same to Harness: `helper.py` starts the program inside Harness's walls, one run per message, and reads
its JSON lines. The second template's README lists what a loop must do itself and what it gets for free.

A step-by-step guide for a contributor, or an owner of a Harness installation, who plugs in a new coding agent CLI
(call it `acme`). Read section 2 (the contract) and section 3 (the matrix) first. `opencode.py` (any provider, an API
key) and `codex.py` (a subscription with its own sign-in) are the two complete examples of the helper style;
`claude_code.py` is the example of a driver that translates in the runner's process. **`docs/dev/engine-template/`**
is a working starting point (`engine.py` + the example CLI `fake_acme.py` + a README): copy it; **`engine-template-api/`**
is the one for an engine with no CLI, a loop of your own calling a model API.

**There is no list of engines to edit.** The registry (`engines.registry()`) finds every engine by itself, and an
engine is one module that declares everything Harness needs from it (`ID`, `LABEL`, `CAPS`, `Driver`, section 5.3):

- **in a Harness installation**, without touching its code: `<workspace>/engines/<id>/engine.py` (the workspace
  folder is `config.workspace()`; the file name is always `engine.py`);
- **in the product** (a pull request): `server/maxxing/engines/<id>.py` and its id in `engines.SHIPPED`, which only
  sets the order of the shipped ones in the UI.

`engines.problems()` names, with the reason, every module or folder that failed to load or is not an engine (a missing
name, a `CAPS` key missing, a bad `ID`, an id already taken, an import error, a `PROTOCOL` that is not this Harness's
`contract.VERSION`). `maxxing doctor` prints each as a warning, and `GET /api/engines` returns them in `problems`;
a broken engine never disappears in silence and never stops the others from loading. After dropping a file in the
workspace, restart the server (or call `engines.reload()` in a test).

**What you never do**: print or parse another engine's format, add `if engine == "acme"` outside `engines/`, put a
flag of your CLI in a `TurnSpec`, or let a rule you cannot enforce pass silently.

### 5.1 Choose the driver's style

| Style | When | You write |
|---|---|---|
| **helper program** (recommended) | the CLI runs one message per process, or needs walls, a thread map, a budget, its own config files | a module built on `helper.py`: `setup`, a `Turn` (`argv`, `on`), `class Driver(helper.HelperEngine)` |
| **in-process translator** | the CLI is already a long-lived process with a JSON protocol on stdin / stdout, its own sandbox, rules and resume | a `contract.Engine` subclass: `launch`, a `Stream`, the `encode_*` methods, `enforces` |

The rest of this section follows the helper style; for the other one, every method of `contract.Engine` carries its
own contract in its docstring and `claude_code.Driver` implements them all.

### 5.2 The helper protocol

The runner starts `python -m maxxing.engines acme` (`engines.command(id)`: `engines/__main__.py` finds the module,
shipped or dropped in the workspace) and never passes a flag.

```
stdin   {"cmd":"start","protocol":2,"spec":{...}}       first line, once (contract.cmd_start; protocol =
contract.VERSION)
        {"cmd":"message","text":"..."}                 one message = one turn of the CLI
        {"cmd":"interrupt"}                            stop the running step, keep the process and the thread
        {"cmd":"answer","id":"...","allow":true}       the answer to an `ask` event
        (end of input)                                 finish the running turn, then exit
stdout  Harness events, one JSON line each (section 2.1)
stderr  what the CLI said; before any event, a marker line and a non-zero exit code:
        "harness: thread lost"     the thread to go on with is gone  -> the runner starts a new one with the history
        "harness: thread exists"   the new thread already exists     -> the runner goes on in it
SIGTERM stop the running turn (its thread kept), exit 143
```

A turn, as the runner reads it:

```json
{"type":"init","model":"m-1","cwd":"/ws/acme/blog","engine":"acme"}
{"type":"thinking","text":"..."}
{"type":"tool_use","id":"t1","name":"exec","kind":"shell","input":{"command":"ls"},"summary":"ls"}
{"type":"tool_result","tool_use_id":"t1","text":"a.txt","is_error":false}
{"type":"usage","model":"m-1","input":400,"output":30,"cache_read":800,"cache_write":0}
{"type":"assistant","text":"final text"}
{"type":"result","ok":true,"stop_reason":"done","cost_usd":0.0025,"cost_kind":"reported",
 "usage":{"input":400,"output":30,"cache_read":800,"cache_write":0},"model":"m-1","duration_ms":5000,
 "context_window":272000,"final_text":"final text","errors":[]}
```

- `init` only once the CLI really printed something: before it, a lost thread is still a clean restart;
- one `usage` per call to the model (input not cached / cached / output, the reasoning counted once): the context
  gauge and Harness's auto-compaction read the last one;
- a tool may show running: its `tool_use` first, its `tool_result` later (same id), each sent once;
- `cost_usd` is **this turn's**; a provider error = an `assistant` event with `error` + a `result` with `ok: false`,
  `stop_reason: "error"` and `errors: [text]`; a notice the engine retries after is a `note`, not an error;
- exactly one `result` per message, whatever happened (interrupt: `stop_reason: "interrupted"`; budget: `"budget"`).

### 5.3 The engine module

Every engine module exposes the same names; `engines.module(id)` finds it, the API and the CLI never test an engine's
id. Stdlib only (the runner imports the drivers; a helper runs without the server's dependencies).

**What the registry requires** (`engines._check`): `ID` (lower-case letters, digits and dashes, 2 to 31 characters),
`LABEL`, `CAPS` (a dict with every key of `engines.CAP_KEYS`, section 3) and `Driver` (a subclass of
`contract.Engine`). `PROTOCOL` is optional; when set it must equal `contract.VERSION` (2), else the module is refused.
The same number is sent in the `start` command and checked by the helper (5.2).

**What a helper engine adds** (read by `helper.py`, `engines/__main__.py` and the settings page):

| Name | What |
|---|---|
| `PIN`, `ADAPTER_VERSION`, `WINDOW`, `COST_KIND`, `API_DOMAINS` | the version of the CLI tested; the helper's own version (`python -m maxxing.engines <id> --version` prints it); the context window when the engine does not say; `reported` / `estimated` / `none`; the hosts it needs from inside walls (its model API, its sign-in) |
| `class Driver(helper.HelperEngine)` | `id`, `label`, `enforces()` and `unenforceable()` when its own rules do better than the walls (OpenCode: `deny: native`) |
| `info(cfg, keys) -> dict` | its state for `GET /api/engines`: `installed` (version or `True`), `pinned`, `needs` (`install`, `signin`, `key`), extras (Codex: `signed_in`); `ready` = no `needs`; no network call |
| `home()`, `binary()`, `install() -> (ok, msg)`, `version()` | its folder `<state>/engines/<id>/`, its program (`MAXXING_<ID>_BIN` in tests), its pinned install (`helper.npm_install`; `maxxing engines install <id>` and the Install button call it), `helper.version_of(binary())` |
| `model_of(spec)` | the model of the turn: `spec.model` if it is one of its own, else its setting, else `DEFAULT_MODEL` |
| `setup(run) -> env` | once per process: its environment (its own folders, keys, MCP secrets) and its config files (instructions, MCP servers, rules) from `run.spec` |
| `Turn(helper.Turn)` | `argv(binary)` (one message), `on(event)` (one JSON event of the CLI -> Harness events with `helper.emit`), optionally `done()`, `STOP_SIGNAL`, `LOST` (what its stderr says for a thread that is gone) |
| `main(argv)` | `return helper.main(argv, sys.modules[__name__])`, plus `if __name__ == "__main__": sys.exit(main(sys.argv[1:]))` |
| `thread_alive(thread)`, `cleanup(run)` | optional: whether the engine still has a thread (when its CLI would start an empty one on an unknown id); what to remove when the process ends |
| `TOOL_RULES` | optional, default `True`; `False`: the engine has no rules of its own, the files of "Protect the secrets" are hidden by walls |
| `FORWARDED_ENV` | environment names the helper needs in the runner's unit (its `MAXXING_<ID>_BIN`...) (`engines.forwarded_env`) |

**What other parts of Harness read when the module has it** (all optional):

| Name | Read by | What |
|---|---|---|
| `PROVIDERS` | `providers.all_providers` | the ids of the key providers it accepts (`providers.KEY_PROVIDERS`: `openrouter`, `anthropic`, `openai`) |
| `SUBSCRIPTION` | `providers.all_providers` | `{id, label, quota, url}`: the subscription the engine signs in to itself (a row of Settings -> Providers) |
| `subscription_signed_in()` | `health` | whether that subscription is what pays its models (else a selected key does) |
| `CREDENTIAL_ENV` | `providers.credentials` | the sign-in variables of this engine: every other engine loses them |
| `DROPS_CREDENTIALS` | `providers.engine_env` | the variables this engine's environment loses (default: `providers.credentials()`; Claude Code: `()`) |
| `through_provider(provider, key, model)` | `providers.engine_env` | the environment that sends this engine through another provider's compatible API (`{}`: it has none) |
| `DEFAULT_MODEL` | `engines.settings_of` | its model when none is chosen |
| `models()` | `api/engines` | the models it lists (the chat's list, Settings -> Engine) |
| `FALLBACK_MODELS`, `REVIEW_MODELS` | Telegram, memory review | `(id, label)` pairs for Telegram's model menu when the list cannot be read; an alias -> the exact model a memory review was tuned on |
| `NOTE` | `api/engines` | its limits in its own words, shown in its panel when no translated text exists |
| `login_device()`, `login_error(output, rc, timed_out)`, `login_cancel(proc)` | `api/engines` | a sign-in by device code: the generic `POST / GET / DELETE /api/engines/<id>/login` works for any engine with `login_device` (the state says `login: "device"`) |
| `secret_paths(home)` | `engines.secret_paths` | what the engine keeps outside the state folder and no sandboxed agent may read: its sign-in, its transcripts |
| `mcp_store()` | `engines.mcp_store` | gives the module that keeps Harness's list of MCP servers (section 6.4); only Claude Code has one |

The settings of an engine are `engines.<id>.{model, small_model, favorites}` (`engines.settings_of` / `settings_changes`).

### 5.4 What `engines/helper.py` gives for free

- **The driver** (`HelperEngine`): `launch` (the helper's command, the start command, the turn's environment: the
  vault keys the turn may see and the **one** key selected for the provider of its model, never Claude Code's
  sign-in), `start_failure` (the two markers), `enforces` (walls for everything a `Policy` shapes, the helper for the
  budget), and from `contract.Engine`: the commands' native form, `quick` (short internal calls, as an ephemeral
  turn), `new_thread`.
- **The loop** (`helper.main`): the start command (`read_start` -> a `Run`: `spec`, `cwd`, `tid`, `model`, `box`,
  `servers`), "not installed" (an error result naming Settings -> Engine), the thread map (`Threads`: Harness's
  thread -> the engine's, locked, atomic; a new thread that exists and a thread that is gone answered with their
  marker), the stdin reader (messages queued, `interrupt`, end of input), one `Turn` per message with its `init` and
  its `result`, Stop (SIGTERM, exit 143 after `GRACE_S`); an ephemeral turn (`oneshot-*`) keeps nothing.
- **The engine's process** (`Turn.run_cli`): started inside Harness's walls when the policy has some
  (`sandbox.walls_of(spec)`, section 6.1), in its own process group that dies with the helper; its stdout read as
  JSON lines into `on()`, its stderr kept; after it ended `done()`, then the failure text (`stderr_error`) or a
  lost thread (`LOST`). `interrupt()` sends `STOP_SIGNAL` to **the engine's own process** (found among the
  descendants: bubblewrap and its proxy are not the ones hit) and kills the group after `GRACE_S`.
- **A turn's figures**: `start()` (the `init` event, once), `spend(cost)` (this turn's cost; past `spec.budget_usd`
  the turn is interrupted and its result says `budget`), `usage`, `text`, `errors`, `real_model`, `window`,
  `result()`.
- **Memory and MCP**: `imported_files(cwd)` (the `@` imports of the folder's CLAUDE.md), `servers_of(run)` (the
  turn's MCP servers, section 6.4, as `{type: remote, url, headers} | {type: local, command, environment}`).
- **Tools**: `machine()`, `npm_install`, `version_of`, `safe_name`, `emit`.

### 5.5 Steps

1. **The CLI**: find its headless mode with JSON events (one process per message, the message on stdin), how it
   resumes a thread by id, what it prints for an unknown thread, how it is interrupted (signal) and stopped, where it
   keeps its data (an env variable to point it under `<state>/engines/<id>/`), how it reads instructions, MCP servers
   and its model. Record a real run of each case (text, a tool, a resume, an unknown resume, an interrupt, a provider
   error): the fake CLI copies those shapes.
2. **The module** (`engines/acme.py`, or `<workspace>/engines/acme/engine.py`): the names of 5.3, starting from
   `docs/dev/engine-template/engine.py`. `setup` puts the engine's data under `home()` (never the
   user's own config folder), its credentials from the turn's environment (never written by the helper), its
   instructions and MCP servers in files or its environment - **never on its command line** (`ps` shows it to every
   user, and Linux refuses an argument over 128 KiB). Its own self-update off (the version is pinned).
3. **The translation** (`Turn.on`): text (`assistant`), reasoning (`thinking`), each tool as a `tool_use` with its
   **kind** and Harness's input fields (`contract.TOOL_KINDS`, `INPUT_FIELDS`; the engine's own name stays in
   `name`; what fits nothing is `other`), its result, one `usage` per model call, the turn's cost (`spend`), its
   errors. `contract.check(event)` tells what is wrong with an event.
4. **What the `TurnSpec` asks**: `system` and `instructions` in the engine's instructions, with the folder's
   CLAUDE.md and its imports if the engine does not read them (`helper.imported_files`) and the skills
   (`skills.catalogue(cwd)`, section 6.3); `subagents`; `mode`; `effort`; `add_dirs`; `only_kinds`; `tools_off`.
   What the engine cannot honour is declared in the matrix (step 8), never ignored.
5. **MCP servers**: `helper.servers_of(run)` translated to its format; header and env values in its environment,
   named by its config (section 6.4).
6. **The policy**: nothing to write for the walls (`walled`, `hidden`, `read_only`, `network`, and `deny` rules on
   paths, the web and MCP servers are applied by `sandbox.walls_of`). Translate `policy.deny` / `tools_off` to the
   engine's own rules if it has some and say so in `enforces()` (`deny: "native"`; test it with a real run). A key
   left at `none` is refused up front by `engines.unsupported` when a turn needs it.
7. **Cost**: `COST_KIND` `reported` when the engine says dollars, `estimated` from a price list (section 6.5),
   else `none` (agents' budgets cannot be measured: the matrix says so).
8. **The matrix and the registry**: nothing to register. Its `CAPS` (honest values for every key of `CAP_KEYS`,
   section 3; start low, raise when tested) and its `PROVIDERS` / `SUBSCRIPTION` (section 4) are in its module; the
   registry finds it. `python -m maxxing.engines acme --version` and `engines.problems()` tell whether it loads. A
   shipped engine also goes into `engines.SHIPPED` (the order of the UI) and `install.sh` (`choose_engine`,
   `ENGINE`); a model format that `model_fits` cannot guess is the one place of the registry that may need a line.
9. **Threads and catch-up**: nothing to write - Harness keeps one thread per engine and gives the history the
   engine missed (section 3.1). Make sure a lost thread is said (`LOST` or `thread_alive`), never silently replaced
   by an empty one.
10. **Sign-in, install, version**: `install()` (pinned, no install scripts), `version()`; a subscription sign-in
    like Codex's (`login_device`: a URL and a code shown in Settings -> Engine, with a timeout and a clear error) and
    a `signed_in()` that checks more than a file being there.
11. **The fake CLI** `tests/fake_acme.py`: the shapes of step 1, a thread store (an unknown resume fails like the
    real one), a record of its invocations, and prompt words for each case (a tool, a slow turn, a provider error).
12. **The conformance suite**: describe the engine's fake in a `conformance.json` next to its `engine.py` (format:
    `load()` in `tests/engine_scenarios.py`, model: `docs/dev/engine-template/conformance.json`) and run
    `maxxing engines test <id-or-folder>`; the scenarios are plain functions, so it needs no test tools. A shipped
    engine is instead one dict in `ENGINES` of `tests/test_engine_conformance.py` (the docstring of
    `engine_scenarios.py` lists the fields); the two templates are dropped in a test workspace there and run like
    the shipped engines. Every scenario runs on the engine through its driver (and through the runner where it needs
    the whole of Harness): the events are valid, a turn with a tool, a resume, an interrupt then a next message, Stop,
    a lost thread (unknown to Harness's map, and forgotten by the CLI itself: the `LOST` pattern), a session that goes
    on with a new thread and the history, the cost of two turns, a short call, the walls (`what enforces calls walls
    really holds`), `enforces()` complete and consistent with the matrix. A scenario is reported as `n/a: <why>`, never
    dropped, when `CAPS` says the engine cannot do it or its description says its fake cannot (`shell: null`: no tool
    runs a command, so the walls cannot be proven; `forget: null`: the fake cannot lose a thread; `calls: null`: no
    record of the CLI's invocations, a resume is then only seen in the results). What is its own (its config files, its sign-in, its rules) is tested in `tests/test_engines.py`.
13. **UI and docs**: nothing is needed for the panel (the generic one reads the engine's row, `info`, `NOTE` and
    `login`); a shipped engine may add texts (`engines.<id>.*`, every language of `web/src/i18n/`) and, only for
    cards of its own, an entry in `ENGINE_UI` (`web/src/engines/index.tsx`); the user docs - the matrix of
    `docs/user/40-engines.md`, a page
    `docs/user/4N-engine-<id>.md` with the same blocks as the others, the help index -, CHANGELOG / CHANGES.

Good to know when you write the fake and the module:

- **Environment variables**: a variable your module or your fake reads (the program's path, the fake's folder, a switch
  for tests) must be listed in `FORWARDED_ENV`. A turn runs in the runner's own unit, which receives only the generic
  names and those the engine modules declare: an unlisted one vanishes there, and the engine works in a test and
  not in a session. (The conformance run sets them in the process of the test, where they are inherited.)
- **Invalid events are dropped**: what a helper prints that is not a valid Harness event (`contract.loads`: not JSON,
  or `contract.check` says what is wrong) is ignored by the reader, never an error. A turn that shows nothing
  usually printed an event the contract refuses: run `contract.check` on it.
- **`installed` and `binary()`**: `binary()` returns the program the helper runs, or None (the helper then says the
  engine is not installed). For an engine that is a Python script, return its path: `version()` runs
  `<path> --version`, so the script needs a `#!/usr/bin/env python3` line and the executable bit, and `Turn.argv`
  starts it with `sys.executable` (`engine-template-api`). `info()["installed"]` is a version string or None.
- **What `quick` needs**: nothing to write, but `CAPS["oneshot"]` is True, the module honours `spec.ephemeral` (no
  saved thread, no folder instructions) and `spec.only_kinds` (`[]`: offer the model no tool at all: the template's
  `Turn.argv` filters its tools by it), and a failure comes back as an `error` and a non-ok result.

### 5.6 Checklist

| Item | Where |
|---|---|
| Module: the names of 5.3, stdlib only | `engines/<id>.py` |
| `CAPS` honest, every key of `CAP_KEYS`; `enforces()` says how each policy key is applied | `CAPS`, `Driver` |
| The module loads: no entry in `engines.problems()`, `maxxing doctor` clean | registry |
| Events valid (`contract.check`), tools by kind, Harness's input fields | `Turn.on` |
| `init` only after the engine's first output; a lost thread said, never replaced by an empty one | `helper.main`, `LOST` / `thread_alive` |
| Cost of the turn, usage per model call counted once, an agent's budget enforced | `spend`, `COST_KIND` |
| Interrupt reaches the engine itself (inside the walls too), Stop ends the turn | `STOP_SIGNAL`, a real run |
| Memory, skills, MCP servers and secrets in its files or environment, never on its command line | `setup` |
| Providers (`PROVIDERS`, `SUBSCRIPTION`), model format (`model_fits`), `API_DOMAINS`, `CREDENTIAL_ENV`, texts; `SHIPPED` and `install.sh` for a shipped engine | 4, 5.3, 5.5 |
| `cd server && uv run python tests/test_engine_boundary.py` green: nothing outside `engines/` names it | tests |
| Fake CLI + its entry in the conformance suite, green (`uv run pytest -q tests/test_engine_conformance.py`) | `tests/` |
| User page `docs/user/4N-engine-<id>.md`, the matrix of `40-engines.md`, the help index | docs |

## 6. The same rules for every engine

### 6.1 Harness's sandbox (`engines/sandbox.py`, `sandbox: "harness"`)

Claude Code's sandbox only wraps its shell commands; an engine without one is wrapped whole by its helper
(`sandbox.popen` instead of `subprocess.Popen`, with the `Box` of `sandbox.prepare(spec, protect)` kept in
`run.box`; a missing `bwrap` / `socat` = an error result naming `maxxing agents sandbox-setup`). The walls come from
the turn's `Policy` (section 2.3), the same one Claude Code's settings are made from: `agent_guard.policy` /
`chat_policy` for an agent, `agent_guard.topic_policy` for a topic in mode Sandbox (`walled`, `write`, `read_only`,
`hidden`, `read`, `network`, `outside`), plus the turn's forbidden tools (6.2). `sandbox.walls_of(spec, protect)` ->
`{deny_read, allow_read, write, deny_write, domains, no_web_tool, mcp_off, outside}` or None (no wall: the engine
runs as before).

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
CONNECT / plain-HTTP proxy of the helper (`sandbox.Proxy`, allow-list of host names, `*.example.com` allowed) on a
unix socket bound inside, exposed by `socat` on `127.0.0.1:3128` with `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`; the
allow-list = the agent's domains + the engine's `API_DOMAINS` (OpenCode: OpenRouter, Anthropic, OpenAI, models.dev,
opencode.ai; Codex: OpenAI, ChatGPT sign-in, OpenRouter). The proxy opens CONNECT to port 443 and plain HTTP to port
80 only. An MCP server the agent may not use is never handed to the engine (`mcp_bridge.servers` filters it).

Policy rules as walls (an engine with `TOOL_RULES` false, such as Codex, has no rules of its own to refuse a path with):
the `read(path)` deny rules of the policy ("Protect the secrets", `sandbox.protected`) become hidden files; the
`edit(path)` / `write(path)` deny rules (a topic's own settings, the servers' list: `sandbox.unwritable`) become files
re-bound read only. A file that does not exist yet cannot be mounted read only, so `sandbox.Created` lists what exists
before the turn and `sweep()` removes, after it, any file the turn created where the policy forbids writing, and the
session says which. `sandbox.unreadable(path, policy)` answers for what a helper reads itself, outside the walls (the
vault, hidden paths, `read` deny rules, globs included). A rule that no wall can express is never dropped: the turn is
refused (`unenforceable`, 6.2). bubblewrap or `socat` missing is an explicit refusal too, with the way to fix it
(`maxxing agents sandbox-setup`), for light walls as well as full ones; so is a processor other than x86-64 and ARM64.

`maxxing` inside the walls (`sandbox.CliRelay`): as a plain `maxxing …` in Claude Code's sandbox (`excludedCommands`),
it runs outside them. Every `maxxing` of the turn's PATH (resolved: `/usr/local/bin/maxxing` is a link) is covered
by a read-only client (`CLI_SHIM`, `python -IS`, stdlib); it connects to `127.0.0.1:$MX_CLI_PORT` (3129 inside a
network of its own, else a free port of the server's loopback), exposed by `socat` (started before the seccomp
filter) on the relay's unix socket. The relay, in the helper (so in the turn's unit), checks the sandbox's token
(`MX_CLI_TOKEN`, 32 random bytes, only in the engine's environment), then runs the real first `maxxing` of the PATH
with the turn's environment and folder (a folder that exists only inside, its own `/tmp`, falls back to the turn's)
and streams stdin / stdout / stderr / the exit code (frames: kind byte + 4-byte length; in `H` `I` `E`, out `O` `R`
`X`). The agent guard then finds the turn by its cgroup, as for Claude Code. Without it, the command ran inside: the
state hidden or read only, the agent "not found", and an agent's own conversation refused `maxxing agents cron
<itself>`. A dropped client kills its command; the relay closes with the engine. **The relay has no allowlist of
sub-commands**:
it checks the token, the number of arguments (`CLI_ARGS_MAX`) and that they are strings, then runs `maxxing` with
whatever arguments the engine gives, exactly as Claude Code's `excludedCommands` lets its sandbox run `maxxing`. What
limits the command is the turn's own environment and the agent guard, not a list of verbs.

MCP servers: Claude Code starts its own outside its sandbox; an engine starts them itself, so inside. The helper
makes the relay before the engine's config (`sandbox.make_relay` -> `run.box.relay`, its environment set by `use_env`
after `setup`); `helper.servers_of` then gives the engine, for each local server, the shim instead
(`relay.add_mcp(name, command, environment)` -> `python -IS <shim> --mx-relay PORT TOKEN --mx-mcp NAME`: on the
command line, Codex filters the environment of its servers). The relay starts only a server registered for the
turn, with no extra argument, with the turn's environment plus the server's own (its secrets never reach the
engine's environment). So `npx` servers (their cache in `~/.npm`, read only inside), the Harness Browser's
"take over" (its requests are files in the state) and the Browser / Devices tools of an agent with a network of its
own (Harness's server on 127.0.0.1) work as on Claude Code. Remote servers are reached by the engine: their host
names join the proxy's allow-list (`sandbox.mcp_hosts`).

"Protect the secrets" on an engine without tool rules (matrix `tool_rules` false: Codex, `TOOL_RULES` of its
module): the `read(path)` deny rules of the policy (`spawn.protected_paths`) become hidden files
(`sandbox.protected`), in its
walls or, without walls, in light ones (`sandbox.light`: `--dev-bind / /` + the hidden files + the relay, no other
limit, no seccomp: a session with full access). `~/.ssh` stays visible (git and ssh of its commands), as for Claude
Code's commands. Without bubblewrap the turn is refused with the way to fix it (`sandbox.prepare`): light walls are
never skipped
(see "Policy rules as walls" below). A file hidden this way reads as "Permission denied" (`/dev/null` on a `nodev`
folder) or empty.

What an engine does by itself is turned off where Harness does it: OpenCode's automations (`automations: false`)
and image / video tools (permissions `generate_image`, `generate_video`: billed apart from the turn's cost); Codex's
`codex.FEATURES_OFF` (memories, ChatGPT apps and plugins, browser and computer use, hooks, MCP dependency install,
the daemon, image generation, tool suggestions). OpenCode's cache warming runs only while its process lives (one
turn) and is not configured: nothing to turn off.

Environment (`providers.engine_env`, `providers.credentials`): an engine other than Claude Code loses every known
credential (every engine's `CREDENTIAL_ENV`, keys exposed from the vault, an agent's named keys; `DROPS_CREDENTIALS`
of a module replaces that list) and gets only the key selected
in Settings -> Providers for the provider of its model; Claude Code on a subscription never gets a provider key.
Known limit: the engine's own sign-in (its folder, that one key) is readable by its commands, as Claude Code's
sign-in variables are.

Tests: `MAXXING_SANDBOX_WRITABLE` (colon-separated folders) adds writable folders (the fake CLIs' records);
`tests/test_engine_sandbox.py` runs real walls where bubblewrap exists.

### 6.2 An agent's forbidden tools as walls

`sandbox.tool_walls(tools_off, policy_deny)` reads the rules of section 2.3 by kind (`rules.parse`, so Claude
Code's own words count too): `write` and `edit` forbidden as a whole -> `write: []` (every folder read only but the
engine's own); `fetch` and `web_search` -> `domains: []` (no site but the engine's API) and `no_web_tool` (Codex
`web_search = "disabled"`); `mcp(<server>)` or `mcp(<server>/<tool>)` -> the server is not given (`mcp_off`: a wall
cannot tell its tools apart). A shell forbidden with writing and the web also forbidden = a shell that only reads:
accepted. What is left (`unenforceable`: a fine rule such as `shell(rm:*)`, a shell alone, `read` of a folder not
hidden by "Protect the secrets") needs the engine's rules (`tool_rules: true`: Claude Code, OpenCode's permissions);
otherwise `engines.unsupported` refuses the turn up front and names the rules (also a `claude_deny` rule in the
config). Path rules of the policy (`read(/x/**)`, `edit(/x)`) are hidden files or the engine's own, not walls.

### 6.3 Skills (`engines/skills.py`)

`skills.catalogue(cwd)`: the SKILL.md files of Claude Code's `skills` folder, then of `.claude/skills` in every folder
from the workspace down to `cwd` (the nearer wins on a name), as a short list (name, description, path; at most 120)
appended to the engine's instructions (Codex `developer_instructions`, OpenCode's instructions file). The engine
reads a SKILL.md when a task matches, as Claude Code does.

### 6.4 MCP servers (`engines/mcp_bridge.py`) and the MCP store

**The MCP store.** Harness's list of MCP servers (Settings -> MCP, `maxxing mcp`), their state and their OAuth
sign-ins are kept behind one interface, `engines.mcp_store()`: the module of the first engine that has a
`mcp_store()` function (`McpUnavailable`, with the reason, when none does: a call fails, never an empty list).
Today that is Claude Code's own configuration (`engines/claude_mcp.py`, reached by `claude_code.mcp_store()`), the one
list of servers for every engine, so a server signed in once is signed in for all. `maxxing/mcp.py` and
`maxxing/mcp_auto.py` are the store itself (importing them gives it). Another store must provide what the rest of
Harness calls: `servers()`, `add(name, spec, where)`, `remove(id)`, `check()`, `overview()`, `export()`,
`restore(items)`,
`on_workspace_change(change)`, `login_start` / `login_finish` / `login_cancel`, `oauth_tokens()` (the valid
tokens by server name and URL), `McpError`, and `auto` (the part that chooses the servers of a turn: `plan`,
`candidates`, `resolve`, `record_used`...). Nothing else may read or write a vendor's file for this.

`mcp_bridge.servers(spec, cwd, engine)` -> Claude Code configs: those of `spec.mcp_configs` (Harness's own servers;
with `mcp_auto`, the servers chosen for the turn), plus, when the turn is not `spec.mcp_strict`, every server Claude
Code would load in the folder (`mcp_auto.candidates`: user scope, local and approved project ones). `${VAR}` /
`${VAR:-default}` are expanded from the turn's environment (the Keys vault). An http/sse server without an
`Authorization` header that has an OAuth token in Claude Code's `.credentials.json` (`mcpOAuth`, matched on
`serverName` and `serverUrl`) gets `Authorization: Bearer` while the token is valid (> 60 s left); an expired one is
not passed, marked in `<state>/engines/mcp-auth.json` (`{server: {engine: time}}`, cleared at the next valid use),
named in the instructions (`mcp_bridge.note`) and shown by `GET /api/mcp` (`engine_auth`) as "To reconnect for
<engine>" (Settings -> MCP, Connect = Claude Code's sign-in, reused by every engine). `helper.servers_of(run)`
translates them (`helper.translate`, OpenCode's own format); an agent's forbidden servers are already left out
(`sandbox.mcp_allowed`). Codex's helper writes no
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
agents' budgets stay measurable and enforced (`Turn.spend` with this turn's cost, checked every second while Codex
works). A turn that ends without a reported cost (killed, crashed) is priced from its tokens by
`Engine.estimate_cost(model,
usage)` (`agent_cost`; 0.0 when the engine has no price list). A budget (an agent's daily limit, `TurnSpec.budget_usd`)
needs a cost: `engines.unsupported(budget=True)` refuses it when `CAPS` `cost` is `none`. A helper reports **the cost
of the turn** (`cost_usd`), never a thread's running total (only Claude Code
does: `thread_cost_total`, section 2.1).

## 7. The installer

`install.sh` asks which engine runs the sessions (`choose_engine`: Claude Code recommended, Codex, OpenCode; `ENGINE=`
without a terminal, default `claude-code`; a re-run keeps the configured `engine`). Claude Code is installed in every
case (the reference engine). Another engine: step "Engine (<id>)" = `maxxing engines install
<id>` then `maxxing engines use <id> --before-sign-in`; the web onboarding's "Connect" step shows that engine's panel
and Settings -> Providers.

## 8. Bumping a pinned version

Engines move fast (OpenCode: ~15 releases a month, renamed tools and permissions; Codex: weekly). For each bump: read
the release notes, run a real turn (text, a tool, a resume, an unknown resume, an interrupt, a provider error) with
`MAXXING_STATE=/tmp/…`, compare its JSON (and, for Codex, its rollout file: `turn_context`, `token_count`) with the
fake's shapes, update the fake and the translation (`Turn.on`) if a tool, a field or an error text was renamed, run
`tests/test_engines.py` and `tests/test_engine_conformance.py`, then move `PIN`.

## 9. Engines today

| Engine | Helper | Status | Notes |
|---|---|---|---|
| Claude Code | none (`claude_code.py` translates in the runner's process) | ready | the reference; Claude plan or Anthropic key; `openrouter/...` models through OpenRouter's Anthropic API (own thread `claude-code@openrouter`) |
| OpenCode | `engines/opencode.py` | preview | `opencode run --standalone --format json` per message (message on stdin), XDG folders under `<state>/engines/opencode/home`, thread map `threads.json` (a session gone from its database = lost, `thread_alive`); interrupt = SIGTERM to OpenCode itself; any `provider/model` with its provider's key selected; permissions v2 `[{action, resource, effect}]` (last rule wins) carry the path deny rules and the turn's forbidden tools (`deny: native` in `enforces()`); cost of each step reported (`spend`: past `spec.budget_usd` the turn is interrupted, `stop_reason: "budget"`); Harness's sandbox (6.1); no approvals, no Add to plan, no side question, no plan mode, no pictures, no sub-agents, no effort levels, an agent's own `rules` refused (`guard: none`) |
| Codex | `engines/codex.py` | preview | below |
| Gemini CLI | – | not planned | Google moved consumer accounts to another CLI (June 2026); Gemini models are reachable through OpenCode with a key |

### 9.1 Codex

- **Program**: `@openai/codex` `PIN` 0.172.0, this platform's npm package only (`--ignore-scripts`) under
  `<state>/engines/codex/npm`; binary `node_modules/@openai/codex-<plat>/vendor/<rust triple>/bin/codex`
  (`MAXXING_CODEX_BIN` in tests).
- **Per message**: `codex exec -C <cwd> --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
  -c cli_auth_credentials_store="file" -c check_for_update_on_startup=false <-c features.X=false ...>
  -p mx-<thread> [-m model] [--ephemeral] [resume <thread>] -`, the message on stdin; `--ephemeral` for a one-shot
  call (no rollout). Harness's thread id -> Codex's `thread_id` in `<state>/engines/codex/threads.json`.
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
- **Steer / Stop**: SIGINT to the Codex process itself (inside the sandbox too: `helper.engine_pids`), which records
  the turn as aborted and exits; its group is killed after `GRACE_S` if it is still there. The next message resumes
  the thread.
- **Limits** (matrix): no approvals, no plan mode, no Add to plan, no side question, an agent's own `rules` refused
  (`guard: none`); sandbox and an agent's forbidden
  writing / web / MCP servers by Harness's sandbox (6.1-6.2), finer tool rules refused (`tool_rules: false`); no
  images.

## 10. The workspace format is Harness's

Some file names look like Claude Code's and are not engine details: they are the format of the **workspace**, which
belongs to Harness and is the same whatever engine runs.

- `CLAUDE.md` and `memory.md` (with `@memory.md` imports) are the workspace's own names for instructions and memory,
  at every level (global, project, topic). An engine that reads them natively (`CAPS` `memory: native`) gets them by
  itself; every other engine has them injected by its helper into its instructions (`memory: injected`, the folder's
  `CLAUDE.md` and the files it imports, `helper.imported_files`), and the levels above the folder go with the turn
  unless `Engine.loads_upper_memory`. The names are kept for every engine, not renamed per engine.
- Skills are `SKILL.md` files in `.claude/skills` (workspace, project, topic folders): the workspace's own place for
  them. An engine without native skills gets the list in its instructions and reads a skill when a task matches
  (`CAPS` `skills`, 6.3).
- An agent's tool rules (`tools`, `rules` in `agent.json`, a topic's "Always allow" list, the `claude_deny` setting)
  are stored in **one syntax**, parsed by `engines/rules.py`: Harness's neutral rules (`kind`, `kind(pattern)`) and
  the tool names of Claude Code, which count by the kind of the tool (`NATIVE_KIND`) on any other engine. Rules stored
  before the contract stay valid, no file was migrated. The setting `claude_deny` keeps its old name for that reason.

## 11. What is still engine-specific outside the gateway

Not everything is behind the contract yet. `server/tests/engine_boundary.json` counts, file by file, the places
outside `server/maxxing/engines/` and `web/src/engines/` that still know one engine (an id, a module, a CLI word, a
tool name, an environment variable, a vendor file). The count may **only go down**: `test_engine_boundary.py` fails on
a new place and on a list that is not lowered after a cleanup (section "The rule"). The remaining places, by family:

| Family | Where | Why it is still there |
|---|---|---|
| Old journals and costs | `sessions/store.py`, `jarvis.py`, `agents.py` (`total_cost_usd`) | files written before the contract hold Claude Code's own fields |
| Environment names and deny lists | `vault.py`, `health.py`, `providers.py`, `sessions/spawn.py`, `api/extensions.py`, `config.py` | names of a vendor's variables and sign-in file kept out of reach of sessions, extensions and the vault |
| Claude account | `claude_auth.py`, `claude_models.py`, `claude_update.py`, `api/claude.py`, `cmd_core.py`, `deps.py` | Claude Code's sign-in page, its model list and its self-update; the doctor and the install of its CLI |
| Default engine id | `config.py` (and the `claude-code` default, `engines.DEFAULT`) | the engine of a new installation |
| Tool names in stored definitions | `agents.py`, `agent_templates.py`, `approvals.py`, `approval_mcp.py`, `cmd_devices.py` | agent templates and approvals written with Claude Code's tool names (`WebFetch`, `mcp__...`) |
| Prompts and comments naming the CLI | `crons.py`, `team.py`, `devices/__init__.py` | texts that say `claude -p` where the engine's own call is meant |
| Import of another agent's data | `importer.py` | lists the agents it can import from, Claude Code among them |
| Interface | `web/src/lib/types.ts`, `lib/queries/{keys,mcp}.ts`, `pages/sessions/{util,toolLabel,Widgets}`, `pages/onboarding`, `features/{agents/AgentSettings,crons/CronEditor,import/ImportWizard}` | the kinds of old tool names, the Claude sign-in step, the import wizard |

Some modules named `claude_*` outside `engines/` (`claude_auth`, `claude_models`, `claude_update`) are Claude Code's
account modules: they are only reached through the driver (`account()`, `doctor()`, `record_auth`, `record_limits`)
or the Claude-only pages, and are on the list for the same reason. Reducing the list is welcome work: move the
knowledge behind a method of `contract.Engine` or a module name read from the registry, lower the count, commit
`engine_boundary.json`.

## 12. Accounts

An engine that signs in to a SUBSCRIPTION can hold several of them (Settings -> Providers): the user adds, names,
switches and removes accounts, and may let Harness switch by itself at the usage limit. The store and the switch are
`engines/accounts.py`; the engine module only says what its live credential is. Two functions make an engine "support
accounts" (`accounts.supported`), two more are optional:

| Module function | |
|---|---|
| `account_capture() -> dict \| None` | the live subscription credential as an opaque dict, None when not signed in with a subscription (an API key is none). Read often: no network, no side effect |
| `account_apply(cred) -> None` | make `cred` THE live credential and leave exactly one (write the file atomically, mode 0600 - `accounts.write_private`; set or clear the secrets that would win over it); forget what was seen with the other account (quota files, sign-in check) |
| `account_same(a, b) -> bool` | optional: do they belong to the same person? Default: equal dicts. Give it when the engine refreshes its tokens IN PLACE in a file shared by all accounts (Codex): a turn of the previous account then rewrites the file after a switch, and `ensure` recognizes whose tokens it holds, keeps them in that account's copy and puts the active account back |
| `account_clear() -> None` | optional: sign out (the last account was removed) |

**The store.** secrets.json, key `engine_accounts` (0600, never in the config or a backup):
`{engine: {active, items: [{id, label, added, cred, limited_until}], pending?: {label, until}}}`. Ids are random.
A credential never leaves it: not in an API body (`/api/engines/{id}/accounts`), the journal, the feed, a log, an error
or the CLI. The engine's data that must stay shared (transcripts used by resume, MCP servers and their sign-ins,
settings, skills, rollouts, the thread map) is never per account.

**Reading the live credential** (`accounts.sync`): none stored yet: it becomes "Account 1"; it is the active one's
(same person): the stored copy follows (token rotation); it is another stored account's: with `account_same`, the active
account is put back (a foreign refresh), without it, that account was signed in again and becomes active; it is
nobody's: after `begin_add` (marker, 15 minutes) a NEW account, else it replaces the active one's credential (the
behaviour of a user with one account). The routes of an engine's sign-in call `accounts.signed_in(engine)` when it
succeeds (the token form, the device-code watcher): a module with its own sign-in route does the same.

**The switch.** `accounts.use` captures the credential it leaves, applies the other one and resets the per-account
caches. A running turn keeps its account (its environment is fixed when its process starts). Automatic switch (config
`account_auto_switch`): `accounts.pre_launch(engine)` before a launch, and `accounts.on_limit(engine, text, error)` after
a turn - `Engine.failure_kind` says "limit", `Engine.limit_reset` when the account is back (1 hour when it does not
know). The runner then runs the same message once more; it is the only place, so sessions, agents and scheduled jobs
are covered alike. An engine whose limit messages are not read by `failure_kind` is never switched.

Hooks of an engine that reads its sign-in from the environment of the turn (Claude Code) must make the environment
follow the stored credential in `launch`; a file-based one (Codex) needs nothing more than `account_apply`.
Unverified on real accounts: resuming a thread under another account of the same provider, and Codex's in-place
refresh (the identity is read in the id token; the refresh token is the fallback).
