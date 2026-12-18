---
section: Using Harness Maxxing
---
# Engine: Unharnessed

The open source coding agent of [unharnessed.dev](https://unharnessed.dev) (MIT), **beta**. Its one tool is a persistent
Python session: it reads, searches, edits and runs by writing Python, instead of calling a tool for each. Harness runs it
as it is; what differs from Claude Code is listed in the box **What changes with Unharnessed** (Settings -> Engine ->
Unharnessed). See [Engines](engines) for what is common to every engine.

## Sign-in and providers

A **provider key**, as for Qwen Code or OpenCode: put it in Settings -> Keys, then choose it for its provider in
Settings -> Providers. Unharnessed accepts OpenRouter, Anthropic, OpenAI, Google Gemini, Mistral, xAI, DeepSeek and Groq.
**Install** in its panel downloads the version Harness was tested with from the project's GitHub release, checks its
checksum (about 120 MB), then builds its Python kernel once (about 30 s). This needs [uv](https://docs.astral.sh/uv/), which Harness already installs with its Python tools. Linux and macOS only. Its data stays in Harness's own
folder.

## Models

`<provider>/<model>`, for example `openrouter/qwen/qwen3-coder-next` (the default) or `anthropic/claude-sonnet-5-5`.
Unharnessed has no model list to ask for: type the id your provider knows. A model of a provider it does not accept is
refused.

## What works

Conversation, its Python tool, memory, skills, MCP servers, steer, pictures, agents, the Sandbox mode of a topic,
sandboxed agents, the small calls, thinking.

## How Harness adapts it

- **Memory**: the files imported by the folder's CLAUDE.md, the turn's instructions and the skills are given as its
  global instructions. Unharnessed reads the CLAUDE.md of the folder and of its parents by itself, and nothing switches
  that off, so Harness does not repeat it. Each session has its own Unharnessed folder, so two sessions never share
  instructions; its Python kernel is shared.
- **Rules**: Unharnessed never asks before running anything, so rules hold **inside the Sandbox only** (see
  [Engines](engines)): there, Harness's sandbox goes around the whole of it. Outside it, a session runs with full access
  and a note says so once per session.
- **MCP servers**: those of Settings -> MCP and Harness's own are given to it at the start of each message.
- **Off**: it starts in its offline mode (no check of its own online services; the provider is still reached) and with tracking disabled.

## Limits

- **No cost**: Unharnessed says the size of its context, not the tokens of each call, and Harness will not guess dollars.
  A budget is therefore refused for it.
- **One tool**: a command and a file change both show as a *Python cell*, so the Changes view does not list the files it
  wrote.
- It has no sub-agents and no plan mode, and it cannot ask you questions in the middle of a turn. Refused with the
  reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add to task, side questions.
- It reads the CLAUDE.md of the folder and of its parents without following their imports: only the folder's own
  imports are given, so the memory files imported by the project's and the workspace's CLAUDE.md are not.
- It also reads its own skills folders (`~/.unharnessed/skills`, `.agents/skills`): they are not switched off.

## From a terminal

```
maxxing engines install unharnessed
maxxing engines provider openrouter OPENROUTER_API_KEY
maxxing engines use unharnessed
maxxing engines model unharnessed openrouter/qwen/qwen3-coder-next
```
