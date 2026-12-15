---
section: Using Harness Maxxing
---
# Engine: Mistral Vibe

Mistral AI's coding agent, **beta**. Harness runs Mistral Vibe as it is; what differs from Claude Code is listed in the
box **What changes with Mistral Vibe** (Settings -> Engine -> Mistral Vibe). See [Engines](engines) for what is common to
every engine.

## Sign-in and providers

A key: **OpenRouter**'s, or **Mistral API**'s own (models named `mistral/<model>`, at its own prices). Put it in
Settings -> Keys, then choose it in Settings -> Providers. Signing in with a Mistral account is not
supported yet. **Install** in its panel downloads the version Harness
was tested with into a Python environment of its own (about 450 MB; it needs `uv`, or Python 3.12 or newer, on the
server); its data stays in Harness's own folder.

## Models

`provider/model`: Mistral's models of the provider's catalogue are listed (`openrouter/mistralai/devstral-2512` by
default), and any other model of the provider can be picked as a favourite. No effort levels.

## What works

Conversation, tools, files and the Changes view, memory, skills, MCP servers, steer, agents, the Sandbox mode of a
topic, sandboxed agents, the small calls.

## How Harness adapts it

- **Memory**: the folder's CLAUDE.md, its imports and the levels above are given as its instructions (Vibe does not
  read CLAUDE.md). Each session has its own Vibe folder, so two sessions never share instructions.
- **Rules**: Mistral Vibe runs without asking (its mode "auto-approve"), and its rules are not ones Harness relies on, so rules hold
  **inside the Sandbox only** (see [Engines](engines)): there, Harness's sandbox goes around the whole of it.
  Outside it, a session runs with full access and a note says so once per session.
- **MCP servers**: those of Settings -> MCP and Harness's own are given to it at the start of each message. Vibe lets
  the model find their tools with a search of its own first: a turn that uses one costs more tokens.
- **Off**: its sub-agents, background processes and connectors, its self-update, its telemetry.

## Limits

- **Estimated cost**: Mistral Vibe says the tokens of a turn, not dollars. Harness prices them at the list prices of
  the provider's catalogue; a model without a list price shows no cost, and a budget is then refused.
  It says what a turn used only when the turn ends: a budget is checked then and cannot stop a turn in the middle
  (a turn that went past it is said).
- **No thinking shown**: the default model does not think aloud.
- When the provider never answers a request, Vibe waits up to 12 minutes before it says so: stop the turn and send the
  message again.
- Refused with the reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add to
  task, side questions, an agent's own rules. Pictures attached to a message are given as file paths. It cannot ask
  you questions in the middle of a turn.

## From a terminal

```
maxxing engines install vibe
maxxing engines provider openrouter OPENROUTER_API_KEY
maxxing engines use vibe
maxxing engines model vibe openrouter/mistralai/devstral-2512
```
