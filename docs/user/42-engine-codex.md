---
section: Using Harness Maxxing
---
# Engine: Codex

OpenAI's coding agent, **in preview**. See [Engines](engines) for what is common to every engine.

## Sign-in and providers

- **ChatGPT subscription** (Plus, Pro, Business): Settings -> Engine -> Codex -> **Sign in with ChatGPT**: open the link
  shown, sign in, type the code. Nothing to install on your computer.
  The first time, turn on **Device code authorization** in ChatGPT -> Settings -> Security (on a Team, Enterprise or
  Edu workspace an admin must also allow it), otherwise ChatGPT refuses the code and Harness says so. The code expires
  after 15 minutes; **Cancel** stops a sign-in you do not finish.
- **OpenAI API key**: put it in Settings -> Keys, then choose it in Settings -> Providers -> OpenAI API.
- **OpenRouter**: Codex can run OpenRouter models (`openrouter/vendor/model`) with your OpenRouter key.

**Install** in its panel downloads the version Harness was tested with (about 260 MB); its data stays in Harness's
own folder.

## Models

Its own list (refreshed from Codex), plus your favourites. Effort levels: low to xhigh.

## What works

Conversation, tools, files and the Changes view, memory, skills, MCP servers, Harness Browser, Devices, steer,
agents, the Sandbox mode of a topic, sandboxed agents, the small calls (titles, summaries).

## How Harness adapts it

- **Memory**: the folder's CLAUDE.md, its imports and the levels above are given to Codex as its instructions.
- **Sandbox**: Harness's own sandbox around the whole of Codex, with the walls Claude Code would get: the folders it
  may write, secrets and home folder hidden, the allowed sites plus OpenAI and OpenRouter. Its `maxxing` commands run
  outside the sandbox, as with Claude Code: an agent you talk with changes its own schedule, a session adds a task
  or a notification.
- **An agent's forbidden tools**: writing, the web (its web search too) and MCP servers are enforced by the sandbox.
  Finer rules (a forbidden command, Bash forbidden while writing is allowed, Read forbidden) cannot be enforced on
  Codex: such an agent is refused with the reason, before its turn starts, as is an agent with its own rules (checked
  before each tool call).
- **Skills**: the list of your skills is in its instructions; it reads a skill when a task matches.
- **MCP servers**: those of Settings -> MCP and Harness's own. In the sandbox, and whenever "Protect the secrets" is
  on, the local ones run outside Codex's walls, as Claude Code runs them, their secrets never in Codex's
  environment; otherwise their secrets go to Codex through its environment, never on a command line. A sign-in done
  in Claude Code is reused; if it has expired, see [Engines](engines).
- **Protect the secrets** (Settings -> Security): Codex has no rules to refuse a file, so the vault, the secret files
  and the Harness SSH key are hidden from it; `~/.ssh` stays readable (git and ssh).
- **Off**: Codex's own memory, ChatGPT apps and plugins, its browser and computer use, hooks, MCP dependencies it
  would install, its background daemon, image generation and tool suggestions. Harness does these (memory, Settings
  -> MCP, the Harness Browser, Devices) within its rules and budgets.
- **Cost**: Codex counts tokens; Harness estimates the cost at the public list prices (also on a ChatGPT subscription,
  paid by the month), so agents' daily budgets work.

## Limits

Refused with the reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add
to task, side questions, an agent's fine tool rules and its own rules. Pictures attached to a message are given as file paths. No
subscription limits in the sidebar.

## From a terminal

```
maxxing engines install codex
maxxing engines use codex                            (refused while it is not signed in)
maxxing engines model codex <model>                  (--small: its small model)
maxxing engines provider openai OPENAI_API_KEY       the vault key of the OpenAI API
```
