# Engines - a gateway, one driver per coding agent

This page is for whoever adds or maintains an engine or a provider: the contract, the capability table, the rules
and the Sandbox, how to write an engine, the shipped ones, the sandbox internals. Read top-down; every section opens
with what it is for.

## 1. The idea

What an engine is, the principle that governs everything below, the words used, and where the code lives.

```
                 TurnSpec + Policy                       its own command line, config, stdin
 Harness  ────────────────────────────▶   driver   ────────────────────────────────────────▶  the engine's CLI
 (runner, journal,  commands (message,   (engines/<id>.py)        its own output
  UI, Telegram,     interrupt, answer)                    ◀────────────────────────────────────
  agents, costs) ◀────────────────────────
                 Harness events (v2)
```

An **engine** is the coding agent CLI that runs Harness's turns. **One engine is active for the whole of Harness**
(config `engine`, Settings -> Engine, `maxxing engines use <id>`): every session without an engine of its own (below,
archived ones too), agent, Jarvis, cron and short internal call runs on it. There is no hidden fallback. Claude Code is
the default.

**A session may choose its own engine** (meta `engine_choice`, API `engine` of `POST /api/sessions` and
`PATCH /api/sessions/{id}`, `maxxing sessions new --engine`, the chat's model picker): `engines.of_session(meta, cfg)`
is the engine of its next turns (its choice while `usable`, else `active(cfg)`). The runner, its `runner_caps` and the
side question and Telegram's model list of a session read it; everything else (agents, crons, Jarvis,
`engines.quick`, remote runs' check) reads `active(cfg)`; a switch's impact (`/api/engines/{id}/impact`) leaves out the
sessions with their own engine. Changing it is a thread switch like any other (`Runner._switch_thread`: catch-up text,
`engine_threads`); `update_session` drops a model the new engine does not run. The API refuses an engine that is not
ready (`api/engines.check_switch`: 409 `not_ready`, 400 `bad_engine`); at turn time `engines.unsupported` and
`providers.missing_for` still refuse with the reason. `Session.engine` stays the engine that answered last.

**The principle: Harness sits on top of an existing engine. It does not force or patch an engine to behave like
Claude Code.** Harness speaks its own language (a turn, what a turn may do, what an engine says) and a driver
translates it; an engine keeps its own features, settings and limits. What differs is **declared**, never hidden:

- the engines other than Claude Code (the reference, status `ready`) are **`beta`**;
- each engine's `CAPS` (section 3) says what Harness does with it today; Settings -> Engine shows it as a table and
  generates a box **"What changes with <engine>"** from that table (`web/src/features/engines/WhatChanges.tsx`);
- what an engine cannot do is greyed in the UI and **refused by the server with the reason** (`engines.unsupported`,
  section 3.2), or said in a note (`engines.limits`), never run on another engine and never ignored in silence;
- Harness does not rewrite an engine's settings to make it follow Harness's rules: where an engine has no rules of
  its own, Harness's walls apply them, inside the Sandbox only (section 4).

### Glossary

| Word | Meaning |
|---|---|
| **engine** | the agent CLI (Claude Code, OpenCode, Codex, or one you add) together with its driver and its row of `CAPS` |
| **driver** | the class `Driver` of an engine's module (a `contract.Engine`): turns Harness's `TurnSpec` and commands into the engine's process and the engine's output into Harness events |
| **helper** | the small program `python -m maxxing.engines <id>` that drives a CLI one message at a time and already prints Harness events (OpenCode, Codex, your engine); Claude Code has none, its driver translates in the runner's process |
| **turn** | one answered message: a process, a stream of events, exactly one `result` |
| **thread** | the engine's own conversation id; a Harness session keeps one per engine |
| **catch-up** | what an engine that takes a session over is given: what it missed, read from Harness's history (section 3.1) |
| **policy** | what a turn may do (`contract.Policy`): deny and allow rules, folders it may write, files it may not read, sites it may reach |
| **walls** | Harness's own sandbox (bubblewrap) put around a whole engine process to apply a policy the engine cannot apply itself |
| **Sandbox mode** | the permission mode of a topic, an agent or a job in which the policy's walls are on; "outside Sandbox mode" = any other mode |
| **provider** | who the model is paid to: a subscription the engine signs in to, or an API key of the vault (section 6.1) |
| **ratchet** | a test that only lets a count go down (the boundary test, below) |
| **kind** | what a tool does (`shell`, `read`, `write`, `edit`, `search`, `fetch`, `web_search`, `mcp`...): the UI and the rules go by kind, not by an engine's tool name |

### The boundary rule

**Outside `server/maxxing/engines/` and `web/src/engines/`, no code names an engine or knows its CLI, its files, its
tool names or its prices.** Claude Code is a driver like the others, and no engine imitates another one.

- A ratchet enforces it: `server/tests/test_engine_boundary.py` counts, file by file, the places outside the two
  folders that still know an engine (`tests/engine_boundary.json`, section 8, with the reason of each). A file may only know **less** than its
  count: a new leak, or a new file in the list, fails the test. After a cleanup, lower the counts with
  `cd server && uv run python tests/test_engine_boundary.py --write` and commit the list.
- The same file has `test_no_capability_is_a_silent_promise`: every key of `CAPS` is either enforced by the server
  (`engines.CAP_ENFORCED`) or a row of the table shown to the user (`engines.CAP_SHOWN`), and the UI shows every key.
- In the interface the only place that names an engine is `web/src/engines/index.tsx` (`ENGINE_UI`: optional cards of
  an engine's own; an engine without an entry gets the generic panel of Settings -> Engine).

### The code

`server/maxxing/engines/`: `contract.py` (events, `TurnSpec`, `Policy`, commands, the driver interface `Engine`),
`__init__.py` (the registry: `registry`, `problems`, `reload`; the table `CAPS`, `CAP_KEYS`; the common calls `active`,
`driver`, `unsupported`, `limits`, `quick`, `mcp_store`), `rules.py` (tool rules), `helper.py` (the shared half of the
helper engines and their driver base `HelperEngine`), `__main__.py` (`python -m maxxing.engines <id>`, the helper of
any engine), `claude_code.py` (Claude Code's driver; with `claude_costfix.py`, `claude_tokenreport.py`,
`claude_doctor.py`, `claude_mcp.py`, `claude_mcp_auto.py`), `opencode.py`, `codex.py`, `kimi.py`,
`deepseek_harness.py`, `qwen.py`, `copilot.py`, `vibe.py`, `grok.py`, `antigravity.py`, `unharnessed.py` and `maxxing_code.py`, `acp.py` (the shared half of an engine whose CLI is an Agent Client Protocol agent, 5.2),
`pricelist.py` (list prices for an engine that says tokens, 7.4), `sandbox.py` (the walls, appendix A),
`mcp_bridge.py` and `skills.py` (what a helper engine is given, section 7).

Around it: `providers.py`, `api/engines.py`, `api/providers.py`, `cmd_engines.py`; the runner `sessions/runner.py`; the
journal readers `sessions/journal.py` and `sessions/normalize.py`; the policies `agent_guard.py`; the UI
`web/src/features/engines/` and `web/src/engines/`. HTTP contract: API.md. User docs: `docs/user/40-engines.md` and one
page per engine (`41-` to `46-engine-*.md`). Starting points for a new engine: `docs/dev/engine-template/` and
`docs/dev/engine-template-api/`.

**An engine is four things:** a row of `CAPS` and a `Driver` in its module (no list to edit), a panel in Settings ->
Engine (the generic one of `EnginesSettings.tsx`; `ENGINE_UI` only for cards of its own), and a fake CLI run by the
conformance suite (`tests/fake_<id>.py`, `tests/test_engine_conformance.py`). Three notions are kept apart: the
**engine** (the agent that works), the **provider** (who the model is paid to) and the **model** (a bare id of the
engine's own provider, or `provider/model`).

### How a turn runs

The runner (`sessions/runner.py`) starts **one process per turn** (kept for the next messages while it can). It
describes the turn in a `TurnSpec` and what it may do in a `Policy`, asks the driver for the process (`Engine.launch`),
writes Harness commands to it (`Engine.encode_*`) and reads Harness events from it (`Engine.stream().feed(line)`).
Those events are what a session's journal stores (`<state>/sessions/<id>.log`), what the API serves and what the UI
draws: costs, tokens, the Changes view, Telegram, Jarvis and the search read events, never an engine's output. A driver
either translates **in the runner's process** (Claude Code: `claude -p`) or is a **helper program** (OpenCode, Codex:
built on `helper.py`); the runner does not know which. `engines.active(cfg)` is the only place the engine of a turn
comes from (an unknown or `planned` id = Claude Code). Switching (`api/engines.switch`) checks the engine is `ready`,
else `409 not_ready`; the installer may set it before the sign-in (`maxxing engines use <id> --before-sign-in`).

## 2. The contract (`engines/contract.py`)

Five things, all Harness's: the events an engine says, the `TurnSpec` Harness asks, the `Policy`, the commands, the
driver interface. The file is the source of truth (its docstrings are kept exact); this section explains it.

### 2.1 Events: what an engine says

One JSON object per line, built with `contract.ev(type, ...)`, `contract.tool_use(...)`, `contract.result(...)`,
checked by `contract.check(event)` ("" = valid; an invalid line is dropped, never stored). A journal line of an event
carries `"v": 2` and `at`. In a helper, `helper.emit` stamps `v` and, for an event that is not valid, writes
`harness: event dropped, not a valid 2-event (<why>)` on stderr instead of sending it.

| Event | Fields | Notes |
|---|---|---|
| `init` | `model`, `cwd`, `engine`, `same?` | a turn starts; `same` (set by the runner): in a process that already ran one, its background tasks still run |
| `assistant` | `text`, `error?` | markdown; `error` = the API refused the call (a short code) |
| `thinking` | `text` | |
| `tool_use` | `id`, `name`, `kind`, `input`, `summary`, `server?`, `paths?`, `input_lines?` | `name` = the engine's own tool name (a label); `kind` = what it does; `server` = the MCP server (kind `mcp`); `paths` = files written (kinds `write`, `edit`: the Changes view) |
| `tool_result` | `tool_use_id`, `text`, `is_error` | `text` clipped at 20 000 characters (`contract.clip_text`) |
| `task` | `id`, `state?`, `kind?`, `background?`, `description?`, ... | background work (a command, a sub-agent), partial updates merged on `id` |
| `note` | `text`, `level` | something the engine tells the reader (a retry, its own compaction) |
| `usage` | `model`, `input`, `output`, `cache_read`, `cache_write`, `id?` | one call to the model; stored, not served; gives the context size (`contract.context_of`) and prices a turn that died |
| `result` | `ok`, `stop_reason`, `cost_usd` or `thread_cost_total`, `cost_kind`, `usage`, `model`, `duration_ms`, `context_window?`, `final_text?`, `errors?`, `auto?`, `windows?`, `expires_at?` | the turn ends; exactly one per turn |

Transient events are read by the runner and never stored: `limits {info}` (the plan's quotas, handed back to the
driver: `record_limits`), `tasks {running: [id]}` (the background tasks still alive), `ask {id, tool, kind, input,
tool_use_id?}` (the engine asks before a tool: the runner answers with `encode_answer`), and any event with
`sub: true` (said inside a sub-agent: only its `tool_use` and `usage` are kept, never served). A key starting with `_`
is for the runner only and is not stored.

- **`kind`** (`contract.TOOL_KINDS`): `shell, read, write, edit, search, fetch, web_search, mcp, subagent, todo, skill,
  plan, ask_user, other`. A tool that fits nothing is `other`.
- **`input`** (`contract.INPUT_FIELDS`): for the kinds listed there the driver gives Harness's field names whatever its
  engine calls them (`command`; `file_path`; `content`; `old_string` / `new_string` or `edits`; `pattern`, `path`;
  `url`; `query`; `todos`; `skill`...). Other fields pass as the engine gives them.
- **`result`**: `stop_reason` is `done | error | interrupted | budget | auth | rate_limit | resume_lost`. Cost: give
  `cost_usd` (this turn's dollars), or `thread_cost_total` when the engine only knows the thread's running total
  (Claude Code: the runner takes the difference, `store.turn_cost`), with `cost_kind` `reported` (the engine said
  dollars), `estimated` (computed from tokens at list prices) or `none`. `auto: true` marks the end of a turn the
  engine started by itself (a background task ended). `windows {model: tokens}` feeds the known context windows. The
  runner adds `context_tokens` before storing.
- The runner follows turns and background tasks on these events only (`_Proc.track`: `init`, `result`, `task`,
  `tasks`) and reads what the meta keeps of a turn from them (`Runner._observe`).
- **A CLI that exits 0 without its own end of turn is a failed turn**: a helper turn that never sets `Turn.finished`
  gets an error result "ended without a result", not an empty answer.

Old journals (written before the contract) hold Claude Code's raw lines: `claude_code.legacy_events` translates them
line by line, so `sessions/normalize.py` (the API) and `sessions/journal.py` (figures: `journal.events`,
`journal.read`, `journal.last`) give the same events for both. **Nothing else may parse a journal.** A journal line
whose `v` is above `contract.VERSION` was written by a later version of Harness: `contract.newer(ev)` says so and it
is never read as something else (a rollback to an older version). What an engine printed is kept apart for a few days
(`<state>/engine-raw/<sid>.log`, `Stream.raw`, config `engine_raw_log_days`): debugging only.

### 2.2 `TurnSpec`: what Harness asks

Built by `Runner.turn` (`spec_of`). No field holds a flag of any CLI. A helper receives it as JSON in its start
command and **refuses a field it does not know** (`contract.SpecError`): a dropped field would be a dropped
restriction. `Policy` is read the same way (`Policy.from_json`).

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
| `fork` | an ephemeral call on a copy of this Harness thread (`Engine.fork_ask`, `CAPS` `aside`): the thread is never written |
| `policy` | what the turn may do (2.3) |
| `env`, `keys`, `agent` | what Harness adds to the environment; the only vault keys the turn sees; an agent's turn |

`Engine.launch(spec)` returns a `LaunchPlan`: `argv`, `env`, `cwd`, and `first` (a line written to stdin before the
first message: a helper's `start` command).

### 2.3 `Policy`: what a turn may do

Made by Harness, never by an engine: `spawn.base_policy` (what every turn is refused: folder settings, "Protect the
secrets"), `agent_guard.policy` / `chat_policy` (an agent), `agent_guard.topic_policy` (a topic in Sandbox mode),
merged with `Policy.merged`.

| Field | Meaning |
|---|---|
| `deny`, `allow` | tool rules never allowed (whatever the mode); tool rules that pass without asking |
| `guard` | the agent whose own rules (`agent.json` `rules`) are checked before each tool call |
| `walled` | the turn's commands run inside walls (Sandbox mode); the fields below are their shape |
| `write`, `read_only` | folders written to; inside them, never written |
| `hidden`, `read` | never read (secrets, the home folder); inside them, read all the same (tools, runtimes) |
| `network` | `None` = any site; a list = only these hosts |
| `retry_outside`, `auto_shell` | what cannot work inside is tried again outside after asking the owner; a command inside the walls is not asked |
| `outside` | commands that always run outside the walls (`maxxing`) |

**Tool rules** (`engines/rules.py`) are strings: `kind`, `kind(pattern)` (`shell(git push:*)`, `edit(/srv/site/**)`,
`read(/home/me/.ssh/**)`, `fetch(domain:example.com)`, `mcp(github)`, `mcp(github/create_issue)`), or a **native**
rule in Claude Code's words (`Bash(npm test:*)`, `mcp__github__create_issue`), counted by the kind of that tool on any
other engine (`rules.parse`). Harness writes neutral rules; what users stored before (an agent's tool lists, a topic's
"Always allow" list, config `claude_deny`) are native rules and stay valid, no file is migrated.

**How a driver says what it applies**: `Engine.enforces(walled=True)` returns `{key: how}` for
`contract.ENFORCE_KEYS` (`walled, hidden, read_only, network, deny, allow, guard, budget`), `how` being `native` (the
engine's own means: Claude Code's settings, sandbox and hook), `walls` (Harness encloses the engine:
`sandbox.walls_of(spec)`), `helper` (the helper program does it: the budget) or `none`. `walled` says whether the
turn runs in Sandbox mode: for an engine whose `rules` is `sandbox`, outside it every rule key is `none`. A rule
nobody enforces must be **refused up front** by `engines.unsupported` (the turn does not start, with the reason)
unless it grants nothing. The conformance suite checks the declaration.

### 2.4 Commands: what Harness says while a turn runs

| Command | Driver method | Native form (helpers) |
|---|---|---|
| a user message | `encode_message(text)` | `{"cmd":"message","text"}` |
| stop the running step, keep the process (Steer) | `encode_interrupt()` (None: the runner kills the turn instead) | `{"cmd":"interrupt"}` |
| the answer to an `ask` event | `encode_answer(ask, allow, message)` | `{"cmd":"answer","id","allow","message","input?"}`: **reserved**, no helper engine asks today; a helper that receives it says so in an error note and ignores it |
| Stop | SIGTERM to the process group, SIGKILL 5 s later | the helper stops the turn, keeps the thread, exits 143 |

The first line of a helper's input is the `start` command: `{"cmd":"start","protocol":2,"spec":{...}}`
(`contract.cmd_start`). The helper compares `protocol` with its own `contract.VERSION` and, when they differ, prints
`harness: this helper speaks protocol N, Harness sent M` on stderr and exits 2.

A message written while a turn runs is an inject ("Add to task", `CAPS` `inject`); written after an interrupt it is a
steer. Closing stdin ends the process once its turn is over.

### 2.5 The driver: `contract.Engine`

One subclass per engine, `class Driver` in the engine's module, reached with `engines.driver(id)`. The defaults suit
a helper engine (`helper.HelperEngine` fills in more); every method carries its contract in its docstring.

| Method | What it does |
|---|---|
| `launch(spec)`, `stream()` | the process that runs the turn (a `LaunchPlan`); a `Stream` whose `feed(line)` turns one output line into Harness events and `raw(line)` says what the raw log keeps |
| `encode_message(text)`, `encode_interrupt()`, `encode_answer(ask, allow, message)` | the commands of 2.4 in the engine's form |
| `quick(prompt, ...)`, `fork_ask(thread, question, ...)` | a short internal call (the default runs an ephemeral turn through `launch`); the side question on a copy of the thread (`CAPS` `aside` only) |
| `converse(system, model, cwd)` | a `Conversation`: a process kept to answer short messages in a row, no tools, no saved thread (the voice mode, `CAPS` `voice`); fails with `ConversationError` (`stopped`, `failed`, `timeout`) |
| `enforces(walled=True)`, `unenforceable(tools_off, deny)` | how each rule of a `Policy` is applied (2.3); the forbidden-tool rules this engine cannot apply as written: the turn is refused naming them |
| `can_price(model)`, `mcp_tools(server)` | can the cost of a turn on `model` be known (a budget needs it; default: `CAPS` `cost`; Codex says no on a ChatGPT plan or a model without a list price); how the model sees an MCP server's tools in the notes added to its instructions (Claude Code: `mcp__x__*`) |
| `new_thread(session)`, `release_thread`, `move_thread`, `copy_thread`, `loads_upper_memory(cwd)` | threads: a new id; free what a killed process left; follow a session that moved folder or an agent run that becomes a session; does the engine itself read the `memory.md` imported above `cwd` |
| `start_failure(rc, stderr, errors)` | why a process ended before its first event: `thread_lost`, `thread_exists` or "" |
| `auth_error`, `record_auth`, `record_limits`, `account()`, `doctor(live, fetch)` | sign-in failures and the `limits` event; can the engine reach its models now (`{ok, method, error, detail, ends, fix}`: health alert, `maxxing status`); the checks of `maxxing doctor` while this engine is active |
| `failure_kind(text, error)`, `limit_reset(text, now)` | why a turn failed when it is worth retrying (`limit`, `transient`, None); when a usage limit resets |
| `estimate_cost(model, usage)`, `stopped_cost_saved(rc)` | the dollars of tokens at list prices for a turn that died without a reported cost (0.0: no price list); whether a stopped turn's cost is in the thread's next reported total |
| `hold(note)`, attribute `plain_prompt` | a file descriptor kept while a process runs (a shared lock against an update of the CLI); the CLI can read the prompt as plain text when the process does not stay open |

Next to the driver, the engine's **module** says who it is and what it needs (section 5.4).

## 3. Capabilities

What Harness does **today** with each engine, in one table, and how the server uses it. `CAPS` in an engine's module
is its row; `engines.CAPS` is the registry's view of all of them. It is served by `GET /api/engines`, printed by
`maxxing engines list` and shown in Settings -> Engine, whose "What changes with <engine>" box is generated from it.
**Claude Code has its row like the others and goes through the same code** (`active`, `caps`, `model_fits`, `quick`):
only its values differ. A `planned` engine is not selectable; its values are the target of its helper (greyed).

**Code never asks "is it Claude Code?", it asks the table** (what still does is counted and may only shrink, section
8). Every key of `engines.CAP_KEYS` is required except `label` (taken from `LABEL`) and `rules` (read as `sandbox` when
missing): a module whose `CAPS` lack another is not loaded (`problems()`). A key is either **enforced** (the server
refuses or says what the engine cannot do, at the place named in `engines.CAP_ENFORCED`) or **shown**
(`engines.CAP_SHOWN`: a row of Settings -> Engine, read by the user before choosing an engine). A key nobody reads is
a promise.

| Key | Claude Code | OpenCode | Codex | Enforced (where) or shown |
|---|---|---|---|---|
| `label`, `vendor` | Claude Code, Anthropic | OpenCode, open source (MIT) | Codex, OpenAI | shown |
| `status` | ready | beta | beta | enforced: `active()`; `planned` is never active (`409 not_ready`); `preview` from a dropped module is read as `beta` |
| `rules` | native | sandbox | sandbox | enforced: `unsupported` (an agent's own rules and restrictions outside the Sandbox), `limits` (a note), `Driver.enforces`; section 4 |
| `auth` | subscription, api_key | api_key | subscription, api_key | shown |
| `resume` | yes | yes | yes | shown |
| `steer` | yes | yes | yes | enforced: `runner_caps` (no steer: a steer stops the turn) |
| `inject` | yes | no | no | enforced: `runner_caps` ("Add to task" greyed) |
| `aside` | yes | no | no | enforced: `sessions/aside.py` (`409 engine_unsupported`, button greyed) |
| `plan_mode` | yes | no | no | enforced: `unsupported` (a plan-mode turn is refused) |
| `approvals` | yes | no | no | enforced: `unsupported` (mode Ask, an agent's approvals) |
| `modes` | bypass, acceptEdits, default, plan, sandbox, ask | bypass, sandbox | bypass, sandbox | enforced: `unsupported` (a mode not listed is refused, except acceptEdits / default of a Sandbox turn on a `harness` sandbox: the walls stand in) |
| `sandbox` | native | harness | harness | enforced: `unsupported` (`none`: refused, walls are never dropped); `native` = the engine's own, fed by Harness; `harness` = Harness's walls around the whole engine (appendix A) |
| `memory` | native | injected | injected | shown: the engine reads CLAUDE.md itself, or its helper gives it |
| `skills` | yes | yes | yes | shown (helper engines get the list, 7.2) |
| `mcp` | yes | yes | yes | enforced: `limits` (a note when the engine takes no MCP server: Harness Browser, devices, Settings -> MCP) |
| `cost` | reported | reported | estimated | enforced: `unsupported` (a budget is refused when it is `none`); `reported` = dollars said by the engine, `estimated` = priced from tokens (7.4), `tokens` / `none` = no dollars |
| `quotas` | yes | no | no | shown (the plan's 5-hour / weekly usage in the sidebar; else the provider's credits, or nothing) |
| `effort` | low, medium, high, xhigh, max | none | low, medium, high, xhigh | enforced: `api/engines` (only these levels are offered) and the runner (a level not listed is dropped) |
| `models` | default | provider | default | enforced: `model_fits`, `thread_key`, `providers.cli_model` (a model of another engine is never passed: the engine's default runs) |
| `via` | openrouter | none | openrouter | enforced: `model_fits` (the providers a model may go through) |
| `images` | yes | no | no | enforced: `limits` (a note: pictures are given as files) |
| `thinking` | yes | yes | yes | shown |
| `agents` | yes | yes | yes | enforced: `unsupported` (the agent's turn is refused with the reason) |
| `subagents` | yes | no | no | enforced: `limits` (a note: the topic's agents are not offered) |
| `ask_user` | yes | no | no | shown |
| `oneshot` | yes | yes | yes | enforced: `quick` (an error naming Settings -> Engine) |
| `voice` | yes | yes | yes | enforced: `voicecall` (refused with the reason; the voice mode's talker is the active engine's `converse`) |

What the values mean for the code that reads them:

- `unsupported(engine, plan=, mode=, agent=, approvals=, sandbox=, tools=, guard=, budget=, own_deny=, model=)`
  refuses, in this order: a tool rule Harness cannot read; a budget on an engine with `cost: none`, or one that
  `can_price(model)` says it cannot price; plan mode; agents; approvals; the sandbox; then the **rule model of
  section 4** (outside the Sandbox, for an engine whose `rules` is `sandbox`: an agent's forbidden tools, deny rules
  of its own or own rules; otherwise the forbidden tools the driver's `unenforceable` returns and an agent's own
  rules when `enforces()["guard"]` is `none`); a permission mode not in `modes`.
- `limits(engine, images=, subagents=, mcp=, rules=)` returns the notes for what a turn asks and the engine does less
  well than the user may think (the turn still runs); the session shows them. `rules=True` (a turn outside the
  Sandbox with deny rules to apply, on an engine whose `rules` is `sandbox`) adds the note "does not apply the deny
  rules or Protect the secrets outside Sandbox mode", once, on the first turn of a session.
- `memory` and `skills` refuse nothing: where an engine lacks native support, its helper injects the files (7.1).
  `auth`, `resume`, `thinking`, `quotas` and `ask_user` are only told to the user.

A new capability: add it to every engine (honest value), to `CAP_KEYS` and to `CAP_ENFORCED` or `CAP_SHOWN`, to the
table above, to API.md, to the user docs table, and to the UI (`GROUPS` of `EnginesSettings.tsx`, `engines.cap.*`
texts, and `whatChangesKeys` when its absence should show in the box), and grey what it lacks from the active
engine's caps (`useActiveEngine`), never with a test on the engine's id.

### 3.1 Threads: one per engine (and per outside provider), catch-up from Harness's history

A thread id means nothing to another engine. `engines.thread_key(engine, model)` names the thread a turn continues:
`<engine>`, or `<engine>@<provider>` for an engine with its own provider whose model goes through another one (Claude
Code on `openrouter/...`: Anthropic's signed reasoning blocks do not cross providers). The session's current thread
(`csid`) belongs to meta `csid_engine`. When the turn's key differs, `Runner._switch_thread` parks the current thread
in `engine_threads[<owner>]` (`csid`, `fresh`, `thread_cost`, `log_at`, `seed`) and brings the key's own back (a new
one the first time); `thread_log_at` records what each thread has seen.

**Catch-up, one mechanism for every case** (a switch, a return, a lost resume): the engine taking the session over is
given what it missed, read from Harness's own log between its `log_at` and the turn's start (`history_text`: owner's
messages `[USER]`, answers `[ASSISTANT]`, one line per action `[DID]`, failures `[FAILED]`; capped at `CATCH_UP_MAX` =
60 000 characters, first quarter + last three quarters kept). It goes as the `preface` of the message and the session
gets the note "<engine> takes this conversation over".

A resume that fails before any event (`Engine.start_failure` -> `thread_lost`) starts a new thread with the whole
history the same way. A helper prints `harness: thread lost` on stderr and exits 1, also when the engine itself lost
the thread (Codex: `Turn.LOST`; OpenCode: `thread_alive`, checked before `opencode run -s`, which would silently start
an empty one); Claude Code's driver reads "No conversation found". `thread_exists` (a new thread whose id already
exists, created by a turn killed before Harness recorded it) goes on in that thread. `thread_cost` is only kept for
Claude Code, the one engine that reports a thread's running total.

### 3.2 Refusals, never a hidden fallback

Before starting the process the runner calls `engines.unsupported(...)` (`tools` = `(the agent's tools_off, the
policy's deny rules)`; `own_deny` = the agent's own part of those; `guard` = an agent whose own rules are checked
before each tool call) and `providers.missing_for(cfg, engine, model)`. A reason = the turn is not run: the session
gets the error note `ENGINE_REFUSED` ("<engine> cannot do <why>, and Harness never runs it on another engine...") or
"The model M cannot be reached: no key selected for <provider>", and the attempt is recorded failed. The UI greys the
same things from the active engine's caps; `GET /api/engines/{id}/impact` counts what a switch would refuse (sessions in
plan mode, agents, sandboxed / approval agents, permission modes in use) for the confirmation dialog.

### 3.3 Internal one-shot calls: `engines.quick`

Titles, summaries, Team, commit messages, memory review call `engines.quick(prompt, system=, model=, small=, timeout=,
cwd=, tools=, add_dirs=, append_system=, guarded=, env_extra=)` -> `{ok, text, cost, duration_ms, error, engine,
model}`: the active engine, its small model by default (a Claude alias given to another engine becomes its small /
default model, `resolve_model`). `tools` are kinds: `()` none, `None` the engine's usual set; `guarded` runs under
`spawn.base_policy`. `tests/test_engines.py::test_nothing_calls_claude_code_behind_the_active_engine` fails when a new
file calls `claude_bin()` itself (allowed: `api/claude.py`, `cmd_core.py`).

## 4. Rules and the Sandbox

Who applies Harness's rules, where. This is the one place that says it; the user-facing version is
`docs/user/40-engines.md`.

Harness's rules are: the **deny rules** (`Policy.deny`: "Protect the secrets", the folder settings, config
`claude_deny`, an agent's forbidden tools and deny rules), an agent's **own rules** (`Policy.guard`: checked before
each tool call), and the **Sandbox mode** walls (folders, hidden files, sites). `CAPS` `rules` says how an engine gets
them:

- **`native`** (Claude Code): the engine applies them itself, in every mode (its settings, its sandbox, a hook).
- **`sandbox`** (OpenCode, Codex, the templates): the engine has no rules Harness relies on and Harness writes none
  into its settings. Harness's **walls** apply them, and only in Sandbox mode.

| | `rules: native` (Claude Code) | `rules: sandbox` (OpenCode, Codex) |
|---|---|---|
| Outside Sandbox mode: deny rules and "Protect the secrets" | applied by the engine | **not applied**: a plain session runs with full access and a note says it once per session (when the turn has deny rules) |
| Outside Sandbox mode: an agent with forbidden tools, deny rules of its own or own rules | applied | **refused** with the reason (turn on its Sandbox, or use an engine that applies rules) |
| In Sandbox mode: folders, hidden files, sites | the engine's own sandbox, fed by Harness | Harness's walls around the whole engine process (appendix A) |
| In Sandbox mode: `read(path)` / `edit(path)` deny rules, "Protect the secrets" | the engine's rules | walls: the files are hidden or read only (`sandbox.protected`, `sandbox.unwritable`); `~/.ssh` stays visible (git and ssh) |
| In Sandbox mode: writing, the web or an MCP server forbidden as a whole | the engine's rules | walls: folders read only, no site, the server not given (4.1) |
| In Sandbox mode: a finer rule (`shell(rm:*)`) | the engine's rule | **refused** (`unenforceable`): a wall cannot say it |
| An agent's own rules (`guard`) | a hook, every mode | **refused** in every mode (`enforces()["guard"]` is `none`) |
| Permission modes | all of `modes` | `bypass` and `sandbox` only |
| Without bubblewrap and socat | Sandbox mode fails the same way (Claude Code's sandbox uses them too) | Sandbox mode is refused with the way to fix it (`maxxing agents sandbox-setup`); outside Sandbox mode nothing is needed |

**A third shape: Maxxing Code** (`rules: native`, `sandbox: harness`). Its own permission rules use the same syntax
as Claude Code's and hold in every mode, bypass included, so Harness writes the turn's deny rules (the Policy's and an
agent's forbidden tools, `maxxing_code.native_rules`) into the `settings.json` of the thread's home: `deny` is
`native` in and out of Sandbox mode. It has no sandbox of its own Harness can feed and no hook, so in Sandbox mode
Harness's walls enclose it (`walled`, `hidden`, `read_only`, `network`: `walls`), and an agent's own rules are refused
(`guard: none`). A rule it has no name for (`search` on its own) is refused up front (`unenforceable`). As with
Claude Code without its sandbox, its shell is not checked against `read(path)` / `edit(path)` rules, and a command
prefix rule (`shell(rm:*)`) does not stop another command doing the same thing. Unlike the other helper engines it
has every permission mode (its own `default`, `accept-edits`, `plan`, with Harness's approvals for what it asks:
6.7); in Sandbox mode it runs `bypass` inside the walls, as they do.

So on a `sandbox` engine the Sandbox is not a hardening option but **the** way to get any rule: a user who wants
rules there turns the Sandbox on for the topic or the agent. Harness does not hide the difference: `rules` is a row of
the table, the first line of the "What changes" box, and the note of a session that runs unruled.

What Harness does **not** do on a `sandbox` engine: translate rules into the engine's own permission config, switch
its features off (Codex keeps its memory, apps and plugins; OpenCode keeps its scheduler), or run it through a lighter
wall outside Sandbox mode (there is none).

### 4.1 An agent's forbidden tools as walls

`sandbox.tool_walls(tools_off, policy_deny)` reads the rules by kind: `write` and `edit` forbidden as a whole ->
`write: []` (every folder read only but the engine's own); `fetch` and `web_search` -> `domains: []` (no site but the
engine's API) and `no_web_tool`; `mcp(<server>)` or `mcp(<server>/<tool>)` -> the server is not given to the engine
(`mcp_off`: a wall cannot tell its tools apart). A shell forbidden with writing and the web also forbidden = a shell
that only reads: accepted. What is left (`unenforceable`: a fine rule such as `shell(rm:*)`, a shell alone, `read` of a
folder "Protect the secrets" does not hide) makes `engines.unsupported` refuse the turn up front and name the rules
(also a `claude_deny` rule in the config). Path rules of the policy (`read(/x/**)`, `edit(/x)`) are hidden files or
read-only files, not walls of this kind.

### 4.2 Environment and keys

`providers.engine_env`, `providers.credentials`: an engine other than Claude Code loses every known credential (every
engine's `CREDENTIAL_ENV`, keys exposed from the vault, an agent's named keys; `DROPS_CREDENTIALS` of a module
replaces that list) and gets only the key selected in Settings -> Providers for the provider of its model; Claude
Code on a subscription never gets a provider key. Known limit: the engine's own sign-in (its folder, that one key) is
readable by its commands, as Claude Code's sign-in variables are.

## 5. Adding an engine

How to write one, in 10 minutes for the first run, then the reference. Read sections 2 and 3 first. `opencode.py` (any
provider, an API key) and `codex.py` (a subscription with its own sign-in) are the two complete examples of the helper
style; `claude_code.py` is the example of a driver that translates in the runner's process.

### 5.1 Your first engine in 10 minutes

1. **Copy a template** into your workspace, the whole folder: `cp -r docs/dev/engine-template <workspace>/engines/acme`
   (the engine of a CLI you drive) or `docs/dev/engine-template-api` (a loop of your own, 5.2). `<workspace>` is
   `/root/maxxing` by default; the file inside stays named `engine.py`.
2. **Change four or five things** in `engine.py`: the id and label (`ID`, `LABEL`), the environment variable and the
   program of `binary()`, the command line of one message (`Turn.argv`), what its output lines mean (`Turn.on`, with
   the map `TOOLS` of its tool names to Harness's kinds), and the error text of a lost thread (`Turn.LOST`). Keep
   `CAPS` low (section 3) and raise a value only when the test below passes with it.
3. **Describe a fake in `conformance.json`** next to it (the template's file is the model: the fake CLI or model, the
   prompt words that make it use a tool, run a shell command, be slow, fail, forget a thread).
4. **Test it**, one command, nothing of yours is touched (the scenarios run in a temporary state and workspace):

   ```
   maxxing engines test acme            # an id of <workspace>/engines, or a folder, or its conformance.json
   maxxing engines test acme --only forgot   # only the scenarios whose name contains a word (--json for a machine)
   ```

   It prints one line per scenario (`ok`, `n/a` with the reason, or `FAIL` with what was seen) and exits 1 on a
   failure. It needs the product's `server/tests/engine_scenarios.py` (present in an installation; exit 2 when not).
   In the repository, `MAXXING_ENGINE_CONFORMANCE=<folder>[:<folder>]` adds engines to
   `uv run pytest tests/test_engine_conformance.py`.
5. **Restart Harness** and select it in Settings -> Engine (`maxxing engines use acme`). `maxxing doctor` names an
   engine that does not load, with the reason.

An engine dropped in the workspace is **code that runs with the server's rights**, outside any wall until a turn
starts one: read what you drop in, as you would any script.

### 5.2 Two kinds of engines, and the driver's style

- **A CLI you drive** (a vendor's agent CLI, one process per message, JSON lines out): template
  `docs/dev/engine-template/` (`engine.py`, `fake_acme.py`). You write `Turn.argv` and `Turn.on`; tools, MCP and
  approvals are the CLI's.
- **A loop of your own** (a program that calls a model API itself, no CLI): template `docs/dev/engine-template-api/`
  (`engine.py`, `loop.py`, `fake_model.py`). The same two, plus the loop (history, tools, interrupt, prices); the
  template has three tools and no MCP client. Its README lists what a loop must do itself and what it gets for free.

- **An ACP agent** (a CLI that serves the Agent Client Protocol on stdin/stdout, `<cli> acp`: Kimi Code, Qwen Code,
  Copilot CLI, Mistral Vibe, Grok Build, Antigravity and others): `class Turn(acp.Turn)` with `argv` only, plus `MODE`
  (its "ask nothing" mode), `TOOLS` (its tool names) and `LOST` when its error text for an unknown session differs. `engines/acp.py` does the
  handshake (`initialize`, `session/new` or `session/load`, `session/set_mode`, `session/prompt`), translates
  `session/update` (text and thought chunks joined into blocks, tool calls with ACP's kinds, a history replayed by a
  load ignored), gives the turn's MCP servers in `mcpServers`, answers permission requests (allowed; refused for a
  short internal call), cancels with `session/cancel` and tells a lost session before any event. Prefer it to a
  print mode that takes the message on its command line. ACP gives the size of the context, not the tokens of each
  call nor a cost: `COST_KIND = "none"` unless the module prices the turn another way. `kimi.py` is the smallest
  example, `qwen.py` the model of an agent that says its tokens (about 150 lines, most of them its tool names and its
  environment).
  Agents differ in the details, and each difference has its hook in `acp.Turn` (never a change of the shared client
  for one agent):

  | The agent... | Hook |
  |---|---|
  | must have an auth method selected even with its key in the environment | `AUTH` (`authenticate`; never a sign-in) |
  | is told to ask nothing by an option, or needs its model selected in the session | `before_prompt()` -> `[(method, params)]`; a module that gives its own keeps the rule "not for a short internal call" (`allows()`) for what makes it ask nothing |
  | is told to ask nothing by a flag | `argv`, only when `self.allows()` |
  | names its tools elsewhere than in the title, or not at all | `name_of(update)` |
  | names its MCP tools its own way, or passes them through a tool of its own | `tool(name, kind, raw)` |
  | asks the user a question as a permission request | `question(msg)` -> answered "cancelled" |
  | says the tokens of each model call | `self.tokens(contract.usage(...))` from `on()` |
  | says the tokens of the turn in the prompt's reply | `replied(result)` -> `self.total(contract.usage(...))` |
  | can have its tokens priced | `price()` (`pricelist.cost`), `COST_KIND = "estimated"` |
  | says a provider error as an answer, not as an error | `on()` -> `self._fail(text, close=False)`, on a sign that a real answer never has |

  A permission is allowed **once**, never "always" (some agents then write a settings file in the folder). The detail
  of a JSON-RPC error (`data.details` / `data.message`) is what the user reads when the message is only "Internal
  error". The fakes of these agents are flavors of one fake ACP agent (`tests/fake_acp.py`).

All are the same to Harness: `helper.py` starts the program (inside Harness's walls in Sandbox mode), one run per
message, and reads its JSON lines. Two driver styles exist: a **helper program** (recommended: a module built on
`helper.py` with `setup`, a `Turn` and `class Driver(helper.HelperEngine)`; the CLI runs one message per process or
needs walls, a thread map, a budget, its own config files) and an **in-process translator** (a `contract.Engine`
subclass with `launch`, a `Stream`, the `encode_*` methods and `enforces`, for a CLI that is already a long-lived
process with a JSON protocol, its own sandbox, rules and resume: `claude_code.Driver`). The rest follows the helper
style.

**There is no list of engines to edit.** The registry (`engines.registry()`) finds every engine by itself: in a
Harness installation `<workspace>/engines/<id>/engine.py`, in the product (a pull request)
`server/maxxing/engines/<id>.py` and its id in `engines.SHIPPED` (only the order of the UI). `engines.problems()`
names, with the reason, every module or folder that failed to load or is not an engine (a missing name, a `CAPS` key
missing, a bad `ID`, an id already taken, an import error, a `PROTOCOL` that is not `contract.VERSION`);
`maxxing doctor` prints each as a warning and `GET /api/engines` returns them in `problems`. A broken engine never
stops the others from loading. After dropping a file in the workspace, restart the server (or `engines.reload()` in a
test).

**What you never do**: print or parse another engine's format, add `if engine == "acme"` outside `engines/`, put a
flag of your CLI in a `TurnSpec`, or let a rule you cannot enforce pass silently.

### 5.3 The helper protocol

The runner starts `python -m maxxing.engines acme` (`engines.command(id)`) and never passes a flag.

```
stdin   {"cmd":"start","protocol":2,"spec":{...}}      first line, once (contract.cmd_start)
        {"cmd":"message","text":"..."}                 one message = one turn of the CLI; written while a turn runs,
                                                       added to it when its Turn can (`inject`, CAPS inject)
        {"cmd":"interrupt"}                            stop the running step, keep the process and the thread
        {"cmd":"answer","id":"...","allow":true}       reserved (a helper that asks uses the approval server's files,
                                                       acp.py): answered by an error note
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

Rules of the stream: `init` only once the CLI really printed something (before it, a lost thread is still a clean
restart); one `usage` per call to the model (the context gauge and auto-compaction read the last one); a tool may show
running (its `tool_use` first, its `tool_result` later, same id); `cost_usd` is **this turn's**; a provider error = an
`assistant` event with `error` + a `result` with `ok: false`, `stop_reason: "error"` and `errors: [text]` (a notice the
engine retries after is a `note`); exactly one `result` per message, whatever happened.

### 5.4 The engine module

Every engine module exposes the same names; `engines.module(id)` finds it, the API and the CLI never test an engine's
id. Stdlib only (the runner imports the drivers; a helper runs without the server's dependencies).

**What the registry requires** (`engines._check`): `ID` (a letter, then lower-case letters, digits and dashes: 2 to 31
characters, `[a-z][a-z0-9-]{1,30}`), `LABEL`, `CAPS` (a dict with every key of `engines.CAP_KEYS`, section 3, `status`
being `ready`, `beta` or `planned`, `rules` being `native` or `sandbox`) and `Driver` (a subclass of
`contract.Engine`). `PROTOCOL` is optional; when set it must equal `contract.VERSION` (2), else the module is
refused.

**What a helper engine adds** (read by `helper.py`, `engines/__main__.py` and the settings page):

| Name | What |
|---|---|
| `PIN`, `ADAPTER_VERSION`, `WINDOW`, `COST_KIND`, `API_DOMAINS` | the version of the CLI tested; the helper's own version (`python -m maxxing.engines <id> --version` prints it); the context window when the engine does not say; `reported` / `estimated` / `none`; the hosts it needs from inside walls (its model API, its sign-in) |
| `class Driver(helper.HelperEngine)` | `id`, `label`; override `enforces()` and `unenforceable()` only when the engine applies rules of its own in every mode (then `CAPS` `rules: "native"`) |
| `info(cfg, keys) -> dict` | its state for `GET /api/engines`: `installed` (version or `True`), `pinned`, `needs` (`install`, `signin`, `key`), extras (Codex: `signed_in`); `ready` = no `needs`; no network call |
| `home()`, `binary()`, `install() -> (ok, msg)`, `version()` | its folder `<state>/engines/<id>/`, its program (`MAXXING_<ID>_BIN` in tests), its pinned install (`helper.npm_install`; `maxxing engines install <id>` and the Install button call it), `helper.version_of(binary())` |
| `model_of(spec)` | the model of the turn: `spec.model` if it is one of its own, else its setting, else `DEFAULT_MODEL` |
| `setup(run) -> env` | once per process: its environment (its own folders, keys, MCP secrets) and its config files (instructions, MCP servers) from `run.spec` |
| `Turn(helper.Turn)` | `argv(binary)` (one message), `on(event)` (one JSON event of the CLI -> Harness events with `helper.emit`), and `self.finished = True` when the CLI printed its own end of turn; optionally `done()`, `STOP_SIGNAL`, `LOST` (what its stderr says for a thread that is gone) |
| `main(argv)` | `return helper.main(argv, sys.modules[__name__])`, plus `if __name__ == "__main__": sys.exit(main(sys.argv[1:]))` |
| `thread_alive(thread)`, `cleanup(run)` | optional: whether the engine still has a thread (when its CLI would start an empty one on an unknown id); what to remove when the process ends |
| `FORWARDED_ENV` | environment names the helper needs in the runner's unit (its `MAXXING_<ID>_BIN`...) (`engines.forwarded_env`) |

**What other parts of Harness read when the module has it** (all optional):

- `PROVIDERS` (the key providers it accepts: `openrouter`, `anthropic`, `openai`), `SUBSCRIPTION` (`{id, label, quota,
  url}`: the subscription the engine signs in to itself, a row of Settings -> Providers), `subscription_signed_in()`
  (is that subscription what pays its models, else a selected key does);
- `CREDENTIAL_ENV` (its sign-in variables: every other engine loses them), `DROPS_CREDENTIALS` (the variables its own
  environment loses; default `providers.credentials()`), `through_provider(provider, key, model)` (the environment
  that sends it through another provider's compatible API; `{}`: none), `secret_paths(home)` (what it keeps outside
  the state folder and no sandboxed agent may read: its sign-in, its transcripts);
- `DEFAULT_MODEL`, `models()` (the chat's list, Settings -> Engine), `FALLBACK_MODELS` (Telegram's model menu when
  the list cannot be read), `REVIEW_MODELS` (an alias -> the exact model a memory review was tuned on);
- `NOTE`: a string or a list of short sentences, shown as lines of the "What changes" box when the interface has no
  translated text for it (`note` in the API);
- `login_device()`, `login_error(output, rc, timed_out)`, `login_cancel(proc)`: a sign-in by device code; the generic
  `POST / GET / DELETE /api/engines/<id>/login` works for any engine that has `login_device` (`login: "device"`);
- `mcp_store()`: gives the module that keeps Harness's list of MCP servers (7.3); only Claude Code has one.

The settings of an engine are `engines.<id>.{model, small_model, favorites}` (`engines.settings_of` /
`settings_changes`).

### 5.5 What `engines/helper.py` gives for free

- **The driver** (`HelperEngine`): `launch` (the helper's command, the start command, the turn's environment: the
  vault keys the turn may see and the **one** key selected for the provider of its model, never Claude Code's
  sign-in), `start_failure`, `enforces(walled=)` (walls for what a `Policy` shapes in Sandbox mode, nothing outside it,
  the helper for the budget), `unenforceable`, and from `contract.Engine` the commands' native form, `quick` and
  `new_thread`.
- **The loop** (`helper.main`): the start command (`read_start` -> a `Run`: `spec`, `cwd`, `tid`, `model`, `box`,
  `servers`), "not installed" (an error result naming Settings -> Engine), the thread map (`Threads`), the stdin reader
  (messages queued, `interrupt`, end of input), one `Turn` per message with its `init` and its `result`, Stop (SIGTERM,
  exit 143 after `GRACE_S`); an ephemeral turn (`oneshot-*`) keeps nothing.
- **The engine's process** (`Turn.run_cli`): started inside Harness's walls when the policy has some
  (`sandbox.walls_of(spec)`), in its own process group; stdout read as JSON lines into `on()`, stderr kept; after it
  ended `done()`, then the failure text (`stderr_error`), a lost thread (`LOST`), or, for an exit 0 without `finished`,
  the "ended without a result" error. `interrupt()` sends `STOP_SIGNAL` to **the engine's own process** (found among
  the descendants: bubblewrap and its proxy are not the ones hit) and kills the group after `GRACE_S`.
- **A turn's figures**: `start()` (the `init` event, once), `spend(cost)` (this turn's cost; past `spec.budget_usd`
  the turn is interrupted and its result says `budget`), `usage`, `text`, `errors`, `real_model`, `window`, `result()`.
- **Memory, MCP, tools**: `instructions(run)` (the whole text for an engine that reads its instructions from one
  file: the folder's CLAUDE.md, its imports, the turn's own, the skills, the MCP servers to reconnect),
  `imported_files(cwd)`, `servers_of(run)` (7.3), `machine()`, `npm_install`, `node_version`, `version_of`,
  `safe_name`, `emit`; `thread_home(run)` / `forget_home(run)` (a home per Harness thread, for a CLI that keeps its
  sessions and one global instructions file in its home).
- **The functions modules write the same way**: `helper.fill(globals())` at the end of a module gives it `home`,
  `binary` (`BIN_ENV`, else `BIN_PATH` under its home), `version`, `model_setting`, `model_of`, `models` (its
  `VENDOR_MODELS` in the catalogue of its default model's provider), `info` and `main`, each only when the module did
  not define it.
- **Two hooks of `Turn`** for a CLI that does not read one message and print lines: `feed()` (what it reads on its
  stdin once started: by default the message, then the end of input) and `seen(line)` (by default `start()` then
  `on(line)`; override it when a line may come before the engine really started, such as "unknown session").

### 5.6 Writing it, in order

**For every engine**

1. **The CLI**: find its headless mode with JSON events (one process per message, the message on stdin), how it
   resumes a thread, what it prints for an unknown thread, how it is interrupted, where it keeps its data (an env
   variable to point it under `<state>/engines/<id>/`), how it reads instructions, MCP servers and its model. Record a
   real run of each case (text, a tool, a resume, an unknown resume, an interrupt, a provider error): the fake copies
   those shapes.
2. **The module** from `docs/dev/engine-template/engine.py` (names: 5.4). `setup` puts the engine's data under `home()`
   (never the user's own config folder), its credentials from the turn's environment (never written by the helper),
   its instructions and MCP servers in files or its environment, **never on its command line** (`ps` shows it; Linux
   refuses an argument over 128 KiB). Its own self-update off (the version is pinned).
3. **The translation** (`Turn.on`): `assistant`, `thinking`, each tool as a `tool_use` with its **kind** and Harness's
   input fields, its `tool_result`, one `usage` per model call, the turn's cost (`spend`), its errors, and
   `self.finished = True` at its end of turn. Honour the `TurnSpec`: `system` and `instructions` in the engine's
   instructions with the folder's CLAUDE.md and imports (`helper.imported_files`) and the skills
   (`skills.catalogue(cwd)`, 7.2) if it does not read them, `subagents`, `mode`, `effort`, `add_dirs`, `only_kinds`,
   the MCP servers of `helper.servers_of(run)` in its format (7.3). What it cannot honour is declared in `CAPS`.
4. **Rules**: nothing to write: the walls apply the policy in Sandbox mode and `CAPS` says `rules: "sandbox"`. Only an
   engine that really applies deny rules and an agent's rules itself, in every mode, says `rules: "native"`, overrides
   `enforces()` / `unenforceable()` and tests it with a real run.
5. **Cost**: `COST_KIND` `reported`, `estimated` from a price list (7.4) or `none` (budgets are then refused);
   override `can_price(model)` when some models or sign-ins cannot be priced.
6. **`CAPS`**: an honest value for every key (start low, raise when tested), plus `PROVIDERS` / `SUBSCRIPTION` (6.1).
   `python -m maxxing.engines acme --version` and `engines.problems()` tell whether it loads.
7. **Threads**: nothing to write (3.1), but a lost thread must be said (`LOST` or `thread_alive`), never silently
   replaced by an empty one.
8. **The fake CLI** (`tests/fake_acme.py`, or the template's): the shapes of step 1, a thread store (an unknown resume
   fails like the real one), a record of its invocations, prompt words for a tool, a slow turn, a provider error.
9. **The conformance suite**: describe the fake in a `conformance.json` next to `engine.py` (format: `load()` in
   `tests/engine_scenarios.py`, model: `docs/dev/engine-template/conformance.json`) and run
   `maxxing engines test <id-or-folder>`. The 19 scenarios are plain functions: valid events, a tool, a resume, an
   interrupt then a next message, Stop, a lost thread, a session that goes on with a new thread and the history, the
   cost of two turns, a short call, a conversation, the walls, `enforces()` consistent with `CAPS`, failures worth
   retrying. A scenario is reported `n/a: <why>`, never dropped, when `CAPS` says the engine cannot do it or the
   description says its fake cannot (`shell: null`, `forget: null`, `calls: null`). What is the engine's own (config
   files, sign-in) is tested in `tests/test_engines.py`.

**Only when it applies**

10. **Sign-in, install, version**: `install()` (pinned, no install scripts), `version()`; a subscription sign-in like
    Codex's (`login_device`: a URL and a code shown in Settings -> Engine, with a timeout and a clear error) and a
    `signed_in()` that checks more than a file being there.
11. **A provider** the engine can go through (6.1).

**Only for an engine shipped in the product (a pull request)**

12. Its id in `engines.SHIPPED` and in `install.sh` (`choose_engine`, `ENGINE`); its fake in `server/tests/` and one
    dict in `ENGINES` of `tests/test_engine_conformance.py` (the docstring of `engine_scenarios.py` lists the fields);
    optional texts (`engines.<id>.*`, every language of `web/src/i18n/`) and, only for cards of its own, an entry in
    `ENGINE_UI`; the user docs (a page `docs/user/4N-engine-<id>.md` with the same blocks as the others, the table of
    `40-engines.md`, the help index of the `system/help` template), `CHANGELOG.md` and `docs/dev/CHANGES.md`.

**Done when**: `maxxing engines test` and `maxxing doctor` are clean, and in the product
`cd server && uv run python tests/test_engine_boundary.py` is green (nothing outside `engines/` names the engine).

Good to know when you write the fake and the module:

- **Environment variables** your module or fake reads (the program's path, the fake's folder, a test switch) must be
  listed in `FORWARDED_ENV`: a turn runs in the runner's own unit, which receives only the generic names and those the
  engine modules declare. Unlisted, the engine works in a test and not in a session.
- **Invalid events are not sent**: `helper.emit` writes a line on stderr and drops an event `contract.check` refuses.
  A turn that shows nothing usually printed an event the contract refuses.
- **`binary()`** returns the program the helper runs, or None (the helper then says the engine is not installed). For
  a Python script return its path: `version()` runs `<path> --version`, so it needs a `#!/usr/bin/env python3` line
  and the executable bit, and `Turn.argv` starts it with `sys.executable`. `info()["installed"]` is a version or None.
- **`quick`** needs nothing written, but `CAPS["oneshot"]` is True, the module honours `spec.ephemeral` (no saved
  thread, no folder instructions) and `spec.only_kinds` (`[]`: no tool at all), and a failure comes back as an `error`
  and a non-ok result.

## 6. Providers and the shipped engines

Who the models are paid to, then what is particular to each shipped engine.

### 6.1 Providers

`providers.py` is data: `PROVIDERS`, one entry each: `id`, `label`, `kind` (`subscription`: signed in by its engine,
Claude / ChatGPT; `key`: an API key of the vault), `env` (the variable the engines read), `engines` (who may use it),
`anthropic` / `openai` (its compatible API URLs), `quota` (`claude` | `chatgpt` | `openrouter` | ""), `catalog` (public
model list: a URL, or `"models.dev"`), `url` (where to get a key). Today: Claude subscription, ChatGPT subscription,
OpenRouter, Anthropic API, OpenAI API, Google Gemini API, and the vendors' own APIs (`mistral`, `xai`, `alibaba`,
`moonshotai`, `deepseek`: the ids models.dev and OpenCode know them by). A vendor's own API is OpenAI-compatible
(`openai`), accepted by its vendor's engine and by OpenCode; its models and their list prices come from the public
models.dev catalogue (`pricelist.direct()`, kept a day in `<state>/engines/direct.json`; tests read
`MAXXING_MODELS_DEV_URL`). `pricelist.name(model)` gives the id the provider knows a model by, `pricelist.cost_of(model,
usage)` prices a `provider/model` at that provider's prices; `helper.vendor_models` builds the chat's list of a
vendor engine (its vendor's models on OpenRouter, then its own API's).

- **Keys are selected, never taken**: `config.providers.<id>.key` = the NAME of the vault entry chosen in Settings ->
  Providers (`PUT /api/providers/{id}`, `maxxing engines provider <id> <KEY>`). A vault entry named like `env` is only
  offered (`suggested`).
- A turn gets every selected key its engine may use under `env` (`providers.engine_env`), whatever the vault entry is
  called; Claude Code on `openrouter/...` also gets `ANTHROPIC_BASE_URL` = the provider's `anthropic` URL,
  `ANTHROPIC_AUTH_TOKEN` = the key, `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` emptied, `ANTHROPIC_DEFAULT_*_MODEL`
  = the model. Codex on `openrouter/...`: `model_provider = "openrouter"` in its profile (Responses API,
  `OPENROUTER_API_KEY`).
- `providers.missing_for` refuses a model of a key provider without its key; `connected` = a selected key that still
  exists; `openrouter_usage` (credits, `GET /api/v1/key`, cached 2 min) feeds Settings -> Providers and the sidebar.

**Adding a provider** (Grok, Gemini, Kimi, DeepSeek...): one entry in `PROVIDERS` (its `env`, the `engines` that can
use it, its compatible URLs); if an engine with its own provider must go through it, add the id to that engine's `via`
and handle it in `engine_env` (Claude Code: an Anthropic-compatible URL) or the helper (Codex: an OpenAI
Responses-compatible `model_providers` entry); a `quota` reader in `providers.py` if it has one; tests in
`test_engines.py`. Nothing else changes: Settings -> Providers and the model lists read the registry.

### 6.2 Claude Code (`ready`, the reference)

Driver in the runner's process (`claude -p`, stream-json). `rules: native`: its settings, sandbox and hook apply
Harness's policy in every mode (`claude_code.policy_settings`). Reads CLAUDE.md natively; owns the MCP store (7.3);
the only engine that reports a thread's running cost (`thread_cost_total`), has quotas, plan mode, approvals, side
questions and images. Claude subscription or Anthropic key; `openrouter/...` models go through OpenRouter's Anthropic
API with a thread of their own (`claude-code@openrouter`).

### 6.3 OpenCode (`beta`, `engines/opencode.py`)

- **Program**: pinned `PIN` installed by `maxxing engines install opencode` (npm, this platform's package only);
  `MAXXING_OPENCODE_BIN` in tests. Data in XDG folders under `<state>/engines/opencode/home`; `HOME` stays the real
  one, so `~/.claude/skills` is still found.
- **Per message**: `opencode run --standalone --format json --thinking --auto -m <model> [-s <thread>]`, the message
  on stdin. Its config goes in `OPENCODE_CONFIG_CONTENT`: `instructions` (the imports of the folder's CLAUDE.md, a
  file with Harness's notes and the skills catalogue), the MCP servers, and, for a short internal call only, the
  permission denials of `only_kinds`. Nothing else is written: no rule, no switch.
- **Threads**: the map `threads.json`; a session gone from its database = lost (`thread_alive`). Interrupt = SIGTERM
  to OpenCode itself.
- **Models**: any `provider/model` whose provider's key is selected (`PROVIDER_KEYS`); default
  `openrouter/openrouter/free`. Cost reported for each step (`spend`: past `spec.budget_usd` the turn is interrupted,
  `stop_reason: "budget"`).
- **Left as it is**: its own scheduler, its image and video tools, its cache warming.
- **Declared**: no approvals, "Add to task", side question, plan mode, pictures, sub-agents, effort levels, questions
  to the user (`ask_user: false`); an agent's own rules refused (`guard: none`); rules only in Sandbox mode (section 4).

### 6.4 Codex (`beta`, `engines/codex.py`)

- **Program**: `@openai/codex` `PIN`, this platform's npm package only (`--ignore-scripts`) under
  `<state>/engines/codex/npm`; binary `node_modules/@openai/codex-<plat>/vendor/<rust triple>/bin/codex`
  (`MAXXING_CODEX_BIN` in tests).
- **Per message**: `codex exec -C <cwd> --json --skip-git-repo-check --dangerously-bypass-approvals-and-sandbox
  -c cli_auth_credentials_store="file" -c check_for_update_on_startup=false -p mx-<thread> [-m model] [--ephemeral]
  [resume <thread>] -`, the message on stdin (`--ephemeral` for a one-shot call). Harness's thread id -> Codex's
  `thread_id` in `<state>/engines/codex/threads.json`. Codex runs in full access: the walls, when the turn has some,
  are Harness's.
- **Profile** `$CODEX_HOME/mx-<thread>.config.toml` (0600, written by `setup`, removed at the process's end):
  `developer_instructions` (folder `CLAUDE.md` + imports + appended prompt + skills catalogue + MCP note),
  `mcp_servers.<name>` (7.3), `model_reasoning_effort`, the OpenRouter `model_providers` entry for `openrouter/...`.
  Nothing of it on the command line. `$CODEX_HOME/config.toml` (written when missing) holds only the file credential
  store (a server has no keyring) and `check_for_update_on_startup = false` (the version is pinned). Everything else
  (its memories, apps, plugins, web search) is left as Codex has it.
- **Events** (`exec --json`) -> protocol: `thread.started` (then `init`), `item.started` / `updated` / `completed` of
  commands, MCP tools, web searches, file changes and todo lists -> `tool_use` at once (running card) then
  `tool_result`; `agent_message` -> text (held until the next item so it carries its usage); `reasoning` -> thinking;
  `error` items ("Reconnecting… 2/5") are notices, the last one the error when Codex gives up without `turn.failed`.
  Exit 1 with nothing printed: its `Error: …` line (`no rollout found for thread id` = a lost thread, 3.1).
- **Tokens, model, context** (`codex.Rollout`): read from Codex's own record of the thread
  (`$CODEX_HOME/sessions/YYYY/MM/DD/rollout-*-<thread>.jsonl`, tailed while the turn runs): `turn_context.model` = the
  model that answered, `token_count.info.total_token_usage` = the thread's totals (the turn = the difference),
  `last_token_usage` = the last model call (its `input_tokens` hold the cached ones, `output_tokens` the reasoning
  ones: neither is added again), `model_context_window`. Without a rollout (a one-shot call): `turn.completed.usage`.
- **Sign-in**: `CODEX_HOME=<state>/engines/codex/codex-home` (never `~/.codex`). ChatGPT plan: `codex login
  --device-auth` (`codex.login_device(timeout)`: the URL and the code to enter, killed after 15 minutes or by
  `login_cancel`; `login_error` says what to do when the code expired or "Device code authorization" is off in ChatGPT
  -> Settings -> Security); else the OpenAI key selected (`OPENAI_API_KEY` -> `CODEX_API_KEY`); or an `openrouter/...`
  model with the OpenRouter key. `signed_in()`: an `auth.json` with a refresh token or a key, accepted by `codex login
  status`, and no turn refused for the sign-in since (`mark_signed_out`). Codex refreshes its token itself; a refresh
  lost to a race shows as "refresh token already used" and the sign-in is asked again.
- **Steer / Stop**: SIGINT to the Codex process itself (inside the sandbox too: `helper.engine_pids`), which records
  the turn as aborted and exits; its group is killed after `GRACE_S` if it is still there. The next message resumes
  the thread.
- **Budgets**: refused when the turn cannot be priced (`Driver.can_price`: a ChatGPT plan, paid by the month, or a
  model without a list price).
- **Declared**: no approvals, plan mode, "Add to task", side question, sub-agents, questions to the user; an agent's own
  rules refused (`guard: none`); rules only in Sandbox mode (section 4), which needs bubblewrap; no pictures.

### 6.5 Kimi Code (`beta`, `engines/kimi.py`)

Moonshot AI's CLI (`@moonshot-ai/kimi-code`, pinned, a Node.js program: Node 22.19+), driven over ACP (`kimi acp`,
`engines/acp.py`). Tried with real turns through OpenRouter: text, thinking, tools, the folder's memory, a resume,
an interrupt then a resume, a lost session, an MCP server.

- **Why ACP**: `kimi -p` takes the message on its command line (visible in `ps`, 128 KiB at most) and its
  `stream-json` says neither usage nor a session id before the end.
- **A home per thread** (`KIMI_CODE_HOME` = `<state>/engines/kimi/homes/<thread>`): Kimi reads one global `AGENTS.md`
  from its home, so each Harness thread has its own (instructions, sessions); an ephemeral turn's is removed.
- **Model by environment** (`KIMI_MODEL_NAME`, `_PROVIDER_TYPE=openai`, `_BASE_URL`, `_API_KEY`): nothing is written
  to a config file, the key included. `models: "provider"`, `PROVIDERS = ("openrouter",)`.
- **Mode `yolo`** (it asks nothing); a short internal call keeps the default mode and every permission request is
  refused (its read tools do not ask: they still run).
- **Off**: its self-update, its telemetry, its own scheduler (`KIMI_DISABLE_CRON`: a run lasts one message).
- **Declared, not guessed**: `cost: "none"` (ACP carries no cost: a budget is refused), the turn's `usage` is the
  context it ended with (`usage_update`).
- **Not done**: the Kimi account sign-in (`kimi login`, a device code: the shape of `login_device`), a Moonshot key
  (a `KEY_PROVIDERS` entry and `KIMI_MODEL_PROVIDER_TYPE=kimi`), effort levels, images.

### 6.6 DeepSeek Harness (`beta`, `engines/deepseek_harness.py`)

DeepSeek's `dsh` (`@deepseek-ai/dsh`, pinned; DeepSeek calls it a developer preview), one `dsh headless --json` per
message, the message on stdin: the helper style of the template. Tried with real turns through OpenRouter: text,
thinking, tools, the folder's memory, a resume, an interrupt then a resume, a lost session.

- **Node.js**: dsh needs Node 24.9+. `node()` is the engine's own download (`<home>/node`), else the server's when
  recent enough; `install()` downloads the official build `NODE_PIN` (SHA-256 checked against the published
  `SHASUMS256.txt`) when neither exists. About 1.3 GB installed.
- **A home per thread** (`DSH_HOME`): its sessions, `AGENTS.md` (its instructions) and `cordis.patch.yml`, a config
  patch with one provider route on the provider's OpenAI-compatible API (`apiKeyEnv`: the key stays in the
  environment) and that route's model as `agent-default-model`.
- **Its own sandbox and approvals are off** (`--permission-mode danger-full-access --approval-policy never`): the
  walls are Harness's; a short internal call runs `read-only`.
- **Events**: `session` (its id), `text` / `thinking` / `tool_call` / `tool_result`, `status` `step_end` with the
  step's tokens (one `usage` per step, said before the step's content), `final` (`reason.kind` `completed` | `error`).
  An unknown `--session-id` is an `error` line before anything else: kept out of `init` (`seen`) so the thread is
  reported lost.
- **Cost**: `estimated` from the tokens at list prices (`engines/pricelist.py`).
- **Not done**: MCP servers (`mcp: False`: its MCP client is configured by plugins, not tried), the DeepSeek account
  and a DeepSeek key, effort levels, images.

### 6.7 Five more ACP agents (`beta`)

All built on `engines/acp.py` like Kimi Code, each tried with real turns (the folder's memory, a shell command, a file
written, a resume, a lost session, an interrupt then a resume, an MCP server, a provider error). A home per thread,
the key and the model by environment (nothing written), "ask nothing" only for a real turn, self-update and telemetry
off, `cost: "estimated"` (tokens at list prices). **None has its vendor's subscription sign-in yet**: not tried, so
not offered (`auth: ["api_key"]`).

| Engine | CLI (pinned) | Runs with | Asks nothing by | Tokens said | Its own |
|---|---|---|---|---|---|
| `qwen` Qwen Code | `@qwen-code/qwen-code` (npm, Node 22+, 300 MB), `qwen --acp` | OpenRouter (`OPENAI_*`) | mode `yolo` | per model call (`_meta.usage` of a chunk) | `settings.json` in its home: one instructions file (it would read CLAUDE.md, AGENTS.md and QWEN.md at once), MCP tools listed at once, no auto-memory; `QWEN_CODE_NO_RELAUNCH` (it would start a child of itself) |
| `copilot` GitHub Copilot CLI | `@github/copilot` (npm, 225 MB + 330 MB unpacked once in a shared cache), `copilot --acp` | OpenRouter ("bring your own key": `COPILOT_PROVIDER_*`), no GitHub sign-in | option `allow_all` | per turn (prompt reply) | every `GITHUB*` / `GH_*` / `COPILOT*` variable removed; reads the folder's CLAUDE.md, imports and skills itself (`memory: "native"`: only the rest is written to its instructions); no tool name on the wire (`name_of` from the input's fields); its notices are chunks without a message id; an ephemeral call opens in an empty folder; proprietary licence (installed from npm, unmodified) |
| `vibe` Mistral Vibe | `mistral-vibe` (PyPI, Python 3.12+, a venv of its own by `uv` or the system Python, 450 MB), `vibe-acp` | OpenRouter (`VIBE_PROVIDERS` / `VIBE_MODELS` as JSON) | mode `auto-approve` | per turn (prompt reply) | MCP tools behind its own search (`search_tool_functions`, kind `other`); relative file paths made absolute; a provider that never answers is waited for 12 minutes (its timeout) |
| `grok` Grok Build | `@xai-official/grok` (npm; `install()` decompresses the program once, 200 MB, shared), `grok agent stdio` | OpenRouter (`XAI_API_KEY` + `GROK_*_BASE_URL`) | flag `--always-approve` | per turn (prompt reply `_meta.usage`), no context size | an unknown model is answered by another one: refused after `session/new` (`currentModelId`); MCP tools through `use_tool` (translated to `mcp__<server>__<tool>`); an unknown session is "Path not found." with `data.code`; its log keeps the key's last characters: removed after each run |
| `antigravity` Antigravity | Google's release file (a static program, sha512 pinned per platform, 271 MB), `agy acp` | a Gemini API key (provider `gemini`, `GEMINI_API_KEY`); Gemini models only | flag `--dangerously-skip-permissions` | per turn (prompt reply) | `AUTH = "gemini-api-key"`; data moved by `--gemini-dir` (HOME untouched); `session/set_model` after every new or loaded session; a model call that failed is an answer starting with its warning sign; priced as `google/<model>` without the thinking level |
| `unharnessed` Unharnessed | GitHub release `vscode-v0.0.10` (a static program and its kernel sources, sha256 pinned per platform, ~120 MB; `install()` also builds its Python kernel with `uv`), `unharnessed --mode acp --offline` | any key provider of `PROVIDER_NAMES` (`--provider` / `--model`, the key in its usual variable) | none: it never asks | context size only (`session_info_update._meta.unharnessed.usage`), cost `none` | one tool, `Python cell` (kind `shell`, `code` -> `command`, no paths); `UNHARNESSED_CODING_AGENT_DIR` = the thread's home, instructions in its global `AGENTS.md` without the folder's CLAUDE.md (`helper.instructions(own=False)`: it reads that and its parents' itself, `--no-context-files` is ignored in ACP mode); kernel venv shared; an unknown session is a JSON-RPC error |

**Maxxing Code** (`maxxing_code.py`, `maxxing-code acp`) is built on `acp.py` too, with differences worth knowing: it is a
single binary installed by its own script into `~/.local/bin` (`install()` runs `https://maxxing-code.com/install`)
and updated by `maxxing-code update`, so `info()` reports as `pinned` the tested version only until a newer one is
installed; it accepts every key provider of `providers.KEY_PROVIDERS` (Harness's `gemini` is its `google`:
`cli_model`); the model, the permission mode and the effort go in `_meta["maxxing-code"]` of `session/new` /
`session/load` (the turn's mode as its own: `default`, `accept-edits`, `plan`, `bypass`; `bypass` inside Harness's
walls; `default` for a short internal call, which opens in an empty folder; effort `low` to `max`, `xhigh` read as
`high`); each `usage_update`
carries the tokens and dollars of one model call in `_meta["maxxing-code"]` and the prompt's reply the turn's total
(`cost: "reported"`); `rules: "native"` and `memory: "native"` (it reads CLAUDE.md, imports, every level above and
`.claude/skills` itself; Harness's skills folder is linked into its home when it is not `~/.claude`; `MAXXING.md` of
the home holds only the turn's own instructions). Its home per thread (`MAXXING_CODE_HOME`) gets a `settings.json`
before each message: the deny rules, the allow rules (`tools_free` and the policy's `allow`; none in plan mode, where
they would come before the mode), and the session's folder in `trustedFolders` (its `.maxxing/tools/` custom
tools load only in a trusted folder) unless a rule names the shell (a custom tool runs a command no shell rule sees);
and an `agents/` folder with the topic's agents (`TurnSpec.subagents`) as its sub-agent types (`agent_files`: tool
lists as its tool names, a `provider/model` model only). An unknown session is `No session <id>`.

It is the ACP engine at the level of Claude Code (all of `acp.py`'s optional parts on): `IMAGES` (the attached
pictures inside the turn's folder go as image blocks of the prompt, `acp.Turn.pictures`), `INJECT` (a message written
during the turn is a second `session/prompt`, read before its next model call; the pipe is closed only once its reply
came), approvals (with `TurnSpec.approval_tool`, a permission request goes to Harness's approval files with
`approval_mcp.ask`, in a thread of its own, and the approval server is not given to the agent; without it, a mode that
asks gets "reject"), questions (`answer-<n>` options: asked the same way, the answer being the option the user names
in the reason of a Deny, by label or number; without approvals "cancelled", and it decides by itself) and plan mode
(its "Ready to code?" request, kind `switch_mode`, ends the turn: the plan becomes the answer, the request is
cancelled and the turn too, read as finished; the user validates in Harness and the next message runs in the
session's mode) and the side question (`FORKS`: `HelperEngine.fork_ask` runs an ephemeral plan-mode turn with
`TurnSpec.fork` = Harness's thread; the helper finds the engine's session of that thread, `setup` copies the thread
home's `sessions/` into the call's own home, the Turn opens it with `session/fork`, and the call's home is removed
after: the thread is never written; an installed version older than `FORK_SINCE` (0.6.0) gets an error saying to
update).

Google's terms for Antigravity (read on 1 December 2026) allow a client to drive the unmodified CLI over ACP and
forbid extracting its sign-in tokens, proxying its models and pooling accounts: to read again before a Google account
sign-in is added.

### 6.8 Not planned

Cursor CLI: it serves ACP, but only with a Cursor account (no key of another provider), so it could not be tried.

## 7. What every engine shares

Services of Harness that sit next to the engine and work the same whichever one is active.

### 7.1 The workspace format is Harness's

`CLAUDE.md` and `memory.md` (with `@memory.md` imports) and `.claude/skills/*/SKILL.md` are the workspace's own names
for instructions, memory and skills, at every level, whatever engine runs. An engine that reads them natively (`CAPS`
`memory: native`) gets them by itself; every other engine has them injected by its helper (`memory: injected`:
`helper.imported_files`, and the levels above the folder go with the turn unless `Engine.loads_upper_memory`). An
agent's tool rules (`tools`, `rules` in `agent.json`, a topic's "Always allow" list, the `claude_deny` setting) are
stored in one syntax, parsed by `engines/rules.py` (2.3); nothing was migrated, which is why `claude_deny` keeps its
name.

### 7.2 Skills (`engines/skills.py`)

`skills.catalogue(cwd)`: the SKILL.md files of Claude Code's `skills` folder, then of `.claude/skills` in every folder
from the workspace down to `cwd` (the nearer wins on a name), as a short list (name, description, path; at most 120)
appended to the engine's instructions (Codex `developer_instructions`, OpenCode's instructions file). The engine reads
a SKILL.md when a task matches, as Claude Code does.

### 7.3 MCP servers (`engines/mcp_bridge.py`) and the MCP store

**The MCP store.** Harness's list of MCP servers (Settings -> MCP, `maxxing mcp`), their state and their OAuth sign-ins
are kept behind one interface, `engines.mcp_store()`: the module of the first engine that has a `mcp_store()` function
(`McpUnavailable`, with the reason, when none does: a call fails, never an empty list). Today that is Claude Code's own
configuration (`engines/claude_mcp.py`, reached by `claude_code.mcp_store()`), the one list of servers for every
engine, so a server signed in once is signed in for all. `maxxing/mcp.py` and `maxxing/mcp_auto.py` are the store
itself (importing them gives it). Another store must provide what the rest of Harness calls: `servers()`,
`add(name, spec, where)`, `remove(id)`, `check()`, `overview()`, `export()`, `restore(items)`,
`on_workspace_change(change)`, `login_start` / `login_finish` / `login_cancel`, `oauth_tokens()` (the valid tokens by
server name and URL), `McpError`, and `auto` (the part that chooses the servers of a turn: `plan`, `candidates`,
`resolve`, `record_used`...). Nothing else may read or write a vendor's file for this.

`mcp_bridge.servers(spec, cwd, engine)` -> Claude Code configs: those of `spec.mcp_configs` (Harness's own servers;
with `mcp_auto`, the servers chosen for the turn), plus, when the turn is not `spec.mcp_strict`, every server Claude
Code would load in the folder. `${VAR}` / `${VAR:-default}` are expanded from the turn's environment (the Keys vault).
An http/sse server without an `Authorization` header that has an OAuth token in Claude Code's `.credentials.json`
gets `Authorization: Bearer` while the token is valid (> 60 s left); an expired one is not passed, marked in
`<state>/engines/mcp-auth.json`, named in the instructions (`mcp_bridge.note`) and shown by `GET /api/mcp`
(`engine_auth`) as "To reconnect for <engine>". `helper.servers_of(run)` translates them (`helper.translate`); an
agent's forbidden servers are left out (`sandbox.mcp_allowed`). Codex's helper writes no secret anywhere: header values
go in its environment as `MX_MCP_<n>_H<i>`, named by `mcp_servers.<k>.env_http_headers`; a stdio server's env values as
`MX_MCP_<n>_<NAME>`, renamed back by a `/bin/sh -c` in front of its command. Inside the walls, local servers run
outside them (A.7).

### 7.4 Cost

An engine that reports no dollars gets an estimate (`cost: "estimated"`): Codex prices its tokens at the list prices of
OpenRouter's public catalogue (`openai/<model>` or the OpenRouter model; fresh input, cached input and output priced
apart), cached a day in `<state>/engines/codex/prices.json` (`MAXXING_CODEX_PRICES_URL`, a `file://` URL in tests); an
unknown model costs 0. The model priced is the one that answered (Codex's record of the turn). On a ChatGPT plan (paid
by the month) the figure is a shown estimate, but **a budget is refused** there (`can_price`): what the turn costs
cannot be known. With a priced model on a key, an agent's budget is enforced (`Turn.spend` with this turn's cost,
checked every second while Codex works). A turn that ends without a reported cost (killed, crashed) is priced from its
tokens by `Engine.estimate_cost(model, usage)` (`agent_cost`; 0.0 when the engine has no price list). A budget (an
agent's daily limit, `TurnSpec.budget_usd`) needs a cost: `engines.unsupported(budget=True, model=)` refuses it when
`CAPS` `cost` is `none` or the driver says it cannot price the model. A helper reports **the cost of the turn**
(`cost_usd`), never a thread's running total (only Claude Code does: `thread_cost_total`, 2.1).

`engines/pricelist.py` is the same price list for any engine (`pricelist.cost(model, usage)`, the catalogue's model
id, cached a day in `<state>/engines/prices.json`, `MAXXING_PRICES_URL` in tests): an engine that says tokens calls it
at each model call and passes the running cost to `Turn.spend`. A failed fetch is written in the same file (`failed`,
also `direct.json`): the next helper process does not ask the network again for `RETRY_S` (10 min). Codex still has
its own copy.

### 7.5 The installer

`install.sh` asks which engine runs the sessions (`choose_engine`: Claude Code recommended, Codex, OpenCode; `ENGINE=`
without a terminal, default `claude-code`; a re-run keeps the configured `engine`). Claude Code is installed in every
case (the reference engine). Another engine: step "Engine (<id>)" = `maxxing engines install <id>` then `maxxing
engines use <id> --before-sign-in`; the web onboarding's "Connect" step shows that engine's panel and Settings ->
Providers.

### 7.6 Bumping a pinned version

Engines move fast (OpenCode: ~15 releases a month, renamed tools and permissions; Codex: weekly). For each bump: read
the release notes, run a real turn (text, a tool, a resume, an unknown resume, an interrupt, a provider error) with
`MAXXING_STATE=/tmp/…`, compare its JSON (and, for Codex, its rollout file: `turn_context`, `token_count`) with the
fake's shapes, update the fake and the translation (`Turn.on`) if a tool, a field or an error text was renamed, run
`tests/test_engines.py` and `tests/test_engine_conformance.py`, then move `PIN`.

## 8. What is still engine-specific outside the gateway

Not everything is behind the contract yet. `server/tests/engine_boundary.json` lists, file by file, the places outside
`server/maxxing/engines/` and `web/src/engines/` where the pattern of the boundary test matches (an id or a module of
a shipped engine, a CLI word, a tool name, an environment variable, a vendor file), each file **with the reason** it is
still there (`{"n": places, "why": "..."}`): the file itself is the reference, the test refuses a line without a
reason, and the count may **only go down** (section 1, the boundary rule). The ids and modules are read from
`engines.SHIPPED`, so a new shipped engine is covered without a change to the test.

Today: **62 places in 30 files**, in four families:

| Family | Places | What it is | What to do |
|---|---|---|---|
| Not the engine | 19 | a word the pattern cannot tell apart: `kind: "claude"` (the stored name of a prompt job), `claude` as a program of the dependency list or a folder name, `claude-code` as an agent to IMPORT from, `ANTHROPIC_API_KEY` as a provider's variable, names in a deny list of environment variables | nothing; renaming the stored job kind would need a migration of every installation's jobs |
| Harness's rule syntax and old names | 17 | agent templates and rules written with the reference engine's tool names (`WebFetch`, `Bash(curl:*)`), rules saved before kinds existed, the labels of the rule kinds in an agent's settings | the syntax is Harness's documented format (section 7.1); the labels could become kind names |
| Claude Code's account, outside the gateway | 16 | `claude_auth.py`, `claude_models.py`, `claude_update.py`, `api/claude.py`, `approval_mcp.py`, and two callers (`crons.py`, `health.py`) that read its environment directly | move the modules under `engines/` and the callers behind the driver (`account()`, `account_env()`): a file move, to do when no other branch edits them |
| Others | 10 | journals written before the contract (`total_cost_usd`), the default engine's id and two comments in `config.py`, a sign-in path hidden from sessions, the prefixes of MCP tool names, one tool title | stays (old data must still be read) |

Reducing the list is welcome work: move the knowledge behind a method of `contract.Engine` or a module name read from
the registry, then `cd server && uv run python tests/test_engine_boundary.py --write` (the reasons are kept; a new file
gets an empty one, which the test refuses until it is written) and commit `engine_boundary.json`.

## 9. Accounts

An engine that signs in to a SUBSCRIPTION can hold several of them (Settings -> Providers): the user adds, names,
switches and removes accounts, and may let Harness switch by itself at the usage limit. The store and the switch are
`engines/accounts.py`; the engine module only says what its live credential is. Two functions make an engine "support
accounts" (`accounts.supported`), two more are optional:

| Module function | |
|---|---|
| `account_capture() -> dict \| None` | the live subscription credential as an opaque dict, None when not signed in with a subscription (an API key is none). Read often: no network, no side effect |
| `account_apply(cred) -> None` | make `cred` THE live credential and leave exactly one (write the file atomically, mode 0600 - `accounts.write_private`; set or clear the secrets that would win over it); forget what was seen with the other account (quota files, sign-in check) |
| `account_same(a, b) -> bool` | optional: do they belong to the same person? Default: equal dicts. Give it when the engine refreshes its tokens IN PLACE in a file shared by all accounts (Codex, Claude Code): a turn of the previous account then rewrites the file after a switch, and `ensure` recognizes whose tokens it holds, keeps them in that account's copy and puts the active account back |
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

## Appendix A. Harness's walls (`engines/sandbox.py`)

Reference for how the walls of an engine with `sandbox: "harness"` are built. Nothing here is needed to write an
engine; it is for whoever maintains the walls.

### A.1 What is walled, and when

Claude Code's sandbox only wraps its shell commands; an engine without one is wrapped whole by its helper
(`sandbox.popen` instead of `subprocess.Popen`, with the `Box` of `sandbox.prepare(spec)` in `run.box`). The walls come
from the turn's `Policy` (2.3) plus the forbidden tools (4.1): `sandbox.walls_of(spec)` -> `{deny_read, allow_read,
write, deny_write, domains, no_web_tool, mcp_off, outside}`, or **None when the policy is not `walled`**: a turn
outside Sandbox mode has no walls at all, and what an agent forbids there is refused, never half applied. `prepare`
refuses a walled turn with the way to fix it (`maxxing agents sandbox-setup`) when bubblewrap or `socat` is missing or
the processor is neither x86-64 nor ARM64 (`sandbox.ARCHES`). Inside, the engine runs in full access (Codex
`--dangerously-bypass-approvals-and-sandbox`, OpenCode `--auto`): nothing is retried outside, so a topic's Sandbox
needs no approval tool (the runner adds it only for a `native` sandbox).

### A.2 The mounts

bubblewrap with `--cap-drop ALL` (no mount, no ptrace), new pid / ipc / uts / cgroup namespaces, `--die-with-parent`,
its own `/proc` (the server's processes and their environment are invisible), `/dev`, `/sys` read only and `/run`
masked (no systemd, D-Bus or Docker socket). Then, in order: `--ro-bind / /` (`--bind / /` when only the network or MCP
is walled); a private `/tmp`; the `write` folders read-write; `deny_read` hidden (tmpfs on a folder, `/dev/null` on a
file; globs expanded); `allow_read` re-bound read only; `deny_write` re-bound read only; the engine's own folder
(`<state>/engines/<id>`) read only but the folders it keeps its running data in (`sandbox.OWN_RW`: `codex-home`, `home`,
`cache`, made by `setup` before the turn) and its thread's home (`homes/<thread>`, `helper.thread_home`); in those, what
it loads at its next start stays read only or missing (`sandbox.OWN_RO`, A.3): its program, Harness's files and the
other threads' homes are not written.

### A.3 What stays read only, and what is sealed

`sandbox.PERSIST`, one list, stays read only even where writing is allowed: whatever would run later outside the
sandbox (`/etc`, `/usr`, `/boot`, `/var/spool`, the package and systemd state, shell start-up files, `~/.ssh`,
`~/.gitconfig`, `~/.npmrc`, `~/.config/{git,systemd,autostart,environment.d}`, `~/.local/bin`, `~/.claude.json`;
Harness's code, state, extensions and engines, the `.claude` / `.mcp.json` / `.maxxing.json` / `agent.json` of topics
and agents, the `.git/hooks` and `.git/config` of clones).

An entry that **does not exist yet** is sealed too, so a turn cannot create it for a later session outside the Sandbox
to load: a missing `~/` entry keeps its folder read only and its other entries writable (`SEAL_HOME`); a missing
workspace entry (`sandbox.holes`, `Holes`) is bound over read only for the turn, and the empty mount points are
removed when it ends. Their paths are written to a ledger (`<state>/engines/holes/<pid>-<n>.json`) before the turn
starts; the next walled turn (`sweep_stale`) removes what a killed helper left, only while it is still empty.
The engine's own folders follow the same idea (`sandbox.OWN_RO`, `own_ro`): what the engine loads at every start,
also for a later turn outside the Sandbox, stays read only, and is kept missing (`Holes`) when it does not exist yet -
Codex's `CODEX_HOME` `config.toml`, `*.config.toml` (only when there: Harness rewrites a thread's profile before each
start), `managed_config.toml`, `requirements.toml`, `.env`, `AGENTS.md`, `AGENTS.override.md`, `hooks.json`, `hooks/`,
`rules/`, `skills/`, `plugins/`, `memories/`, `prompts/`, and OpenCode's `home/config`. The rest of `CODEX_HOME` stays
writable: Codex keeps its data next to those files (`sessions/`, its sqlite databases and their `-wal` / `-shm`
files, `auth.json` refreshed by the sign-in, `history.jsonl`, `shell_snapshots/`, `.tmp/`); its own `skills/.system`
is not refreshed during a walled turn. OpenCode's `home/data`, `home/state` and `home/cache` stay writable: no start
file there, but the tools and packages OpenCode downloads into them (`data/opencode/bin`, `cache/opencode`) are not
covered.
Known limits: clones deeper than `topics/*/*` are not covered; with no writing wall `/tmp` is the server's; without
capabilities, files of other system users become unreadable inside.

### A.4 The filter

A launcher (`SECCOMP_EXEC`, `python -I -S`) sets `no_new_privs` and a seccomp filter (`socket(AF_UNIX)` and
`io_uring_setup` -> EPERM, x32 refused, a foreign ABI killed) and execs the engine, after `socat` is already
listening: no local service can be asked to run something outside.

### A.5 Network

`domains` None = the server's network. A list = `--unshare-net` and a CONNECT / plain-HTTP proxy of the helper
(`sandbox.Proxy`, allow-list of host names, `*.example.com` allowed) on a unix socket, exposed by `socat` on
`127.0.0.1:3128` with `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY`. The allow-list = the agent's domains + the engine's
`API_DOMAINS` (OpenCode: OpenRouter, Anthropic, OpenAI, models.dev, opencode.ai; Codex: OpenAI, ChatGPT sign-in,
OpenRouter) + the hosts of remote MCP servers (`sandbox.mcp_hosts`); only CONNECT to port 443 and plain HTTP to port
80. An MCP server the agent may not use is never handed to the engine.

### A.6 Policy rules as walls

The `read(path)` deny rules ("Protect the secrets", `sandbox.protected`) become hidden files; the `edit(path)` /
`write(path)` deny rules (`sandbox.unwritable`) become files re-bound read only. A file that does not exist yet cannot
be mounted read only: `sandbox.Created` lists what exists before the turn and `sweep()` takes away, after it, any file
the turn created where the policy forbids writing - moved to `<state>/engines/swept/`, never deleted (nothing tells it
from a file the owner created there meanwhile) - and the session says which, and where it went. `sandbox.unreadable(path, policy)` answers
for what a helper reads itself, outside the walls. A rule no wall can express is never dropped: the turn is refused
(`unenforceable`, 4.1).

### A.7 `maxxing` and MCP servers inside the walls

**`maxxing`** (`sandbox.CliRelay`): as a plain `maxxing …` does in Claude Code's sandbox (`excludedCommands`), it runs
outside the walls. Every `maxxing` of the turn's PATH is covered by a read-only client (`CLI_SHIM`, stdlib) that
connects to `127.0.0.1:$MX_CLI_PORT`, exposed by `socat` on the relay's unix socket. The relay, in the helper (so in
the turn's unit), checks the sandbox's token (`MX_CLI_TOKEN`, only in the engine's environment), then runs the real
`maxxing` with the turn's environment and folder and streams stdin / stdout / stderr / the exit code (frames: kind byte
+ 4-byte length). The agent guard finds the turn by its cgroup, as for Claude Code. **The relay has no allowlist of
sub-commands**: it checks the token, the number of arguments (`CLI_ARGS_MAX`) and that they are strings; what limits
the command is the turn's own environment and the agent guard.

**MCP servers**: Claude Code starts its own outside its sandbox; an engine starts them itself, so inside. The helper
makes the relay before the engine's config (`sandbox.make_relay`), and `helper.servers_of` gives the engine, for each
local server, the shim instead (`relay.add_mcp`): the relay starts only a server registered for the turn, with the
turn's environment plus the server's own (its secrets never reach the engine's environment). So `npx` servers, the
Harness Browser's "take over" and the Browser / Devices tools of an agent work as on Claude Code. Remote servers are
reached by the engine: their hosts join the proxy's allow-list.

### A.8 Tests

`MAXXING_SANDBOX_WRITABLE` (colon-separated folders) adds writable folders (the fake CLIs' records);
`tests/test_engine_sandbox.py` runs real walls where bubblewrap exists.
