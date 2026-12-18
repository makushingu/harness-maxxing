---
section: Getting started
---
# Welcome to Harness Maxxing

Harness Maxxing is a self-hosted control room for **Claude Code** on your own server. It lets you
run many persistent Claude conversations organised by project and topic, from a browser or from
Telegram, together with the files, tasks, scheduled jobs and memory that make them useful.

Everything runs on your server, with your own Claude account or API key. Nothing else leaves it except
an anonymous daily counter (version, system, health codes; no name, no IP, no content), which the installer asks
you about and which you turn on or off in Settings → Profile - see [License](license#saying-hello-optional).

## Concepts

| Concept | What it is |
|---|---|
| **Workspace** | The folder Claude works in (default `/root/maxxing`). It holds your projects, the task board and your extensions. |
| **Project** | A folder `projects/<project>/` for one area of work: a client, a product, a website. |
| **Topic** | A sub-folder `projects/<project>/topics/<topic>/`: one stream of work inside a project (for example `acme / blog`). Every session runs inside a topic. |
| **Session** | One Claude conversation. A topic can have many sessions; each one keeps its history and can be resumed weeks later. |
| **Memory** | Plain markdown files: `CLAUDE.md` (instructions) and `memory.md` (what was learned) at three levels: workspace, project, topic. Claude loads them automatically. |
| **Skills** | Instructions Claude Code loads when they are relevant. Harness Maxxing ships skills to set itself up, diagnose problems, write extensions and keep memory tidy. |
| **Cron (job)** | A shell command or a Harness prompt run on a schedule, with history and Telegram reports. |

A session started in `projects/acme/topics/blog/` automatically knows the global memory, the
`acme` project memory and the `blog` topic memory. You never have to re-explain the context.

## Default projects

A new workspace is not empty: it explains and maintains itself.

| Project | Topics | What for |
|---|---|---|
| `general` | `inbox` | quick questions and one-off tasks |
| `system` | `harness`, `help`, `tutorial` | Harness Maxxing itself: `harness` updates the product, builds extensions and adds starter packs; `help` answers how to do something and looks after the server; `tutorial` holds four interactive 5-minute lessons (start a session there and say "hi"; delete the topic when you are done, updates never bring it back). See [The system project](system-project). |

These are ordinary projects: rename, extend or delete them. Updates only add files that are
missing and never re-create a project or topic you deleted. A workspace made before 2.0.0a33 keeps its former
layout (more topics in `system`, a `tutorial` project with one topic per lesson).

## What you can do

- **Apps panel** (the grid of dots at the bottom of the sidebar, or first in the dock of the Windows layout): every page and extension as tiles; choose what stays
  in the sidebar, in which order and groups, and give any app another icon or emoji. See
  [Settings](11-settings-and-keys.md#apps-panel).

- **Sessions**: several conversations side by side, live streaming, attachments, message queue
  (steer, add to the plan, edit, or ask a side question without interrupting), plan mode (validate before any change),
  model choice per session, stop, compact, hand off, archive, full-text search, move a
  session to another topic.
- **Code**: when Claude changes a git repository, a button under its answer opens the diff; undo a file, revert to
  before a message, commit (Claude proposes the message), push and open a pull request, and a terminal under the
  conversation (Settings -> Features -> Sessions -> Code mode). See [Code in a session](code).
- **Sessions list**: a foldable tree of projects or one list of sessions, favorites and recent
  sessions one click away, an emoji and a color per project.
- **Files**: browse, edit, and preview almost anything in one viewer (pictures, videos, PDF, CSV as a
  table, HTML pages, archives, fonts), with ← / → through the files of a conversation or a folder.
- **Infra** (Settings -> Features): every site, database, bucket, domain and server, here and at Cloudflare /
  Hostinger, with its status; a Hostinger VPS connects in one click; ask Claude to put a site online or create a
  database, it is done the standard way.
- **E-mail** (Settings -> Features): your IMAP/SMTP mailboxes (Gmail, Outlook.com, OVH, Purelymail...) - read,
  sort, search, reply, forward, drafts - and Claude can sort them and prepare replies for you to send.
- **Team** (Settings -> Features): chat with the people you work with, server to server; Claude summarizes
  what you pick and any message can go to a session.
- **Agents** (Settings -> Features): lasting roles inside a topic - a writer, an order handler, a lead sorter - each
  with its role, its memory and a little character; they start by themselves (a schedule, a webhook, a notification,
  their Telegram thread, another agent), within a daily budget. See [Agents](agents). A [group](agent-groups) puts
  several of them in one conversation: you write, they answer in turn and hand work to each other.
- **Harness Browser** (Settings -> Features): a Chromium on your server for sites without an API - Claude opens
  pages, clicks and fills forms, you watch it live and take over for a captcha or a sign-in. Profiles keep sign-ins
  apart, and an exit can send a profile's pages out by your phone or a proxy instead of the server's address. See
  [Harness Browser](browser).
- **Devices** (Settings -> Features): Claude uses your own computers and phones with the Harness Link app - it sees
  the screen, clicks, types and opens apps; you choose View only or Control per device, watch it live and take over.
  See [Devices](devices).
- **Engines** (Settings -> Engine): the coding agent that does the work, the same for the whole of Harness. Claude
  Code by default, or Codex (ChatGPT subscription or OpenAI key) and OpenCode (any model with a provider's key, free
  OpenRouter models included), Kimi Code, DeepSeek Harness, Qwen Code, GitHub Copilot CLI, Mistral Vibe, Grok Build, Antigravity, Unharnessed and Maxxing Code, all in beta: what differs from Claude Code is listed in Settings -> Engine. **Switch all of Harness to …** first lists what that engine would
  refuse; what it cannot do stays greyed with the reason. Subscriptions and keys are chosen in Settings -> Providers. See [Engines](engines) and the page of each engine:
  [Claude Code](engine-claude-code), [Codex](engine-codex), [OpenCode](engine-opencode), [Kimi Code](engine-kimi),
  [DeepSeek Harness](engine-deepseek-harness), [Qwen Code](engine-qwen), [GitHub Copilot CLI](engine-copilot),
  [Mistral Vibe](engine-vibe), [Grok Build](engine-grok), [Antigravity](engine-antigravity), [Unharnessed](engine-unharnessed), [Maxxing Code](engine-maxxing-code). Several subscription
  accounts per engine, with an automatic switch at the usage limit: [Accounts](engine-accounts).
- **Local models** (Settings -> Features): a page with every AI model of your server: text (Ollama, LM Studio...) and
  images (LocalAI...) behind one address and an API key, usable from any app, anywhere your Harness answers, and the
  voice models Harness uses; a session installs what is missing. See
  [Local models](local-models).
- **Accounts** (Settings -> Features): several people on one server, each with a Harness of their own in a separate
  container; you give each account its share of the server, decide what it may use, and can show your own product
  name and logo. See [Accounts](accounts).
- **Jarvis** (Settings -> Features): one assistant to talk to - it creates projects and topics, hands the work to
  sessions and agents, gets their answers back and carries on the conversation, with a morning brief and a night
  pass that tidies its memory. See [Jarvis](jarvis).
- **Webhooks and events** (in **Settings -> Automate**): URLs that other services call (Stripe, GitHub, forms, n8n,
  a phone Shortcut) and "when this happens in Harness, do that", without AI: run a script, call a URL, store the data,
  post a notification. **New webhook** / **New event** on the page, or ask Harness. See [Webhooks](webhooks) and [Events](events).
- **Tasks** (optional, **Settings -> Features**): a kanban board stored in `tasks.json`, which Claude can read and update.
- **Crons** (in **Settings**): scheduled shell commands or Harness prompts, with history and Telegram reports.
- **Telegram**: talk to the same sessions from your phone, in one chat or with one thread per open session.
- **Backup**: your memory pushed every day to a private GitHub repository.
- **Dashboard and extensions**: built-in widgets plus your own widgets and pages.
- **Starter projects**: ready-made projects for an online store, an affiliate site, a content creator, apps, a
  second brain or a freelance business - their topics already know the job (Settings -> Templates).
- **Notifications**: a feed next to the widgets, its unread count on Home in the sidebar (and a Telegram thread if you want) for cron jobs, sales,
  orders, deployments and your scripts - Stripe, Shopify, GitHub or any webhook, or `maxxing feed post`.
- **Your look**: a theme (*Solid*, *Glass*, or one Harness makes for you), light or dark, six accent colors (the logo follows), a neutral or tinted background,
  23 interface fonts and 11 code fonts.
- **Customize and import**: change the product's code and keep your changes across updates; import
  your memory and skills from another agent.

## Where to go next

1. [Installation](installation) if the server is not installed yet.
2. [Onboarding](onboarding) for the first sign-in.
3. The topic `system/tutorial` (Sessions page) to learn by doing, in four 5-minute lessons.
4. [Sessions](sessions) to start working.
