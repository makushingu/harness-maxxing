# Engine template

A starting point to make a coding agent CLI run Harness Maxxing's turns. Read `docs/dev/ENGINES.md` first (the
contract, section 3 for the matrix, section 5 for the steps).

| File | What it is |
|---|---|
| `engine.py` | the whole engine in one module: its id, what it can do (`CAPS`), how its CLI is started (`Turn.argv`) and what its output means (`Turn.on`), its `Driver` |
| `fake_acme.py` | an example CLI (`acme-agent`) that prints JSON lines like a small coding agent; the module works with it as it is |
| `conformance.json` | how the test suite drives your fake: its program, the prompt words for a tool / a shell command / a slow turn, how it forgets a thread |

No CLI to drive, a model API to call yourself? Start from `../engine-template-api/` instead.

## Use it

In a Harness installation, without touching its code: copy this folder to `<workspace>/engines/<id>/`
(`<workspace>` is `/root/maxxing` by default; the engine file is always named `engine.py`), rename `acme` and adapt the four
marked places (who it is, its tools, how one message runs the CLI, the driver). Restart the Harness service; the
engine appears in Settings -> Engine.

For a contribution to the product: copy it to `server/maxxing/engines/<id>.py` instead, add the id to
`engines.SHIPPED`, and follow section 5 of `docs/dev/ENGINES.md` (a fake CLI in `server/tests/`, its entry in the
conformance suite, the user page).

## Check it

```
maxxing engines test <id-or-folder>              the conformance scenarios, one line each (ok, n/a + why, FAIL + what was seen)
maxxing engines test <id> --only forgot          only the scenarios whose name contains a word
python -m maxxing.engines <id> --version         the helper starts and prints its version
maxxing doctor                                   a module that cannot be loaded is a warning naming the reason
cd server && uv run python tests/test_engine_boundary.py    (in the product: nothing outside engines/ names it)
```

`maxxing engines test` runs your engine against your fake CLI in a temporary state and workspace (your real ones are
never touched) and needs no test tools: events, a tool, a resume, an interrupt, a lost thread (unknown to Harness, and
forgotten by the CLI itself, which proves your `Turn.LOST`), a session that goes on with a new thread and the history,
the cost, a short call, the walls, `enforces()`. It reads `conformance.json` next to `engine.py`; edit it for your fake
(the prompt words, `shell: null` if the engine has no tool that runs a command, `forget: null` if the fake cannot lose
a thread: those scenarios are then reported `n/a`, never silently skipped). Variables your engine or fake reads must be
in `FORWARDED_ENV`. In the repository, the same suite runs these templates with
`cd server && uv run pytest -q tests/test_engine_conformance.py`, plus your folder with
`MAXXING_ENGINE_CONFORMANCE=/path/to/folder`.

## Declare honestly

`CAPS` lists what Harness does with the engine **today**. Every key is required, and what is `False` is greyed in the
interface and refused by the server with the reason, never run on another engine. Start low and raise a value only
when the conformance suite passes with it:

- `status` stays `beta` for an engine you drop in; `rules` stays `sandbox` unless the engine really applies deny rules
  and an agent's rules itself in every mode (`native`: then override `enforces()` and prove it with a real run);
- `steer` needs a clean interrupt that keeps the thread; `resume` needs a thread id the CLI can go on in;
- `sandbox: "harness"` puts the CLI in Harness's walls; `plan_mode`, `approvals` and `inject` stay `False` unless the
  CLI really supports them;
- `cost` is `reported` only if the CLI says dollars, `estimated` if you price its tokens, `none` otherwise (a budget is
  then refused);
- `memory: "injected"` means your module gives the folder's `CLAUDE.md`, its imports and the skills (see
  `instructions()`); `images`, `subagents`, `ask_user` and `mcp` say what the model can really do.

An engine whose module fails to load is named in `maxxing doctor`; it never stops the others.

## Send it

Open a pull request to the `beta` branch (see `CONTRIBUTING.md`): one engine per pull request, with its fake CLI, its
conformance entry, `CHANGELOG.md` and `docs/dev/CHANGES.md` entries, and its page in `docs/user/`.
