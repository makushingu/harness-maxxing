<p align="center">
  <a href="https://harness-maxxing.com"><img src="docs/assets/readme/banner.webp" alt="Harness Maxxing - the control room for your AI agents" width="100%"></a>
</p>

<p align="center">
  <a href="https://harness-maxxing.com"><b>Website</b></a> ·
  <a href="https://harness-maxxing.com/demo/"><b>Live demo</b></a> ·
  <a href="https://harness-maxxing.com/docs/"><b>Docs</b></a> ·
  <a href="https://discord.com/invite/jnSDSdvyQ2"><b>Discord</b></a> ·
  <a href="https://x.com/HarnessMaxxing"><b>X</b></a> ·
  <a href="CHANGELOG.md"><b>Changelog</b></a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Fair%20Source-blue" alt="License: Fair Source"></a>
  <a href="https://github.com/makushingu/harness-maxxing/releases"><img src="https://img.shields.io/github/v/release/makushingu/harness-maxxing?include_prereleases&label=version&color=2563eb" alt="Latest version"></a>
  <a href="https://github.com/makushingu/harness-maxxing/commits/beta"><img src="https://img.shields.io/github/commit-activity/m/makushingu/harness-maxxing/beta?label=commit%20activity&color=2563eb" alt="Commit activity"></a>
  <a href="https://github.com/makushingu/harness-maxxing/commits/stable"><img src="https://img.shields.io/github/last-commit/makushingu/harness-maxxing/stable?label=last%20commit&color=2563eb" alt="Last commit"></a>
  <a href="#install"><img src="https://img.shields.io/endpoint?url=https%3A%2F%2Fapi.harness-maxxing.com%2Fv1%2Fbadge%2Finstalls" alt="Installs"></a>
  <a href="https://discord.com/invite/jnSDSdvyQ2"><img src="https://img.shields.io/badge/Discord-join-5865F2?logo=discord&logoColor=white" alt="Discord"></a>
  <a href="https://github.com/makushingu/harness-maxxing/stargazers"><img src="https://img.shields.io/github/stars/makushingu/harness-maxxing?style=social" alt="GitHub stars"></a>
  <a href="https://x.com/HarnessMaxxing"><img src="https://img.shields.io/badge/X-@HarnessMaxxing-black?logo=x" alt="X (Twitter)"></a>
</p>

# Harness Maxxing

**A self-hosted control room for your AI agents** (Claude Code, Codex, OpenCode, Maxxing Code...). Many persistent
conversations organised by project and topic, plus memory, agents, files, tasks, scheduled jobs, a Telegram bridge and a memory backup -
installed on your own server with one command and configured from a guided web onboarding.

Free and [fair source](#fair-source) (source-available). No key, no account:

```bash
curl --proto '=https' --tlsv1.2 -fsSL https://get.harness-maxxing.com | bash
```

Run it on an Ubuntu, Debian, Fedora or Arch server (as root, or as a normal user), on a Mac, or on Windows (WSL 2); details in [Install](#install) below. Want to look around first?
Open the [live demo](https://harness-maxxing.com/demo/) in your browser (fake data, nothing to install).

## Why Harness Maxxing

- **Claude Code, always on.** Sessions live on your server, not in a terminal tab: close the laptop, continue from
  your phone or Telegram, and find everything where you left it.
- **It remembers.** Each project and topic has its own `CLAUDE.md` and `memory.md`, loaded automatically and kept
  short by shipped skills.
- **It works while you are away.** Scheduled jobs, agents with their own role and daily budget, webhooks and a
  notifications feed.
- **Your server, your account.** It runs the official Claude Code CLI with your own Claude subscription or API key;
  your conversations and credentials stay on your server.

## Screenshots

<table>
  <tr>
    <td colspan="2"><img src="docs/assets/readme/sessions.webp" alt="Sessions: several Claude conversations side by side"><br><sub><b>Sessions</b> - projects and topics on the left, conversations side by side, tool calls as cards.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/readme/dashboard.webp" alt="Dashboard"><br><sub><b>Dashboard</b> - activity, cost, crons, tasks and your own widgets.</sub></td>
    <td width="50%"><img src="docs/assets/readme/agents.webp" alt="Agents"><br><sub><b>Agents</b> - lasting roles with their own memory, triggers and budget.</sub></td>
  </tr>
  <tr>
    <td width="50%"><img src="docs/assets/readme/tasks.webp" alt="Tasks"><br><sub><b>Tasks</b> - kanban, list and calendar on a plain <code>tasks.json</code>.</sub></td>
    <td width="50%"><img src="docs/assets/readme/infra.webp" alt="Infra"><br><sub><b>Infra</b> - every site, database, bucket, domain and server in one place.</sub></td>
  </tr>
</table>

<p align="center"><img src="docs/assets/readme/mobile.webp" alt="Harness Maxxing on a phone" width="280"><br><sub>The same sessions on your phone: here a plan waiting for your OK.</sub></p>

_Screenshots from the [live demo](https://harness-maxxing.com/demo/) (fake data)._

## Features

- **Sessions** - project -> topic -> any number of persistent sessions. Columns side by side, live
  streaming, tool calls as cards, diffs, attachments (drag & drop, paste), message queue (steer, edit,
  side questions that do not interrupt), plan mode, stop, model per session (showing the model
  that really answered), cost and context gauge, compact and hand-off, archive, move to another topic,
  full-text search, command palette, keyboard shortcuts. Sessions list in three layouts with favorites,
  recent sessions and an emoji per project.
- **Memory that organises itself** - `CLAUDE.md` + `memory.md` at workspace, project and topic
  level, loaded automatically; shipped skills keep it up to date and compact.
- **Files** - browse, edit with conflict detection, upload, trash; one viewer for every file and folder
  (pictures, video with a quality choice, audio, PDF, markdown, CSV tables, HTML pages in a sandbox, archives, fonts, code) with
  ← / → through a conversation's or a folder's files.
- **Starter projects** - ready-made projects for your kind of work (online store, affiliate site, content
  creator, apps, second brain, freelance): topics that already know the job and ask you a few questions.
- **Notifications feed** - one place for what happens: cron runs, Stripe sales, Shopify orders, GitHub runs,
  any webhook or script (`maxxing feed post`); dashboard panel, optional Telegram thread posted by the bot,
  per-source rules, "Ask Harness" about an event.
- **Code in a session** - when Claude changes a git repository, a button under its answer opens the diff (this turn,
  the whole session, not committed, the whole branch); undo a file, revert to before a message, commit with a
  proposed message, push, open a pull request with its checks; a terminal under the conversation (optional code mode).
- **Infra** (optional) - every site, database, bucket, domain and server: this server, your other servers (SSH,
  a Hostinger VPS connects in one click),
  Cloudflare, Hostinger; statuses, certificate and domain expiry, links domain -> server -> site -> app -> repository;
  standard recipes to put a site online, create a PostgreSQL database or an S3 bucket (`maxxing infra`).
- **E-mail** (optional) - your IMAP/SMTP mailboxes in a simple client (read, sort, search, reply, forward, drafts),
  sent through each mailbox's own server, capped per day; Claude sorts them and prepares drafts (`maxxing mail`)
- **Team** (optional) - chats with other Harness users (direct messages, groups, files, polls), server to server
  through a one-time invitation; Claude summarizes the messages you pick; any message can go to a session.
- **Agents** (optional) - lasting roles inside a topic (a writer, an order handler, a monitor) with their own role,
  memory and character, started by hand, a schedule, a webhook, a notification, their Telegram thread or another
  agent; a daily budget, outside text kept as data, approvals (also on Telegram), Claude Code's sandbox; ready-made
  agents and Claude Code agent files (`maxxing agents`); agent groups: 2-6 agents of a project in one conversation
  with you, answering in turn and handing work over with `@name`, with a shared folder. Agents that run alone:
  a readiness check with fixes, they ask once for a missing key or device, come back later by themselves, ask you
  to review their work, and their role changes are traced (`maxxing agents check|need|later|ask|teach`).
- **Harness Browser** (optional) - a Chromium on your server for sites without an API, driven by Claude and watched
  live (take over, hand back); profiles with their own sign-ins and sites, exits by a phone (Tailscale), a rented
  proxy or WireGuard instead of the server's data-center address; Claude asks you for captchas and sign-ins
  (`maxxing browser`).
- **Devices** (optional) - Claude uses your own computers (Windows, Mac, Linux) and Android phones through the
  Harness Link app: screen, clicks, typing, apps, plus a terminal, files and video renders on your computer; it
  follows your active window and updates in one click; View only or Control per device, chosen projects and agents, watched
  live (take over, hand back); Claude asks you for passwords and codes, and a secret you type goes straight to
  Settings -> Keys without Claude seeing it (`maxxing devices`).
- **Engines** - one coding agent runs the whole of Harness: Claude Code by default, Maxxing Code (beta), Codex, OpenCode, Kimi Code, DeepSeek Harness, Qwen Code, GitHub Copilot CLI, Mistral Vibe, Grok Build or Antigravity (beta) with
  a ChatGPT subscription or a provider's key (OpenRouter, Anthropic, OpenAI); a capability matrix says what each engine
  does, what it cannot do is greyed and refused with the reason; Harness runs each engine as it is and declares what differs;
  skills and MCP servers are shared, and the rules of a beta engine hold inside the Sandbox (`maxxing engines`; adapters: `docs/dev/ENGINES.md`);
  several subscription accounts per engine, with an optional automatic switch at the usage limit, and a list of
  engines that carry on when the main one stops.
- **Jarvis** (optional) - one assistant to talk to who runs Harness: it creates projects and topics, hands work to
  sessions and agents, gets their answers back by itself (work board), gives a morning brief and tidies its memory
  every night (`maxxing jarvis`).
- **Webhooks and events** - automations without AI, made by asking Harness: URLs that services call (Stripe, Shopify,
  GitHub, forms, n8n / Make / Zapier, a phone Shortcut with files and an answer back) and "when a notification arrives,
  an agent or a cron job ends, do that"; run a script, call a URL (Discord, Slack, ntfy), store the data (CSV,
  widgets) or notify; signed, queued, replayable (`maxxing webhooks`).
- **Tasks** (optional) - kanban and list on a plain `tasks.json` that Claude can edit too; chains of tasks that
  start one after the other, each in its own session.
- **Crons** - shell commands or Harness prompts on a schedule, run history, Telegram reports; a prompt can run only
  when a check says there is something to do; a topic's sessions and jobs can run on another server of Infra.
- **Telegram** - built-in gateway: one thread per open session, the same sessions as the web UI, photos
  and files, voice notes, sign-in alerts.
- **Voice messages** - mic button in every session and Telegram voice notes, transcribed on your
  server (Whisper, private and free) or by Groq / OpenAI; a voice mode with a wake word of your choice.
- **Memory backup** - daily push to a private GitHub repository, whitelist, secret scanner,
  one-click restore, used by the installer to move to a new server.
- **Dashboard & extensions** - built-in widgets arranged on the grid itself, your own widgets as JSON cards and
  full pages, stored in your workspace so updates never touch them; an optional Windows layout turns the interface
  into a desktop with a dock and project spaces.
- **Claude can run the product** - skills to set it up, diagnose it, configure Telegram and
  backups, create jobs, manage tasks and write extensions.
- **Claude Code stays current** - the server updates the CLI by itself, only while nothing runs; Harness updates
  itself too and, when your customizations need adapting, opens the session that adapts them.
- **Ready for real work** - Node.js + Remotion (motion design videos), HTML -> PDF, ImageMagick,
  Scrapling (web scraping, JavaScript pages included), and skills for videos, PDFs, images, SEO
  audits and scraping, installed with the product.
- **Import from another agent** - a prompt for Hermes, Claude Code or OpenClaw, a zip, a preview:
  projects, topics, memory and skills arrive without overwriting anything. A trash with restore.
- **A workspace that explains and maintains itself** - default `system` project (help from the
  installed docs, guided updates with workspace upgrade notes, server administration, tasks,
  subscriptions inventory, extensions), an interactive 4-lesson `tutorial`, and a weekly update check
  on Telegram.
- **Secure by default** - one-time setup link, scrypt password, strict cookies, CSRF header,
  login throttling, HTTPS via Caddy or Tailscale, never bound to a public interface; the server is
  hardened at install (firewall with only SSH / 80 / 443 open, fail2ban, automatic security updates).
- English and French interface, dark and light themes, mobile friendly.

## Requirements

- A VPS with **Ubuntu 24.04** (tested: Ubuntu 22.04, 24.04, 26.04, Debian 12 and 13; Fedora 43 and Arch Linux in containers: systemd), x86_64
  or arm64, root access (or none: it then installs in your home folder). **2 vCPU, 4 GB RAM, 40 GB disk** recommended.
- A Claude subscription (Pro, Max or Ultra, connected with `claude setup-token`) or an Anthropic API key.
- For HTTPS: a subdomain pointing to the server, DNS only (or use Tailscale / an SSH tunnel).
- Optional: a Telegram bot (BotFather, Threaded Mode on), a Groq key for faster voice.
- A server dedicated to Claude is recommended: sessions run Claude Code with full permissions by
  default (configurable).

## Install

As root on the server (`sudo -i` first if you are logged in as another user):

```bash
curl --proto '=https' --tlsv1.2 -fsSL https://get.harness-maxxing.com | bash
```

It asks three questions (access mode, domain, restore a backup), clones this public repository (no key, no token),
then installs packages, uv, Claude Code, the code, HTTPS with Caddy,
the server security (firewall, fail2ban, security updates) and the service in about a minute; the tools (Node.js,
Remotion, Scrapling and their shared Chromium) finish in the background. Every third-party download is a pinned
version checked against its checksum (`server/maxxing/deps.toml`, managed with `maxxing deps`). It ends with a
**one-time setup link**: open it, choose your password and follow the onboarding (language, Claude
connection, import from another agent, first project, Telegram, backup).

Unattended: `curl --proto '=https' --tlsv1.2 -fsSL https://get.harness-maxxing.com | ACCESS=domain DOMAIN=ui.example.com ASSUME_YES=1 bash`.
Updates come from this repository (`maxxing update`, or Settings -> Updates).

Other ways to install:

```bash
curl --proto '=https' --tlsv1.2 -fsSL https://get.harness-maxxing.com | REPO=you/your-fork BRANCH=main bash   # from your fork (updates from it)
bash /path/to/harness-maxxing/install.sh       # from a local copy (a clone with web/dist): no download, updates = a newer copy
```

No key and no account. Companies that need an Enterprise license give their key afterwards in Settings → About
(optional): see [docs/user/23-license.md](docs/user/23-license.md). Servers installed with a key before 2.0.0a87
switch to the public git repository by themselves.

An anonymous counter (once a day: a random id, the version, the system and a few health codes; no name, no IP, no
content) is on by default; turn it off in Settings → Profile, or with `MAXXING_NO_TELEMETRY=1` (or `DO_NOT_TRACK=1`)
in the service environment - see [docs/user/23-license.md](docs/user/23-license.md#saying-hello-optional).

**Without root**: the same command as a normal user (everything in your home folder, no system change).
**macOS** (13 or later, no `sudo`): the same command in the Terminal; the service starts when you sign in and sleeps with the Mac.
**Windows 10 / 11** (through WSL 2), in PowerShell:

```powershell
irm https://raw.githubusercontent.com/makushingu/harness-maxxing/stable/install.ps1 | iex
```

Day-to-day: `maxxing status`, `maxxing doctor`, `maxxing update`. Remove: `maxxing uninstall` (Windows: `uninstall.ps1`, same address).

## Documentation

User documentation is on [harness-maxxing.com/docs](https://harness-maxxing.com/docs/) (6 languages), in [`docs/user/`](docs/user) and inside the app (the book icon at the bottom of the sidebar, also linked from Settings -> About):
[welcome](docs/user/01-welcome.md) · [installation](docs/user/02-installation.md) ·
[onboarding](docs/user/03-onboarding.md) · [sessions](docs/user/04-sessions.md) ·
[memory](docs/user/05-memory.md) · [crons](docs/user/08-crons.md) ·
[telegram](docs/user/09-telegram.md) · [backup](docs/user/10-backup.md) ·
[widgets](docs/user/12-dashboard-widgets.md) · [pages](docs/user/13-page-extensions.md) ·
[security](docs/user/15-security.md) · [troubleshooting](docs/user/16-troubleshooting.md) ·
[CLI](docs/user/17-cli-reference.md) · [files](docs/user/06-files.md) ·
[settings](docs/user/11-settings-and-keys.md) · [customizing](docs/user/20-customizing.md) ·
[import](docs/user/21-import.md) · [tools](docs/user/22-tools.md) · [license](docs/user/23-license.md) · [notifications](docs/user/24-feed.md) · [starter projects](docs/user/25-starter-projects.md) ·
[webhooks](docs/user/37-webhooks.md) · [events](docs/user/38-events.md) · [themes](docs/user/39-themes.md).

Developers: [`CONTRIBUTING.md`](CONTRIBUTING.md), [`docs/dev/PLAN.md`](docs/dev/PLAN.md) (architecture), [`docs/dev/API.md`](docs/dev/API.md)
(HTTP contract), [`docs/dev/INTERNALS.md`](docs/dev/INTERNALS.md). To run the project locally on Windows with Docker,
see [`README-DEV.md`](README-DEV.md).

```bash
cd server && uv sync && uv run pytest        # server
cd web && npm ci && npm run build            # web UI (web/dist is committed)
scripts/ui-check.sh                          # a real browser clicks through the built UI (mock backend)
```

## Fair Source

Harness Maxxing is published under the [Harness Maxxing Fair Source License](LICENSE), a source-available license
(not an OSI open source license): the code is public and free, with a few limits that keep the project sustainable.

**Allowed, free of charge**
- use it, for any personal or professional purpose of your own;
- read, copy, modify and fork the code;
- redistribute it, changed or not, with the `LICENSE` and the copyright notice (and saying what you changed);
- an organisation may use it for the internal needs of **one legal entity**.

**Not allowed without the owners' prior written consent**
- selling, reselling, renting or licensing it, or a fork of it;
- including it in a paid product, offer or service (paid installation, setup or support built on it included);
- running it as a paid hosted or managed service;
- using the "Harness Maxxing" name or logo for a fork, a product or a service (saying truthfully that your work is
  based on Harness Maxxing is fine);
- using it for an organisation's affiliates, subsidiaries, clients or other third parties.

| | Harness Maxxing (Fair Source) | MIT ([Hermes Agent](https://github.com/NousResearch/hermes-agent), [OpenClaw](https://github.com/openclaw/openclaw)) |
|---|---|---|
| Free to use, source public | yes | yes |
| Modify, fork, redistribute | yes, with the license and notice | yes, with the notice |
| Organisations | one legal entity | unlimited |
| Sell it, paid offer, paid hosting | only with written consent | yes |
| Use the project's name and logo | only with written consent | not granted by MIT |
| Contributions | under the [CLA](CLA.md) | under MIT (inbound = outbound) |

## Contributing

Bug reports, ideas and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first (open an issue
before a feature, tests, changelog, `web/dist`), sign the [Contributor License Agreement](CLA.md) (one comment on
your first pull request) and follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security issues: see
[SECURITY.md](SECURITY.md), never a public issue.

## Community and support

- **Discord**: [join the Harness Maxxing server](https://discord.com/invite/jnSDSdvyQ2) for questions, tips and news.
- **Bugs and ideas**: [GitHub issues](https://github.com/makushingu/harness-maxxing/issues) (security issues: see
  [SECURITY.md](SECURITY.md)).
- **News**: [@HarnessMaxxing](https://x.com/HarnessMaxxing) on X and the [changelog](CHANGELOG.md).
- **Inside the app**: the topic `system/help` answers from the installed docs, and `maxxing doctor` checks the server.

## Support the project

Harness Maxxing is free; donations fund its development: [harness-maxxing.com/donation](https://harness-maxxing.com/donation).

## Enterprise

Several entities, clients, a paid offer or hosting, the name or a custom deal: ask for a commercial license at
[harness-maxxing.com/#enterprise](https://harness-maxxing.com/#enterprise).

## License

[Harness Maxxing Fair Source License 1.0](LICENSE).
Copyright (c) 2026 Harness Maxxing - FEU and RomainPlus.

Third-party code and fonts shipped or installed with Harness Maxxing keep their own licenses (MIT, BSD, Apache,
ISC, SIL Open Font License...): see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

Harness Maxxing runs the official Claude Code CLI with your own Anthropic account or API key; it
does not ship, proxy or share credentials. "Claude" is a trademark of Anthropic; this project is
not affiliated with Anthropic.
