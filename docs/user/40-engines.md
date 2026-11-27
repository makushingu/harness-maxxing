---
section: Using Harness Maxxing
---
# Engines

An engine is the coding agent that runs your sessions. **Claude Code** is the default and does everything Harness
offers. With **Engines** on, a session can run on another one instead - today **OpenCode** (preview), an open
source coding agent that works with any model of any provider: OpenRouter (free models included), OpenAI, Mistral,
Google, DeepSeek, a local model... with that provider's API key.

Off (the default), nothing changes: every session runs Claude Code.

## Settings -> Engine

Every engine is set up in the same place, **Settings -> Engine**:

- **Other engines**: the switch (also in Settings -> Features, or `maxxing engines enable`). Off, the page only
  shows Claude Code, as before.
- A **selector** (Claude Code, OpenCode, Codex): the panel of the engine chosen, with **Use for new sessions** (or
  *Default*) and its own settings:
  - **Claude Code**: the sign-in (subscription token or API key), its default model, short titles, its automatic
    updates. Keep it signed in even if another engine is your default: it also writes the titles and summaries,
    runs the agents and Jarvis, and the turns another engine cannot do.
  - **OpenCode**: **Install** (Harness downloads the version it was tested with, about 260 MB, and keeps its data
    apart from yours), its **model** written `provider/model` (for example `openrouter/openrouter/free`,
    `openai/gpt-5`, `mistral/mistral-large-latest`), and the provider's key to add in **Settings -> Keys**, exposed to
    sessions, under the name the page shows (`OPENROUTER_API_KEY`, `OPENAI_API_KEY`, `MISTRAL_API_KEY`,
    `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`...).
  - **Codex**: planned, nothing to set yet.
- **For every engine**: the permission mode, protect the secrets, the compaction thresholds - they apply to every
  session whatever its engine.
- The **capability matrix**: what each engine does with Harness today.

**Settings -> Usage** shows the tokens and cost of each engine; the plan limits are Claude Code's (OpenCode has none:
its cost is the provider's, paid with your key).

## Choosing the engine of a session

A new session shows an **Engine** field: Claude Code or OpenCode (the default engine is preselected). A session
keeps its engine for its whole life; changing the default never moves an existing session. Its composer shows the
engine's **model picker** instead of Claude's: search a model, free ones (`:free`) first, or keep the engine's default;
only the models of providers whose key is in Settings -> Keys are listed.

## What each engine does

**Settings -> Engine** shows the full matrix. In short, with OpenCode today:

| | Claude Code | OpenCode (preview) |
|---|---|---|
| Sign-in | Claude plan or API key | API key of any provider |
| Conversation, tools, files, Changes view | yes | yes |
| Memory (CLAUDE.md, memory.md) and skills | yes | yes |
| MCP servers (Harness Browser, Devices, Settings -> MCP) | yes | yes |
| Steer (interrupt and redirect) | yes | yes |
| Add to plan during a turn, side question | yes | no (the buttons are hidden) |
| Plan mode, Ask and Sandbox permission modes, approvals | yes | no |
| Cost | in dollars | in dollars |
| Plan usage limits, effort levels | yes | no |
| Pictures attached to a message | seen | given as a file path only |
| Agents, titles and summaries | yes | stay on Claude Code |

What an engine cannot do is never done without its protections: an agent's conversation, plan mode, or a topic in
**Ask** or **Sandbox** mode runs on **Claude Code** instead, and the session says so ("This turn runs on Claude Code:
OpenCode cannot do ..."). OpenCode works in full access, like Claude Code's default mode: it can run any command on
the server.

Each engine keeps **its own thread** of the session: when a turn runs on Claude Code instead (or Engines is switched
off), Claude Code does not know what OpenCode said before, and the session says so; the history stays displayed, and
the next OpenCode turn goes on with OpenCode's own thread where it was.

## Good to know

- Each provider has its own terms, prices and limits; free models are slower and less reliable.
- A model that is not good at using tools makes a poor coding agent: prefer the models made for agents.
- Codex (OpenAI) is planned: its column of the matrix (greyed) is what it will aim for. Gemini models are available through OpenCode with a Google key.

## From a terminal

```
maxxing engines list                        the matrix, what is installed, what is missing
maxxing engines install opencode
maxxing engines model opencode openrouter/openrouter/free
maxxing engines model claude-code sonnet    every engine's default model the same way
maxxing engines default opencode            (or claude-code)
maxxing engines enable | disable
```
