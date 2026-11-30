# Engine template

A starting point to make a coding agent CLI run Harness Maxxing's turns. Read `docs/dev/ENGINES.md` first (the
contract, section 3 for the matrix, section 5 for the steps).

| File | What it is |
|---|---|
| `engine.py` | the whole engine in one module: its id, what it can do (`CAPS`), how its CLI is started (`Turn.argv`) and what its output means (`Turn.on`), its `Driver` |
| `fake_acme.py` | an example CLI (`acme-agent`) that prints JSON lines like a small coding agent; the module works with it as it is |

## Use it

In a Harness installation, without touching its code: copy `engine.py` to `<workspace>/engines/<id>/engine.py`
(`<workspace>` is `/root/maxxing` by default; the file is always named `engine.py`), rename `acme` and adapt the four
marked places (who it is, its tools, how one message runs the CLI, the driver). Restart the Harness service; the
engine appears in Settings -> Engine.

For a contribution to the product: copy it to `server/maxxing/engines/<id>.py` instead, add the id to
`engines.SHIPPED`, and follow section 5 of `docs/dev/ENGINES.md` (a fake CLI in `server/tests/`, its entry in the
conformance suite, the user page).

## Check it

```
python -m maxxing.engines <id> --version         the helper starts and prints its version
maxxing doctor                                   a module that cannot be loaded is a warning naming the reason
cd server && uv run pytest -q tests/test_engine_conformance.py
cd server && uv run pytest -q tests/test_engine_boundary.py
```

The conformance suite drops this template in a test workspace and runs it like the shipped engines (events, a tool,
a resume, an interrupt, Stop, a lost thread, the cost, a short call, `enforces()`). It runs your engine as soon as you
add a dict for it to `ENGINES` in `tests/test_engine_conformance.py` (its docstring lists the fields). The boundary
test checks that nothing outside `engines/` names the new engine.

## Declare honestly

`CAPS` lists what Harness does with the engine **today**. Every key is required, and what is `False` is greyed in the
interface and refused by the server with the reason, never run on another engine. Start low and raise a value only
when the conformance suite passes with it:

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
