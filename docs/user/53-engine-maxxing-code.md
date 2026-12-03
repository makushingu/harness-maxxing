---
section: Using Harness Maxxing
---
# Engine: Maxxing Code

The open source coding agent made by Harness Maxxing's maintainers (MIT licence), **beta**. Harness runs Maxxing Code
as it is; what differs from Claude Code is listed in the box **What changes with Maxxing Code** (Settings -> Engine ->
Maxxing Code). See [Engines](engines) for what is common to every engine.

## Sign-in and providers

An API key, of any provider Settings -> Providers lists for it: **OpenRouter** (its free models included), Anthropic,
OpenAI, Google Gemini, Mistral, xAI, Alibaba, Moonshot AI, DeepSeek, Groq, Cerebras, Together AI, Fireworks AI, Deep
Infra, NVIDIA, Z.AI, MiniMax, and the plans that work with a key (Kimi Code plan, Alibaba Coding Plan, Z.AI Coding
Plan, MiniMax Token Plan). Put the key in Settings -> Keys, then choose it in Settings -> Providers. No subscription
sign-in.

**Install** in its panel runs Maxxing Code's own install script: one program of about 100 MB in `~/.local/bin`, no
Node.js needed. It updates itself: run `maxxing-code update` on the server (Harness does not pin its version; Install
is offered again only when the installed version is older than the one Harness was tested with).

## Models

`provider/model` (`openrouter/nvidia/nemotron-3.5-lightning:free` by default): the models of every provider you
chose a key for are listed, and any other model of those providers can be picked as a favourite. No effort levels yet.

## What works

Conversation, tools, files and the Changes view, memory, skills, MCP servers, steer, agents, the Sandbox mode of a
topic, sandboxed agents, the small calls, thinking with the models that think, the real cost of each turn.

## How Harness adapts it

- **Memory and skills**: Maxxing Code reads the folder's CLAUDE.md, the files it imports, every level above and the
  `.claude/skills` folders by itself, like Claude Code. Harness only adds what it would not read (the instructions of
  the turn). Each session has its own Maxxing Code folder, inside Harness's state: your own `~/.maxxing-code` is not
  used.
- **Rules**: Maxxing Code applies Harness's deny rules itself, in every mode ("Protect the secrets", the folder
  settings, an agent's forbidden tools): Harness writes them into its settings before each message. In Sandbox mode,
  Harness's sandbox goes around it as well. Like Claude Code outside its sandbox, its shell is not checked against the
  rules on files, and a rule on one command does not stop another command doing the same.
- **The folder's own tools** (`.maxxing/tools/`): loaded, as the session's folder is trusted; not loaded when a rule
  forbids shell commands (such a tool runs a command).
- **MCP servers**: those of Settings -> MCP and Harness's own are given to it at the start of each message.
- **Cost**: the real cost of each model call, as Maxxing Code computes it, so budgets work.

## Limits

- Refused with the reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add to
  task, side questions, an agent's own rules (checked before each tool call). Pictures attached to a message are given
  as file paths. It cannot ask you questions in the middle of a turn.

## From a terminal

```
maxxing engines install maxxing-code
maxxing engines provider openrouter OPENROUTER_API_KEY
maxxing engines use maxxing-code
maxxing engines model maxxing-code openrouter/nvidia/nemotron-3.5-lightning:free
```
