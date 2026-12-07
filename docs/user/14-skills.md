---
section: Extending
---
# Skills

Skills are instructions Claude Code loads on its own when a task matches their description. Claude
Maxxing installs its skills in `~/.claude/skills/`, so they are available in **every** session.
The copies name the real folders of your install (code, workspace, state), so they stay right when the
installer used other paths than the defaults; `maxxing init` (run by every update) writes them again.

## Settings -> Skills

**Settings -> Skills** lists every skill Claude sees on this server, with a search when there are many:
- **Your skills**: the ones in `~/.claude/skills/` (badge **Server**: every session), in the workspace
  (**Workspace**), in a project (its name: the sessions of its topics) or in a topic (`project/topic`: that topic
  only). A skill marked **only with /name** has `disable-model-invocation: true`: Claude never picks it alone.
  **Open** shows its `SKILL.md`; the **…** menu has **Edit with Claude** (a new session, of the skill's topic or
  of `system/harness`, with the request started) and **Share with the community** (Claude prepares it for the
  [community library](https://harness-maxxing.com/community)). **New skill** starts a session that writes one.
- **Shipped with Harness**: the skills below. Every update writes them again, so they only open, read-only.

The page only reads the skills: changes go through Claude (or your editor), never through a form.

A skill can also appear by itself in a topic: when you asked for the same procedure in three sessions, Harness
writes one into the topic's `.claude/skills/` and tells you in Notifications, with **Undo**. A skill of yours with
the same name is never replaced. See [Memory](memory#learning-by-itself-what-agents-and-topics-learned).

## Shipped skills

| Skill | Claude uses it when |
|---|---|
| `memory` | an exchange produced something durable: it records it in the right memory.md |
| `memory-compaction` | memory files grew too long or contradictory (also run daily by a job) |
| `maxxing-setup` | you say "set up Harness Maxxing", or want to finish/verify an installation |
| `maxxing-doctor` | something does not work: UI down, sessions failing, jobs not running |
| `maxxing-telegram` | you configure or troubleshoot the Telegram bridge |
| `maxxing-backup` | you configure, run or restore the backup, or move to a new server |
| `maxxing-cron` | you want something to happen on a schedule |
| `maxxing-tasks` | you talk about your tasks or the board |
| `maxxing-agents` | you want "an agent that…": a lasting role in a topic started by a schedule, a webhook, the feed, Telegram or another agent, or several agents working together (see [Agents](agents)) |
| `maxxing-infra` | you want a site online, a database or a bucket on this server, another server added, or ask "where is X / is it up" (see [Infra](infra)) |
| `maxxing-feed` | you say "notify me when…", or want sales, orders, deployments, e-mails or a script's results reported (webhooks, `maxxing feed post`) |
| `maxxing-webhooks` | you want a URL that a service calls (Stripe, GitHub, a form, n8n, a phone Shortcut) or "when X happens, do Y" without AI: Settings -> Webhooks / Events |
| `maxxing-mail` | you talk about your inbox, mail to answer or sort, drafts, or want an agent to handle a mailbox |
| `maxxing-mcp` | you want Claude to use a service through MCP ("connect the Google Ads MCP"), an MCP tool is missing or needs a sign-in |
| `maxxing-theme` | you want a theme (other colors, your brand's look, a wallpaper behind Glass) or to install one from Community: Settings -> Appearance -> Theme |
| `maxxing-avatar` | you want a special character for your agents (a robot, an animal, a mascot): the + of an agent's Name and look -> Special asks for it |
| `maxxing-browser` | you want Claude to open a site, sign in or fill in a form for you, it says it has no browser, a page is refused or a connection is down |
| `maxxing-devices` | you want Claude to do something on your computer or phone, add a device, or a device is offline, view only or on the wrong screen |
| `maxxing-extension` | you want a dashboard widget (Card, or HTML: a game, a canvas) or a custom page |
| `maxxing-customize` | you want to change the product itself, or an update reports that your customizations need adapting |
| `frame-maxxing` | you ask for Frame Maxxing by name, music, sound effects, captions or an edit of your footage (videos are made with Remotion by default, see [Videos, PDFs and images](tools)) |
| `video-motion-design` | you ask for a Remotion (React) video by name |
| `pdf-document` | you ask for a PDF: a quote, an invoice, a report, a guide |
| `image-edit` | you want images resized, converted, compressed or batch-processed |
| `seo-audit` | you ask for an SEO audit or why a site does not rank |
| `web-scraping` | you want data collected from a website (prices, catalogue, listings…) or a page watched for changes |

You can also name a skill explicitly: "use the maxxing-doctor skill".

`maxxing init` and `maxxing update` keep these up to date. They overwrite only the product skills
(names starting with `maxxing-`, plus `memory`, `memory-compaction`, `video-motion-design`,
`pdf-document`, `image-edit`, `seo-audit` and `web-scraping`, and `frame-maxxing`, which comes from the installed
Frame Maxxing). If a skill with one of
those names already existed, it is moved to `/var/lib/claude-maxxing/trash/skills/` first.

## Adding your own skills

Create a folder with a `SKILL.md`:

```
~/.claude/skills/blog-article/SKILL.md            user level: available in every session
/root/maxxing/.claude/skills/blog-article/SKILL.md  workspace level: included in the memory backup
```

```markdown
---
name: blog-article
description: Write and publish a blog article for the Acme blog. Use when asked for a new article, a draft, or the next subject of the editorial plan.
---

# Blog article

1. Pick the next subject in projects/acme/topics/blog/plan.md ...
2. ...
```

Tips:
- The **description** decides when Claude uses the skill: say *what* it does and *when* to use it.
- Keep the body a precise procedure: steps, paths, commands, checks, what never to do.
- Every skill's name and description is sent with **every** prompt of every session, within a share of the
  context (Claude Code gives it 1 %, Harness 3 % for its sessions: config `skill_listing_fraction`, at most 0.2). Past it, the
  least used skills are listed by their name only and Claude picks them less reliably: `maxxing doctor` tells which
  ones the last session got that way. Keep a skill that only one project uses in that project
  (`projects/<p>/.claude/skills/`: loaded only in its topics). `disable-model-invocation: true` hides a skill from
  Claude entirely (only `/name` starts it): keep it for the ones you always start yourself.
- Put helper scripts next to `SKILL.md` and reference them by path.
- Ask Claude to write the skill for you after you have done a task together once: "turn what we
  just did into a skill".
- Custom skills are never overwritten by updates. Skills under `<workspace>/.claude/skills/` are
  included in the backup; user-level skills in `~/.claude/skills/` are not.
- **Share a skill** in the [community library](https://harness-maxxing.com/community): push its folder (the
  `SKILL.md` and its scripts, no secret) to a public GitHub repository and list it on the site, or create an API key
  there and ask Claude: *"Publish my skill `<name>` to the Harness Maxxing community: follow
  https://harness-maxxing.com/community/publish.md"*. Every listing is reviewed before it appears.
- **A skill from someone else** is instructions Claude will follow, sometimes with scripts: before installing it, read
  what it does with `maxxing community check <folder or zip>` (scripts, hooks, network, keys, downloads; a reading
  aid, not a verdict), then `maxxing community install` copies exactly what was checked into
  `<workspace>/.claude/skills/<name>/`: see [13-page-extensions.md](13-page-extensions.md#what-a-package-does-before-it-is-installed).
- Check how your Claude Code version discovers project-level skills (`claude --help`, Claude Code
  docs) if a workspace skill is not picked up in a topic session; the user level always works.
