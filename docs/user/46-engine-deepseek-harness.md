---
section: Using Harness Maxxing
---
# Engine: DeepSeek Harness

DeepSeek's open source agent harness (`dsh`), **beta**. DeepSeek itself publishes it as a **developer preview**: a new
version may change how it behaves, so Harness installs one tested version. What differs from Claude Code is listed
in the box **What changes with DeepSeek Harness** (Settings -> Engine -> DeepSeek Harness). See [Engines](engines)
for what is common to every engine.

## Sign-in and providers

A key: **OpenRouter**'s, or **DeepSeek API**'s own (models named `deepseek/<model>`, at its own prices). Put it in
Settings -> Keys, then choose it in Settings -> Providers. Signing in with a DeepSeek account is
not supported yet.

**Install** in its panel downloads the version Harness was tested with. It is a large program (about 1.3 GB) that
needs Node.js 24.9 or newer: when the server's Node.js is older, Harness downloads the official Node.js build for this
engine alone (its checksum is verified) and leaves the server's untouched. Everything stays in Harness's own folder.

## Models

`provider/model`: DeepSeek's models of the provider's catalogue are listed
(`openrouter/deepseek/deepseek-v4.1-flash` by default), and any other model of the provider can be picked as a
favourite. No effort levels.

## What works

Conversation, thinking, tools, files and the Changes view, memory, skills, steer, agents, the Sandbox mode of a topic,
sandboxed agents, the small calls.

## How Harness adapts it

- **Memory**: the folder's CLAUDE.md, its imports and the levels above are given as its instructions. Each session has
  its own folder of DeepSeek Harness, so two sessions never share instructions or settings.
- **Rules**: DeepSeek Harness has a sandbox and approvals of its own; Harness turns them off (nobody is there to
  answer) and its rules hold **inside the Sandbox only** (see [Engines](engines)): there, Harness's sandbox goes
  around the whole program. Outside it, a session runs with full access and a note says so once per session.
- **Cost**: it says tokens, not dollars. The cost shown is an **estimate** at the provider's list prices; a model
  without a list price has no cost, and a budget is then refused.

## Limits

- **MCP servers are not given to it yet** (those of Settings -> MCP, the Harness Browser, Devices).
- Refused with the reason, never run on another engine: plan mode, the Ask me mode and an agent's approvals, Add to
  task, side questions, an agent's own rules. Pictures attached to a message are given as file paths. It cannot ask
  you questions in the middle of a turn.

## From a terminal

```
maxxing engines install deepseek-harness
maxxing engines provider openrouter OPENROUTER_API_KEY
maxxing engines use deepseek-harness
maxxing engines model deepseek-harness openrouter/deepseek/deepseek-v4.1-flash
```
