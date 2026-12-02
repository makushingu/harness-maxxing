# Engine template: a loop of your own

A starting point for an engine that has **no vendor CLI**: you write the agent loop, it calls a model through an API,
and Harness runs it like any other engine. Read `docs/dev/ENGINES.md` first (section 2 the contract, section 5 the
steps); the other template, `../engine-template/`, is for a CLI you drive.

| File | What it is |
|---|---|
| `engine.py` | the module Harness loads: id, `CAPS`, how to start the loop (`Turn.argv`), what its JSON lines mean (`Turn.on`), the price table, the environment it gets (`setup`) |
| `loop.py` | the loop, stdlib only: chat completions with tool calls, three tools (shell, read, write), history on disk per thread, an interrupt, tokens reported per model call |
| `fake_model.py` | the model of the tests: a function the loop calls instead of the network |
| `conformance.json` | how the test suite drives it (see the other template's README) |

## Use it

Copy the folder to `<workspace>/engines/<id>/`, rename `acme-api` in `engine.py` and `conformance.json`, then make
the loop yours. Check it with `maxxing engines test <id>`; restart Harness; select it in Settings -> Engine. The model
and its provider are the user's choice there (`openrouter/vendor/model`); the key is the one selected in Settings ->
Providers, handed to the loop as `ACME_API_KEY`, with the provider's OpenAI-compatible URL as `ACME_API_BASE`.

## How it runs

Harness's helper starts `loop.py` once per message, as a child process **inside Harness's walls** (the same walls as
any engine's CLI): the message on its stdin, a JSON line per event on its stdout. It reads its instructions from a file
(`ACME_API_INSTRUCTIONS`, written by `setup`), its history from `$ACME_API_HOME/threads/<thread>.json`, and ends. An
unknown `--thread` is an error that says `unknown thread`; `Turn.LOST` matches that text, and Harness starts a new
thread with the conversation so far.

An interrupt is SIGINT: the handler **raises**. A blocking read of the model's answer is retried after a handler that
merely returns (PEP 475), so only an exception cuts the wait short; the loop then saves its history and exits.

## What your engine must do itself

- **The loop and its tools.** What the model may do is what your tools do. Keep their input fields as the contract
  names them once translated (`command`, `file_path`, `content`; the `TOOLS` map in `engine.py`), and the **kind** of
  each tool (`shell`, `read`, `write`...) right: Harness's journal, its UI and its rules go by kind.
- **Apply no file rule yourself.** Do not check paths, secrets or the network in a tool: the walls do it from outside
  (hidden folders are not there, read-only ones refuse writes, the network reaches only the allowed hosts). A refusal
  reaches the loop as an OS error: hand it to the model as the tool's result, as `run_tool` does.
- **No MCP**: the browser, the devices and the servers of Settings -> MCP are **not available** unless your loop
  implements an MCP client (and `CAPS["mcp"]` says so, `helper.servers_of(run)` gives the servers). The matrix says it
  and the interface greys it.
- **No approvals**: nothing asks the owner before a tool runs (`approvals: False`); the walls and the user's choice of
  the mode are the limit.
- **Cost is estimated**: a model API says tokens, not dollars. `PRICES` in `engine.py` is yours to keep right; a model
  without a price reports `cost_kind: none` (an agent's budget then cannot be enforced).
- **Keep history, bound it.** The template appends forever; a real loop summarises or truncates before the model's
  window (`WINDOW`) is full.
- **The model's errors become one `error` line** (rate limit, bad key, an answer it cannot read), with a message the
  owner can act on.

## What it gets for free

The message loop, threads and the catch-up from Harness's history when a thread is lost or the engine changes, the
queue, interrupts and Stop, the walls (the folder it may write, hidden and read-only files, the network), an agent's
budget (`spend` stops the turn), the memory files and skills (two helpers, `helper.imported_files` and `skills.catalogue`, that `setup` puts in the instructions), the sign-in
variables of other engines removed from its environment, the journal, the UI, Telegram, crons and agents.

## Test it

`fake_model.py` answers in-process: **no network** in the tests (inside the walls only ports 80 and 443 of the hosts in
`API_DOMAINS` are reachable). Its prompt words: `TOOL` writes a file, `SHELL: <command>` runs a real command,
`SLOW` waits until interrupted, `FAIL` makes the API answer 500. `MAXXING_ACME_API_FAKE` (listed in `FORWARDED_ENV`) points
the loop at it; without it the loop calls `ACME_API_BASE`. `conformance.json` says `"calls": null` (no CLI records its
invocations) and how to lose a thread (`delete:` the history files).
