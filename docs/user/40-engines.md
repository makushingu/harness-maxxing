---
section: Using Harness Maxxing
---
# Engines

An engine is the coding agent that does the work: it reads your files, runs commands and answers. **One engine runs
the whole of Harness**: every session (archived ones too), agent, Jarvis, scheduled job and Telegram message, plus the
small calls Harness makes for you (session titles, summaries, commit messages). **Claude Code** is the default and does
everything Harness offers. Two others are in preview:

- **Codex** (OpenAI), with a ChatGPT subscription or an OpenAI API key;
- **OpenCode** (open source), with any model of a provider you have a key for: OpenRouter (free models included),
  Anthropic, OpenAI.

The engine and the provider are two different things. The **engine** is the program that works on your server
(Claude Code, Codex, OpenCode). The **provider** is who you pay for the AI model it uses: your Claude subscription,
your ChatGPT subscription, or an API key (OpenRouter, Anthropic, OpenAI). Some engines can use several providers:
Claude Code runs on your Claude subscription, and also on OpenRouter models with an OpenRouter key.

Nothing changes until you switch: a new installation runs on Claude Code (or the engine chosen at installation), and
looking at the other engines in Settings never moves anything.

## Settings -> Engine

- The **Active engine** card says which engine runs Harness and its default model.
- The **tabs** (Claude Code, OpenCode, Codex) show each engine's panel. Looking at a tab changes nothing.
- Each panel has the same blocks:
  - **Engine for all of Harness**: the button **Switch all of Harness to …** moves the whole of Harness to
    this engine (see Switching engine below). It is available once the engine is ready; otherwise the row says what
    is missing (not installed, not signed in, no key selected for its model's provider).
  - **Program**: **Install** downloads the version Harness was tested with (OpenCode, Codex; Claude Code updates
    itself). Each engine keeps its data apart from yours, under Harness's own folder.
  - **Paid through**: the providers this engine can use, and whether each one is connected (see Providers below).
  - **Sign-in**: Claude Code's subscription token or API key; Codex's **Sign in with ChatGPT** (open the link shown,
    sign in, type the code: nothing to install on your computer).
  - **Models**: the **default model**, a **small model** for titles and summaries, and your **favourite models**,
    picked in the list of every model the engine can run. The chat's model menu shows the engine's own models then
    your favourites, so you never scroll through hundreds of models.
- The **matrix** at the bottom: what each engine does with Harness today.

Settings -> Engine is in the **AI & tools** group of Settings, with Providers, Memory, Skills, MCP, Keys, Browser,
Devices and Usage. The settings that are the same for every engine live there too: the permission mode and the
protected secrets in **Settings -> Security**, the context of conversations (compaction) in **Settings -> Memory**.

## Settings -> Providers

A provider is who you pay for the AI models:

- **Subscriptions**: Claude (Claude Code) and ChatGPT (Codex). You sign in to them from their engine: **Sign in**
  opens that engine's panel in Settings -> Engine.
- **API keys**: OpenRouter (Claude Code, Codex, OpenCode), Anthropic API (OpenCode), OpenAI API (Codex, OpenCode). Put
  the key in **Settings -> Keys**, then **choose it** here in the provider's list. A key already named the usual way
  (`OPENROUTER_API_KEY`...) is suggested with a **Use** button, never taken by itself. The row shows whether it is
  connected and, for OpenRouter, the credits left (also in Settings -> Usage, and in the sidebar when the active
  engine uses OpenRouter: a click there opens Settings -> Usage).

Claude Code and Codex can also run **OpenRouter models**: add one to the engine's favourites (or make it its default)
and select your OpenRouter key.

## Switching engine

**Switch all of Harness to …** first shows what the new engine would refuse, and why: the sessions in plan
mode, the agents it does not run (or whose sandbox or approvals it cannot give), the permission modes in use that it
cannot do, and side questions. If Harness cannot check, the window says **Impact unknown**. Nothing is refused
silently: what is listed stops with a message until you change it or come back to an engine that can. Once you
confirm:

- every session, agent, job and Telegram message continues on the new engine **at its next message**; nothing running
  is cut;
- the new engine **catches up**: it is given what was said and done in the conversation since it last took part
  (Harness keeps the history; a very long one is shortened in the middle). The session shows a line saying so;
- the history stays displayed, and switching back goes on with the previous engine's own thread, which also catches
  up on what it missed.

There is no hidden fallback: **what the active engine cannot do is greyed, and refused with the reason**, never run on
another engine behind your back. In the chat, these stay in their place, greyed, with the reason **Not with …**
(in their description, or their tooltip on a computer and a line under them on a phone): plan mode (the session's options, a new session, `/plan`), **Question** and **Add to task** on the
messages waiting during a turn, and a favourite model whose provider has no key (**no key**). Change the setting
(permission mode, plan mode, the agent's settings) or switch to an engine that can.

## What each engine does

| | Claude Code | Codex (preview) | OpenCode (preview) |
|---|---|---|---|
| Sign-in | Claude subscription or Anthropic key | ChatGPT subscription or OpenAI key | key of a provider |
| OpenRouter models | yes | yes | yes |
| Conversation, tools, files, Changes view | yes | yes | yes |
| Memory (CLAUDE.md, memory.md) | yes | yes (given by Harness) | yes (given by Harness) |
| Skills | yes | yes (given by Harness) | yes (given by Harness) |
| MCP servers of Settings -> MCP | yes | yes (given by Harness) | yes (given by Harness) |
| Harness Browser, Devices | yes | yes | yes |
| Steer (interrupt and redirect) | yes | yes | yes |
| Add to task during a turn, side question | yes | no | no |
| Plan mode, the Ask me mode, approvals | yes | no | no |
| Permission modes | full access, accept file edits, strict, plan, sandbox, ask me | full access, sandbox | full access, sandbox |
| The model asks you a question with choices during a turn | yes | no | yes |
| Your topic's agents called from a session | yes | no | no |
| Sandbox mode, sandboxed agents | its own sandbox | Harness's sandbox | Harness's sandbox |
| An agent's forbidden tools | all | writing, the web, MCP servers (a finer rule is refused with the reason) | all |
| An agent's own rules (checked before each tool call) | yes | no | no |
| Cost | in dollars | estimated in dollars | in dollars |
| Subscription limits in the sidebar | Claude subscription | - | - (OpenRouter credits shown) |
| Effort levels | yes (up to max) | yes (up to xhigh) | no |
| Pictures attached to a message | seen | file path only | file path only |
| Voice mode | yes | yes | yes |

When an engine cannot do something Harness asks for, it says so: the action is greyed or refused with the reason, or,
for pictures, the Harness Browser and devices, MCP servers and your topic's agents, the session shows a note and the
turn still runs without them.

Each engine has its own page: [Claude Code](engine-claude-code), [Codex](engine-codex), [OpenCode](engine-opencode). Several subscription accounts of one engine: [Accounts](engine-accounts).

## The same rules for every engine

- **Sandbox.** Claude Code has its own sandbox; for an engine without one, Harness puts the whole engine in **its own
  sandbox**, with the same walls: the folders it may write, the server's secrets and the home folder hidden, only the
  sites allowed (plus its model provider). The Sandbox mode of a topic and the sandboxed agents work on every engine.
  Inside, nothing is retried outside the sandbox: a command that needs more fails and says so.
  The engine also cannot reach the server's own services (nothing can ask them to run a command outside the
  sandbox), cannot see the other programs running on the server, and cannot change what would run later outside it
  (system settings, scheduled jobs, start-up files, Harness itself), even where it may write. It only gets the key
  you chose for it in Settings -> Providers, never your Claude sign-in nor the keys of other providers.
- **An agent's forbidden tools.** Forbidding writing (Write and Edit), the web (WebFetch and WebSearch) or an MCP
  server is enforced by the sandbox, the same way on every engine: read-only folders, no site, the server not given.
  Finer rules (a forbidden shell command, Bash forbidden while writing is allowed) need the engine's own rules: Claude
  Code and OpenCode have them, Codex refuses such an agent with the reason, before the turn starts. The same goes for
  a rule written by hand in the `claude_deny` setting that is not about a file, and for an agent's own rules (checked
  before each tool call): Codex and OpenCode refuse them with the reason.
- **Skills** are shared: the other engines get the list of your skills (Claude Code's folder and the `.claude/skills`
  of the topic and the folders above it) and read a skill when a task matches.
- **MCP servers** of Settings -> MCP are shared. A server you signed in to in Claude Code gets that sign-in. If it has
  expired when another engine needs it, the server is skipped, the session is told, and Settings -> MCP shows
  **To reconnect for …**: **Connect** signs in again, and every engine uses the new sign-in.
- **Cost**: in dollars as the provider reports it; for Codex, estimated from its tokens at the public list prices
  (also on a ChatGPT subscription, paid by the month), so agents' daily budgets work everywhere.
- The **voice mode** (Settings -> Voice) talks through the active engine when you use a local voice; its other
  settings are its own.
- Each provider has its own terms, prices and limits; free models are slower and less reliable. A model that is
  not good at using tools makes a poor coding agent: prefer the models made for agents.

## An engine of your own

An administrator can add another coding agent: drop an engine file in the `engines` folder of the workspace
(`engines/<name>/engine.py`, starting from the template in the product's developer docs). It then appears in Settings ->
Engine like the others. If the file cannot be loaded, the other engines keep working and `maxxing doctor` names the file
and the reason.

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
