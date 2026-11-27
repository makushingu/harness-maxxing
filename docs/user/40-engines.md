---
section: Using Harness Maxxing
---
# Engines

An engine is the coding agent that does the work: it reads your files, runs commands and answers. **One engine runs
the whole of Harness**: every session (archived ones too), agent, Jarvis, scheduled job and Telegram message, plus the
small calls Harness makes for you (session titles, summaries, commit messages). **Claude Code** is the default and does
everything Harness offers. Two others are in preview:

- **Codex** (OpenAI), with a ChatGPT plan or an OpenAI API key;
- **OpenCode** (open source), with any model of a provider you have a key for: OpenRouter (free models included),
  Anthropic, OpenAI.

## Settings -> Engine

- The **Active engine** card says which engine runs Harness and its default model.
- The **tabs** (Claude Code, OpenCode, Codex) show each engine's panel. Looking at a tab changes nothing.
- Each panel has the same blocks:
  - **Switch to this engine**: the button that moves the whole of Harness (below). It is available once the engine
    is ready; otherwise the row says what is missing (not installed, not signed in, no key selected for its model's
    provider).
  - **Program**: **Install** downloads the version Harness was tested with (OpenCode, Codex; Claude Code updates
    itself). Each engine keeps its data apart from yours, under Harness's own folder.
  - **Providers**: who it can be paid through, and whether each one is connected (see Providers below).
  - **Sign-in**: Claude Code's subscription token or API key; Codex's **Sign in with ChatGPT** (open the link shown,
    sign in, type the code: nothing to install on your computer).
  - **Models**: the **default model**, a **small model** for titles and summaries, and your **favourite models**,
    picked in the list of every model the engine can run. The chat's model menu shows the engine's own models then
    your favourites, so you never scroll through hundreds of models.
- The **matrix** at the bottom: what each engine does with Harness today.

The settings that are the same for every engine live elsewhere: the permission mode and protect the secrets in
**Settings -> Security**, the context of conversations (compaction) in **Settings -> Memory**.

## Settings -> Providers

A provider is who the AI is paid to:

- **Subscriptions**: Claude (Claude Code) and ChatGPT (Codex). Their engine signs in to them: **Sign in** opens that
  engine's panel.
- **API keys**: OpenRouter (Claude Code, Codex, OpenCode), Anthropic API (OpenCode), OpenAI API (Codex, OpenCode). Put
  the key in **Settings -> Keys**, then **choose it** here in the provider's list. A key already named the usual way
  (`OPENROUTER_API_KEY`...) is suggested with a **Use** button, never taken by itself. The row shows whether it is
  connected and, for OpenRouter, the credits left.

Claude Code and Codex can also run **OpenRouter models**: add one to the engine's favourites (or make it its default)
and select your OpenRouter key.

## Switching engine

**Switch to this engine** first shows what will change: the sessions in plan mode, the agents and the permission
modes in use that the new engine cannot do, and whether side questions stay. Once you confirm:

- every session, agent, job and Telegram message continues on the new engine **at its next message**; nothing running
  is cut;
- the new engine **catches up**: it is given what was said and done in the conversation since it last took part
  (Harness keeps the history; a very long one is shortened in the middle). The session shows a line saying so;
- the history stays displayed, and switching back goes on with the previous engine's own thread, which also catches
  up on what it missed.

There is no hidden fallback: **what the active engine cannot do is greyed, and refused with the reason**, never run on
another engine behind your back. Change the setting (permission mode, plan mode, the agent's settings) or switch to
an engine that can.

## What each engine does

| | Claude Code | Codex (preview) | OpenCode (preview) |
|---|---|---|---|
| Sign-in | Claude plan or Anthropic key | ChatGPT plan or OpenAI key | key of a provider |
| OpenRouter models | yes | yes | yes |
| Conversation, tools, files, Changes view | yes | yes | yes |
| Memory (CLAUDE.md, memory.md) | yes | yes (given by Harness) | yes (given by Harness) |
| Skills | yes | yes (given by Harness) | yes (given by Harness) |
| MCP servers of Settings -> MCP | yes | yes (given by Harness) | yes (given by Harness) |
| Harness Browser, Devices | yes | yes | yes |
| Steer (interrupt and redirect) | yes | yes | yes |
| Add to plan during a turn, side question | yes | no | no |
| Plan mode, Ask mode, approvals | yes | no | no |
| Sandbox mode, sandboxed agents | its own sandbox | Harness's sandbox | Harness's sandbox |
| An agent's forbidden tools | all | writing, the web, MCP servers | all |
| Cost | in dollars | estimated in dollars | in dollars |
| Plan limits in the sidebar | Claude plan | - | - (OpenRouter credits shown) |
| Effort levels | yes | yes | no |
| Pictures attached to a message | seen | file path only | file path only |

Each engine has its own page: [Claude Code](engine-claude-code), [Codex](engine-codex), [OpenCode](engine-opencode).

## The same rules for every engine

- **Sandbox.** Claude Code has its own sandbox; for an engine without one, Harness puts the whole engine in **its own
  sandbox**, with the same walls: the folders it may write, the server's secrets and the home folder hidden, only the
  sites allowed (plus its model provider). The Sandbox mode of a topic and the sandboxed agents work on every engine.
  Inside, nothing is retried outside the sandbox: a command that needs more fails and says so.
- **An agent's forbidden tools.** Forbidding writing (Write and Edit), the web (WebFetch and WebSearch) or an MCP
  server is enforced by the sandbox, the same way on every engine: read-only folders, no site, the server not given.
  Finer rules (a forbidden shell command, Bash forbidden while writing is allowed) need the engine's own rules: Claude
  Code and OpenCode have them, Codex refuses such an agent with the reason.
- **Skills** are shared: the other engines get the list of your skills (Claude Code's folder and the `.claude/skills`
  of the topic and the folders above it) and read a skill when a task matches.
- **MCP servers** of Settings -> MCP are shared. A server you signed in to in Claude Code gets that sign-in. If it has
  expired when another engine needs it, the server is skipped, the session is told, and Settings -> MCP shows
  **To reconnect for <engine>**: **Connect** signs in again, and every engine uses the new sign-in.
- **Cost**: in dollars as the provider reports it; for Codex, estimated from its tokens at the public list prices
  (also on a ChatGPT plan, paid by the month), so agents' daily budgets work everywhere.
- The **voice mode** keeps its own setting (Settings -> Voice).
- Each provider has its own terms, prices and limits; free models are slower and less reliable. A model that is
  not good at using tools makes a poor coding agent: prefer the models made for agents.

## At installation

The installer asks which engine runs your sessions (Claude Code recommended, Codex or OpenCode; `ENGINE=` without a
terminal). Claude Code is installed in every case. The web onboarding then asks you to connect that engine: its
sign-in, or the key of its provider.

## From a terminal

```
maxxing engines list                                 the matrix, the active engine, what is missing
maxxing engines install codex                        (or opencode)
maxxing engines use codex                            switch the whole of Harness (refused if not ready)
maxxing engines model codex <model>                  an engine's default model (--small: its small model)
maxxing engines favorite opencode openrouter/z-ai/glm-4.6 [--remove]
maxxing engines provider openrouter OPENROUTER_API_KEY   the vault key a provider uses
```
