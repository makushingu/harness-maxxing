---
section: Using Harness Maxxing
---
# Engine: OpenCode

The open source coding agent, **in preview**: any model of a provider you have a key for. See [Engines](engines) for
what is common to every engine.

## Sign-in and providers

No account: a key. Put it in Settings -> Keys, then choose it in Settings -> Providers: **OpenRouter** (free models
included), **Anthropic API**, **OpenAI API**. **Install** in its panel downloads the version Harness was tested with;
its data stays in Harness's own folder.

## Models

`provider/model` (`openrouter/z-ai/glm-4.6`...): the default model, a small model, and favourites picked in the list
of the providers whose key is selected (free models first). No effort levels.

## What works

Conversation, tools, files and the Changes view, memory, skills, MCP servers, Harness Browser, Devices, steer,
agents (with their forbidden tools), the Sandbox mode of a topic, sandboxed agents, the small calls.

## How Harness adapts it

- **Memory**: the folder's CLAUDE.md, its imports and the levels above are given as its instructions.
- **Sandbox**: Harness's own sandbox around the whole of OpenCode, with the walls Claude Code would get (the folders
  it may write, secrets and home folder hidden, the allowed sites plus its providers' APIs). Its `maxxing` commands
  run outside the sandbox, as with Claude Code: an agent you talk with changes its own schedule, a session adds a
  task or a notification.
- **Scheduled tasks**: OpenCode's own scheduler is off; it schedules with Harness (`maxxing cron`, an agent's
  schedules), so every job shows in Crons and keeps its budget and guards.
- **MCP servers in the sandbox**: the local ones run outside its walls, as Claude Code runs them (so `npx` servers
  and the Harness Browser's "take over" work); remote ones are let through its allowed sites.
- **Images and videos**: its generation tools are off (billed by the provider apart from the turn's cost).
- **An agent's forbidden tools**: writing, the web and MCP servers by the sandbox, finer rules (a forbidden command)
  by OpenCode's own permissions. An agent with its own rules (checked before each tool call) is refused with the
  reason.
- **Skills**: the list of your skills is in its instructions.
- **MCP servers**: those of Settings -> MCP and Harness's own; a sign-in done in Claude Code is reused.
- **Cost**: in dollars, as the provider reports it.

## Limits

Refused with the reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add
to task, side questions. Pictures attached to a message are given as file paths. The OpenRouter credits are shown in the
sidebar instead of subscription limits. Free models are often slow or rate-limited.

## From a terminal

```
maxxing engines install opencode
maxxing engines provider openrouter OPENROUTER_API_KEY
maxxing engines use opencode
maxxing engines model opencode openrouter/z-ai/glm-4.6     (--small: its small model)
maxxing engines favorite opencode openrouter/acme/fast:free [--remove]
```
