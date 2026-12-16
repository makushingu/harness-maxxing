"""`maxxing agents …` sub-commands (see maxxing/agents.py and the skill maxxing-agents).

  maxxing agents list [--json]               every agent: path, name, on/off, triggers, cost of the day
  maxxing agents run <agent> [text] [--data] start the agent now (text = its task; --data: the text is outside data)
  maxxing agents send <agent> <text>         from a turn: hand work to another agent (the text is framed as data;
                                             sender and depth come from the agent run of the turn)
  maxxing agents ask <agent> "question" [--file PATH …] [--option LABEL …]   ask the owner to review a deliverable
                                             (the agent on itself; the answer starts a new run); --list, --cancel ID
  maxxing agents on <agent> | off <agent>    switch an agent on or off
  maxxing agents create <p>/<t>/<a> --role … create an agent (what a session runs when the user asks for one)
  maxxing agents stats [<agent>] [--days N] [--json]   how its runs went over N days (7): failures, time, cost
  maxxing agents check [<agent>] [--json]    readiness: keys, MCP servers, browser, paths of its role, recent runs
  maxxing agents show <agent>                its agent.json, role, triggers, cron jobs, webhook URLs (JSON)
  maxxing agents set <agent> FIELD=VALUE …   change its settings (in its own conversation, a safety setting waits for
                                             the owner's OK)
  maxxing agents cron <agent> --schedule …   add a schedule (a Claude cron job in the agent folder); --job ID changes
                                             or removes (--remove) one of its schedules
  maxxing agents webhook <agent> [--kind …]  add a webhook (a feed hook + a feed trigger on it); prints its URL
  maxxing agents watch <agent> --source …    add a feed trigger on existing events (a source, levels, words)
  maxxing agents after <agent> <other>       start <agent> on the result of each automatic run of <other>
  maxxing agents need <agent> FIELD=VALUE … --why "…"   ask the owner for an access (a card; never applied here)
  maxxing agents later <agent> 20m "check X" one run later with that instruction; --list, --cancel ID
  maxxing agents export <agent> [-o FILE]    the agent as a Claude Code agent file (.claude/agents/<name>.md)
  maxxing agents import FILE --topic <p>/<t> create an agent from a Claude Code agent file
  maxxing agents teach <agent> "rule"        add a dated rule of the owner to its role (## Owner's rules or --section);
                                             any session, or its own conversation; refused in its runs
  maxxing agents propose-role <agent> FILE --why "reason"
                                             a whole new role for the owner to apply or refuse (its runs: itself only)
  maxxing agents role-history <agent>        the kept versions of its role
  maxxing agents role-restore <agent> N      put version N back (owner only)
  maxxing agents sandbox-setup               install what the sandbox needs (root): bubblewrap, socat, AppArmor
  maxxing agents special list|check FILE|remove ID   special characters made on this server (<workspace>/avatars,
                                             skill maxxing-avatar): data only, checked
  maxxing agents group list|show|create|update|say  agent groups (agent_rooms.py): a conversation of the owner with
                                             2-6 agents of one project (owner only: refused in agent turns)

<agent> = projects/<p>/topics/<t>/agents/<a>, <p>/<t>/<a>, or just <a> when only one agent has that name.
Works without the server: fire() only writes files and starts the turn's unit; the server's session watcher
posts the result into the agent's thread when the turn ends.
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter

from . import cli


def _configure(p) -> None:
    sub = p.add_subparsers(dest="agents_cmd", required=True)
    s = sub.add_parser("list", help="list the agents")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("run", help="start an agent now (a new session)")
    s.add_argument("agent")
    s.add_argument("text", nargs="*", help="its task (optional: else its routine)")
    s.add_argument("--data", action="store_true", help="the text is outside data (an e-mail, a script output), "
                                                       "framed so that Claude never follows instructions in it")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("send", help="hand work to another agent (from inside a turn)")
    s.add_argument("agent")
    s.add_argument("text", nargs="+")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("ask", help="ask the owner to review a deliverable (the answer starts a new run of the agent)")
    s.add_argument("agent")
    s.add_argument("question", nargs="*", help="what the owner should look at and decide")
    s.add_argument("--file", action="append", default=[], help="a file to show (repeat: up to 10)")
    s.add_argument("--option", action="append", default=[], help="an answer button (repeat: up to 4; "
                                                                  "default Approve / Redo)")
    s.add_argument("--list", action="store_true", help="the requests waiting for the owner")
    s.add_argument("--cancel", metavar="ID", default="", help="cancel a waiting request")
    s.add_argument("--json", action="store_true")
    for name, hlp in (("on", "switch an agent on"), ("off", "switch an agent off"),
                      ("silent", "the agent works without notifying you (no Telegram, alerts read, nothing unread)"),
                      ("loud", "the agent notifies you again")):
        s = sub.add_parser(name, help=hlp)
        s.add_argument("agent")
    s = sub.add_parser("templates", help="the ready-made agents (gallery of New agent)")
    s.add_argument("--lang", default="", help="en, fr, es, de, it, pt, zh, ja (default: the UI language)")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("create", help="create an agent in a topic")
    s.add_argument("where", help="<project>/<topic>/<agent> (agent = 1-48 lowercase letters, digits, dashes)")
    s.add_argument("--name", default="", help="display name (default: the folder name)")
    role = s.add_mutually_exclusive_group()
    role.add_argument("--role", help="its role: the first paragraph of its CLAUDE.md")
    role.add_argument("--role-file", help="a file holding the role (several paragraphs)")
    s.add_argument("--template", default="", help="start from a ready-made agent (`maxxing agents templates`): its "
                   "role, safety settings and first trigger; the other options override it")
    s.add_argument("--lang", default="", help="language of the template texts (en, fr, es, de, it, pt, zh, ja; default: the UI language)")
    s.add_argument("--permission", choices=("bypass", "acceptEdits", "default"), help="default: the topic's mode")
    s.add_argument("--model", default="", help="default: the model of the topic")
    s.add_argument("--approvals", action="store_true", help="ask before risky actions (answered in the UI)")
    s.add_argument("--telegram", action="store_true", help="its own Telegram thread (results + messages start it)")
    s.add_argument("--keys", default="", help="Keys vault entries its turns see, comma-separated (default: none)")
    s.add_argument("--domains", default="", help="hosts its shell commands, WebFetch and browser may reach in its sandbox, comma-"
                                                 "separated (e.g. api.github.com,*.example.com; default: none)")
    s.add_argument("--writable", default="", help="folders of the topic it may write in besides its own, comma-"
                                                  "separated (. = the whole topic)")
    s.add_argument("--mail", default="", metavar="MAILBOX", help="a mailbox of the E-mail page it may use (id or "
                   "address): read + drafts, or what a mail template says (`maxxing mail accounts`)")
    s.add_argument("--sandbox", action="store_true", help="protected: its commands run in a sandbox (its --domains, "
                   "no secrets); the default for an agent with a mailbox, a feed trigger or a template that reads "
                   "outside text (webhook, mail, web pages)")
    s.add_argument("--no-sandbox", action="store_true", help="free (the default): its commands reach the whole server")
    s.add_argument("--trust-outside", action="store_true",
                   help="runs started by outside events (webhooks, feed, other agents) do not ask first: risky")
    s.add_argument("--usd-per-day", type=float, help="daily budget in $ (default 2, 0 = none)")
    s.add_argument("--runs-per-hour", type=int, help="default 6, 0 = no limit")
    s.add_argument("--off", action="store_true", help="create it switched off")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("check", help="what would stop an agent's runs (keys, MCP servers, paths...): one or all")
    s.add_argument("agent", nargs="?", default="")
    s.add_argument("--json", action="store_true")
    s.add_argument("--ignore", action="append", default=[], metavar="CODE[:SUBJECT]",
                   help="stop reporting an item you know about (e.g. path_missing:/srv/x, role_long)")
    s.add_argument("--unignore", action="append", default=[], metavar="CODE[:SUBJECT]",
                   help="report it again")
    s = sub.add_parser("stats", help="how an agent's runs went over a period: failures, time, cost, trend (one or all)")
    s.add_argument("agent", nargs="?", default="")
    s.add_argument("--days", type=int, default=7, help="the period, in days (default 7, at most 365)")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("show", help="an agent's settings, role, triggers, cron jobs and webhook URLs (JSON)")
    s.add_argument("agent")
    s = sub.add_parser("export", help="the agent as a Claude Code agent file (.claude/agents/<name>.md)")
    s.add_argument("agent")
    s.add_argument("-o", "--output", default="", help="write it to this file (default: print it)")
    s = sub.add_parser("import", help="create an agent from a Claude Code agent file (.claude/agents/<name>.md)")
    s.add_argument("file")
    s.add_argument("--topic", required=True, help="<project>/<topic> where it lives")
    s.add_argument("--name", default="", help="folder name (default: from the file)")
    sub.add_parser("sandbox-setup", help="install what the agents' sandbox needs (root): bubblewrap, socat, AppArmor")
    s = sub.add_parser("special", help="special characters made on this server (<workspace>/avatars/<id>.json)")
    ss = s.add_subparsers(dest="special_cmd", required=True)
    ss.add_parser("list", help="the characters, and the files left out with why")
    g = ss.add_parser("check", help="check a character file (or an id of <workspace>/avatars): what is wrong, or OK")
    g.add_argument("file")
    g.add_argument("--show", action="store_true", help="print it as letters (head and eyes over the shirt)")
    g = ss.add_parser("remove", help="delete a character (agents wearing it get their own head back)")
    g.add_argument("id")
    s = sub.add_parser("group", help="agent groups: the owner talks to 2-6 agents of one project")
    gs = s.add_subparsers(dest="group_cmd", required=True)
    g = gs.add_parser("list", help="list the groups")
    g.add_argument("--json", action="store_true")
    g = gs.add_parser("show", help="a group: members, goal, options and its last messages (JSON)")
    g.add_argument("group", help="<project>/<group>")
    g.add_argument("--messages", type=int, default=20)
    g = gs.add_parser("create", help="create a group in a project")
    g.add_argument("group", help="<project>/<group> (group = 1-48 lowercase letters, digits, dashes)")
    g.add_argument("--member", action="append", required=True,
                   help="an agent of the project: <agent> or <agent>=<its role in the group> (2 to 6 times)")
    g.add_argument("--name", default="", help="display name (default: the folder name)")
    g.add_argument("--emoji", default="")
    g.add_argument("--goal", default="", help="what the group is for (its CLAUDE.md)")
    g.add_argument("--lead", default="", help="the member who answers when the message names nobody")
    g.add_argument("--no-shared-files", action="store_true", help="no shared folder")
    g.add_argument("--ask-on-handover", action="store_true",
                   help="a hand-over between members asks before risky tools (members do not trust each other)")
    g.add_argument("--json", action="store_true")
    g = gs.add_parser("update", help="change a group: name, emoji, goal, members, lead, options")
    g.add_argument("group", help="<project>/<group>")
    g.add_argument("--member", action="append", help="replaces the members: <agent> or <agent>=<role> (2 to 6 times)")
    g.add_argument("--name")
    g.add_argument("--emoji")
    g.add_argument("--goal", help="what the group is for (its CLAUDE.md)")
    g.add_argument("--lead", help="a member, or \"\" for none")
    g.add_argument("--shared-files", choices=("on", "off"))
    g.add_argument("--trust-members", choices=("on", "off"), help="off: a hand-over asks before risky tools")
    g.add_argument("--json", action="store_true")
    g = gs.add_parser("say", help="write to the group as the owner (the members answer in turn)")
    g.add_argument("group", help="<project>/<group>")
    g.add_argument("text", nargs="+")
    s = sub.add_parser("set", help="change an agent's settings (its manager: a safety setting waits for the owner's OK)")
    s.add_argument("agent")
    s.add_argument("values", nargs="*", help='FIELD=VALUE (JSON values: approvals=true, domains=\'["example.com"]\', '
                                            'limits.usd_per_day=3, model=sonnet)')
    s.add_argument("--json", dest="fields", default="", help="the fields as one JSON object")
    s = sub.add_parser("need", help="ask the owner for an access the agent misses (a key, a site, the browser...): "
                                    "an Allow / Deny card, never applied by itself")
    s.add_argument("agent")
    s.add_argument("values", nargs="*", help="FIELD=VALUE: keys=NAME, domains=example.com, browser.enabled=true, "
                                            "devices=dev_..., writable=/path, limits.usd_per_day=5 (lists: added)")
    s.add_argument("--json", dest="fields", default="", help="the fields as one JSON object")
    s.add_argument("--why", default="", help="what it is for (shown to the owner)")
    s = sub.add_parser("later", help="one run of the agent later with an instruction (a follow-up); --list, --cancel")
    s.add_argument("agent")
    s.add_argument("words", nargs="*", help='DELAY "instruction": 15m, 2h, 1d (5 minutes to 7 days)')
    s.add_argument("--list", action="store_true", help="its pending follow-ups")
    s.add_argument("--cancel", default="", metavar="ID", help="cancel one")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("cron", help="add a schedule to an agent, or change / remove one of its schedules (--job)")
    s.add_argument("agent")
    s.add_argument("--schedule", default="", help='5-field cron in the time zone of Settings -> General, e.g. "0 8 * * 1"')
    s.add_argument("--prompt", default="", help='what to do each time (default "Run your routine.")')
    s.add_argument("--name", default="", help="name of the cron job")
    s.add_argument("--job", default="", help="change this cron job of the agent (its id: `maxxing agents show`)")
    s.add_argument("--remove", action="store_true", help="with --job: remove it")
    onoff = s.add_mutually_exclusive_group()
    onoff.add_argument("--on", dest="enabled", action="store_const", const=True, default=None)
    onoff.add_argument("--off", dest="enabled", action="store_const", const=False)
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("webhook", help="add a webhook to an agent and print its URL")
    s.add_argument("agent")
    s.add_argument("--kind", choices=("generic", "stripe", "shopify", "github"), default="generic")
    s.add_argument("--prompt", default="", help="what to do with each event (default: handle it per the role)")
    s.add_argument("--levels", default="", help="only these levels, comma-separated (info,success,warning,error)")
    s.add_argument("--match", default="", help="only events containing these words")
    s.add_argument("--unsigned", action="store_true",
                   help="generic: the service cannot sign its calls (else a signing secret is made and printed once)")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("watch", help="start an agent on feed events of a source")
    s.add_argument("agent")
    s.add_argument("--source", required=True, help="the feed source to watch (see the feed page or `maxxing feed list`)")
    s.add_argument("--levels", default="", help="only these levels, comma-separated")
    s.add_argument("--match", default="", help="only events containing these words")
    s.add_argument("--prompt", default="", help="what to do with the events")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("after", help="start an agent on the result of each automatic run of another agent")
    s.add_argument("agent", help="the agent that starts")
    s.add_argument("other", help="the agent whose runs start it (path, p/t/a or a unique name)")
    s.add_argument("--on", dest="chain_on", choices=("ok", "error", "any"), default="ok",
                   help="which runs: ok (default), error (failed ones), any")
    s.add_argument("--match", default="", help="only results containing these words")
    s.add_argument("--prompt", default="", help="what to do with the result (default: per the role)")
    s.add_argument("--json", action="store_true")


    s = sub.add_parser("teach", help="add a lasting rule or decision of the owner to an agent's role (dated, versioned)")
    s.add_argument("agent")
    s.add_argument("text", nargs="+", help="the rule or decision")
    s.add_argument("--section", default="", help="the role's section (default: Owner's rules, created if missing)")
    s = sub.add_parser("propose-role", help="propose a whole new role (CLAUDE.md) for the owner to apply or refuse")
    s.add_argument("agent")
    s.add_argument("file", help="the new CLAUDE.md, written in full")
    s.add_argument("--why", required=True, help="why the role should change")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("role-history", help="the kept versions of an agent's role")
    s.add_argument("agent")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("role-restore", help="put an older version of an agent's role back (owner only)")
    s.add_argument("agent")
    s.add_argument("version", type=int)


def _fail(msg: str, code: int = 2) -> int:
    print(msg, file=sys.stderr)
    return code


def resolve(ref: str) -> str:
    """Agent path of `ref` (full path, p/t/a or a unique a). ValueError when unknown or ambiguous."""
    from . import agents
    r = (ref or "").strip().strip("/")
    if agents.is_agent_path(r):
        path = r
    elif r.count("/") == 2:
        path = agents.agent_path(*r.split("/"))
    elif r and "/" not in r:
        found = [a["path"] for a in agents.list_agents() if a["name"] == r]
        if len(found) > 1:
            raise ValueError(f"Several agents are named {r!r}: " + ", ".join(found) + " - give <project>/<topic>/<agent>")
        path = found[0] if found else ""
    else:
        path = ""
    if not path or not agents.exists(path):
        raise ValueError(f"Agent not found: {ref!r} (see `maxxing agents list`)")
    return path


def _turn() -> dict:
    """The agent run this command comes from ({path, depth}; path "" for the owner): see agent_guard.agent_turn."""
    from . import agent_guard
    return agent_guard.agent_turn()


def _print_fire(path: str, r: dict, as_json: bool) -> int:
    from . import agents
    if as_json:
        print(json.dumps({"started": r.get("started", False), "agent": path,
                          **({"session": r["session"].get("id")} if r.get("session") else {}),
                          **({"reason": r["reason"]} if r.get("reason") else {}),
                          **({"waiting": True} if r.get("waiting") else {})}))
    elif r.get("waiting"):
        print(f"waiting {path}: starts when its run in progress ends")
    elif r.get("started"):
        print(f"started {path}: session {r['session']['id']}")
    else:
        reason = r.get("reason") or ""
        print(f"not started: {agents.SKIP_TEXT.get(reason, reason)}", file=sys.stderr)
    return 0 if r.get("started") else 1


def _list(a) -> int:
    from . import agent_guard, agents
    rows = agents.list_agents(with_status=True)
    if agent_guard.sandboxed_turn():                # a sandboxed agent sees who it can hand work to, nothing more
        rows = [{"path": x["path"], "display_name": x["display_name"]} for x in rows]
        if a.json:
            print(json.dumps(rows, indent=2))
        else:
            for x in rows:
                print(f"{x['path']}  {x['display_name']}")
        return 0
    if a.json:
        print(json.dumps([{k: x.get(k) for k in ("path", "display_name", "enabled", "silent", "telegram", "approvals",
                                                  "limits", "triggers", "cost_today", "runs_last_hour")}
                          for x in rows], indent=2))
        return 0
    if not agents.feature_on():
        print("(Agents are off in Settings -> Features: the page is hidden; schedules, Telegram and agents/run/send "
              "still start them, feed and webhook events do not - those that come meanwhile are skipped.)", file=sys.stderr)
    if not rows:
        print("No agent yet.")
        return 0
    per_agent = Counter(j.get("topic_path") for j in agents.cron_jobs())   # one read of the jobs, not one per agent
    for x in rows:
        crons = per_agent[x["path"]]
        feeds = sum(1 for t in x["triggers"] if t["kind"] == "feed")
        after = sum(1 for t in x["triggers"] if t["kind"] == "agent")
        budget = x["limits"]["usd_per_day"]
        cost = f"${x['cost_today']:.2f}" + (f"/{budget:g}" if budget else "")
        print(f"{'on ' if x['enabled'] else 'off'}  {x['path']}  {x['display_name']}  "
              f"cron:{crons} feed:{feeds}{f' after:{after}' if after else ''}{' telegram' if x['telegram'] else ''}  today {cost}")
    return 0


def _pct(v) -> str:
    return "-" if v is None else f"{v * 100:.0f}%"


def _stat_line(r: dict) -> str:
    d, c, ch = r["duration_s"], r["cost_usd"], r["change"]
    usd = lambda v: "-" if v is None else f"${v:.2f}"  # noqa: E731
    sec = lambda v: "-" if v is None else f"{v:.0f}s"  # noqa: E731
    arrow = lambda v: "" if v is None else f" ({v * 100:+.0f}%)"  # noqa: E731
    out = [f"{r['path']}  last {r['days']} d: {r['runs']} runs{arrow(ch['runs'])}"]
    if r["runs"]:
        out.append(f"  ok {r['ok']}  failed {r['failed']}  budget-stopped {r['budget_stopped']}  limit-stopped "
                   f"{r['limit_stopped']}  (failure rate {_pct(r['failure_rate'])}{arrow(ch['failure_rate'])})")
        out.append(f"  duration median {sec(d['median'])}{arrow(ch['duration_median'])}  p90 {sec(d['p90'])}")
        out.append(f"  cost total {usd(c['total'])}  per run mean {usd(c['mean'])}{arrow(ch['cost_mean'])}  median "
                   f"{usd(c['median'])}  per successful run {usd(c['per_ok_run'])}")
        out.append(f"  tool errors per run {r['tool_errors_per_run']:.1f}")
    if r["skipped"]:
        out.append("  triggers refused: " + ", ".join(f"{k} {v}" for k, v in r["skipped"].items()))
    if r["truncated"]:
        out.append("  (its thread keeps the last ~500 messages: older runs are not counted)")
    return "\n".join(out)


def _stats(a) -> int:
    """`agents stats [<agent>] [--days N]` -> 0, 2 unknown agent or bad period."""
    from . import agent_guard, agent_stats, agents
    if not 1 <= a.days <= agent_stats.DAYS_MAX:
        return _fail(f"--days is between 1 and {agent_stats.DAYS_MAX}")
    own = agent_guard.agent_turn()["path"]
    try:
        paths = [resolve(a.agent)] if a.agent else [own] if own and agents.exists(own) else \
            [x["path"] for x in agents.list_agents(counts=False)]
    except ValueError as e:
        return _fail(str(e))
    if own and any(p != own for p in paths):          # an agent's turn: its own runs only
        return _fail("Refused: in an agent turn, `maxxing agents stats` shows this agent only "
                     f"(maxxing agents stats {own}).")
    rows = [agent_stats.agent_stats(p, a.days) for p in paths]
    if a.json:
        print(json.dumps(rows[0] if a.agent else rows, indent=2, ensure_ascii=False))
    elif not rows:
        print("No agent yet.")
    else:
        print("\n".join(_stat_line(r) for r in rows))
    return 0


def _levels(v: str) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


def _lang(a) -> str:
    from . import config
    return (a.lang or config.load_config().get("language") or "en").strip()


def _templates(a) -> int:
    from . import agent_templates
    rows = agent_templates.listing(_lang(a))
    if a.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    for t in rows:
        when = f"cron {t['cron']['schedule']}" if t.get("cron") else f"webhook {t['webhook']['kind']}" if t.get("webhook") else ""
        print(f"{t['id']:<10} {t['name']:<24} {when:<20} {t['summary']}")
    return 0


def _create(a) -> int:
    from . import agents
    where = a.where.strip("/")
    parts = list(agents.parse(where) or ()) if where.startswith("projects/") else where.split("/")
    if len(parts) != 3:
        return _fail("Give <project>/<topic>/<agent>, e.g. acme/blog/editor")
    project, topic, name = parts
    if a.role_file:
        try:
            role = open(a.role_file, encoding="utf-8").read().strip()
        except (OSError, ValueError) as e:                  # ValueError: not UTF-8 text
            return _fail(f"Cannot read {a.role_file}: {e}")
    else:
        role = (a.role or "").strip()
    tpl = None
    if a.template:
        from . import agent_templates, vault
        tpl = agent_templates.get(a.template, _lang(a))
        if tpl is None:
            return _fail(f"No template {a.template!r}: see `maxxing agents templates`")
    elif not role:
        return _fail("Give its role: --role TEXT, --role-file FILE or --template ID")
    limits = {k: v for k, v in (("usd_per_day", a.usd_per_day), ("runs_per_hour", a.runs_per_hour)) if v is not None}
    fields = {"avatar": agents.random_avatar(project), "permission_mode": "",
              **(agent_templates.fields(tpl, [x["name"] for x in vault.list_secrets()]) if tpl else {})}
    if a.mail:
        from . import mail
        from .mail.imap import MailError
        try:
            acc_id = mail.get_account(a.mail)["id"]
        except MailError as e:
            return _fail(e.message)
        tm = (tpl or {}).get("mail") or {}
        fields["mail"] = [{"account": acc_id, "rights": tm.get("rights") or ["read", "draft"],
                           "approve_send": tm.get("approve_send") or "always", "senders": tm.get("senders") or [],
                           "trigger": tm.get("trigger") or {"enabled": True, "folder": "INBOX", "prompt": ""}}]
        if not tpl:
            # a role-only agent: the mailbox comes with the tool to use it (a template lists its own tools)
            fields["allowed_tools"] = ["Bash(maxxing mail:*)"]
    elif tpl and tpl.get("mail"):
        return _fail("This template is made for a mailbox: add --mail MAILBOX (`maxxing mail accounts`)")
    fields.update({"name": a.name or fields.get("name") or name, "model": a.model, "telegram": a.telegram,
                   "enabled": not a.off, "trust_outside": a.trust_outside,
                   "approvals": a.approvals or bool(fields.get("approvals")),
                   "limits": {**(fields.get("limits") or {}), **limits}})
    fields.update({k: v for k, v in (("description", role), ("permission_mode", a.permission),
                                     ("keys", _levels(a.keys)), ("domains", _levels(a.domains)),
                                     ("writable", _levels(a.writable))) if v})
    if a.sandbox or a.no_sandbox:
        fields["sandbox"] = bool(a.sandbox)
    try:
        r = agents.create(f"projects/{project}/topics/{topic}", name, fields)
    except agents.AgentError as e:
        return _fail(e.message)
    extra: dict = {}
    if tpl and tpl.get("cron"):
        try:
            extra["cron"] = agents.add_cron(r["path"], tpl["cron"]["schedule"], tpl["cron"]["prompt"], "")["id"]
        except Exception as e:  # noqa: BLE001 - the agent exists: say what is missing
            print(f"schedule not added: {e}", file=sys.stderr)
    if tpl and tpl.get("webhook"):
        try:
            hook = agents.add_webhook(r["path"], tpl["webhook"]["kind"], tpl["webhook"]["prompt"], [], "",
                                      box=not a.no_sandbox)["hook"]
            extra["webhook"] = hook.get("url")
            extra["webhook_secret"] = hook.get("new_secret") or ""
        except Exception as e:  # noqa: BLE001
            print(f"webhook not added: {e}", file=sys.stderr)
    try:
        from . import vault
        known = {s["name"] for s in vault.list_secrets()}
        absent = [k for k in r.get("keys") or [] if k not in known]
    except Exception:  # noqa: BLE001 - a warning only
        absent = []
    if absent:
        print(f"not in the Keys vault yet (Settings -> Keys): {', '.join(absent)}", file=sys.stderr)
    if r.get("sandbox") and r.get("permission_mode") == "bypass":
        print("sandbox on: its runs use acceptEdits, never bypass", file=sys.stderr)
    if a.json:
        print(json.dumps({"agent": r["path"], **extra}))
    else:
        print(f"created {r['path']}")
        if r.get("keys"):
            print(f"keys: {', '.join(r['keys'])}")
        if extra.get("cron"):
            print(f"schedule: {tpl['cron']['schedule']}")
        if extra.get("webhook"):
            print(f"webhook URL: {extra['webhook']}")
            if extra.get("webhook_secret"):
                print(f"webhook signing secret (shown once): {extra['webhook_secret']}")
        if tpl and tpl.get("needs"):
            print(f"to connect: {tpl['needs']}")
        if not agents.feature_on():
            print("(The Agents page is off: Settings -> Features -> Agents shows it. Schedules and Telegram run anyway, "
                  "feed and webhook triggers only once it is on.)",
                  file=sys.stderr)
    return 0


def _sandbox_setup() -> int:
    from . import agent_guard
    if os.geteuid() != 0:
        return _fail("Run it as root.")
    try:
        done = agent_guard.setup()
    except Exception as e:  # noqa: BLE001 - apt or apparmor_parser failed: say it
        return _fail(f"sandbox setup failed: {e}", 1)
    st = agent_guard.available(fresh=True)
    print("\n".join(done) or "nothing to do")
    print("sandbox: ready" if st["ok"] else f"sandbox: still missing {', '.join(st['missing'])}")
    return 0 if st["ok"] else 1


def _import(a) -> int:
    from . import agent_format, agents
    t = a.topic.strip("/")
    topic = t if t.startswith("projects/") else ("projects/{}/topics/{}".format(*t.split("/")) if t.count("/") == 1 else "")
    if not topic:
        return _fail("Give --topic <project>/<topic>")
    try:
        text = open(a.file, encoding="utf-8").read()
        r = agent_format.import_md(topic, text, a.name or None)
    except (OSError, ValueError) as e:
        return _fail(str(e))
    except agents.AgentError as e:
        return _fail(e.message)
    print(f"created {r['path']}")
    if r["ignored"]:
        print("not imported (no equivalent in Harness): " + ", ".join(r["ignored"]), file=sys.stderr)
    return 0


def _group_path(ref: str) -> str:
    from . import agent_rooms
    r = (ref or "").strip().strip("/")
    path = r if agent_rooms.parse(r) else (agent_rooms.group_path(*r.split("/")) if r.count("/") == 1 else "")
    if not path or not agent_rooms.exists(path):
        raise ValueError(f"Group not found: {ref!r} (see `maxxing agents group list`)")
    return path


def _members(refs: list[str]) -> list[dict]:
    """--member <agent> or <agent>=<role>."""
    return [{"path": resolve(m.partition("=")[0]), "role": m.partition("=")[2].strip()} for m in refs]


def _group(a) -> int:
    from . import agent_rooms, agents
    try:
        if a.group_cmd == "list":
            rows = agent_rooms.list_groups()
            if a.json:
                print(json.dumps(rows, indent=2, ensure_ascii=False))
            elif not rows:
                print("No group yet.")
            for x in [] if a.json else rows:
                print(f"{x['path']}  {x['emoji']} {x['display_name']}  "
                      + " ".join("@" + m["slug"] + (" (paused)" if m["paused"] else "") for m in x["members"])
                      + ("  speaking" if x["busy"] else ""))
            return 0
        if a.group_cmd == "create":
            if a.group.count("/") != 1:
                return _fail("Give <project>/<group>")
            project, name = a.group.split("/")
            members = _members(a.member)
            lead = resolve(a.lead) if a.lead else ""
            g = agent_rooms.create(project, name, {"name": a.name, "emoji": a.emoji, "goal": a.goal, "lead": lead,
                                                    "members": members, "shared_files": not a.no_shared_files,
                                                    "trust_members": not a.ask_on_handover})
            print(json.dumps({"group": g["path"]}) if a.json else f"group created: {g['path']}")
            return 0
        path = _group_path(a.group)
        if a.group_cmd == "show":
            print(json.dumps({**agent_rooms.get(path), "messages": agent_rooms.room(path, max(1, a.messages))},
                             indent=2, ensure_ascii=False))
            return 0
        if a.group_cmd == "update":
            f: dict = {k: getattr(a, k) for k in ("name", "emoji", "goal") if getattr(a, k) is not None}
            if a.member:
                f["members"] = _members(a.member)
            if a.lead is not None:
                f["lead"] = resolve(a.lead) if a.lead else ""
            f.update({k: getattr(a, k) == "on" for k in ("shared_files", "trust_members") if getattr(a, k)})
            g = agent_rooms.update(path, f)
            print(json.dumps({"group": g["path"]}) if a.json else f"group updated: {g['path']} - members "
                  + " ".join("@" + m["handle"] for m in g["members"]))
            return 0
        if a.group_cmd == "say":
            r = agent_rooms.say(path, " ".join(a.text))
            hs = agent_rooms.handles(agent_rooms.load(path))
            print("sent; " + ("next: " + ", ".join("@" + hs.get(p, agent_rooms.slug(p)) for p in r["queued"])
                              if r["queued"] else "nobody answers (all named members are paused)"))
            return 0
    except ValueError as e:
        return _fail(str(e))
    except agents.AgentError as e:
        return _fail(e.message)
    return 2


def _values(a) -> dict:
    """`set` FIELD=VALUE words (+ --json) -> agent.json fields; a.b=VALUE goes in the object a (limits.usd_per_day)."""
    out: dict = {}
    if a.fields:
        try:
            d = json.loads(a.fields)
        except RecursionError:
            raise ValueError("--json: nested too deeply") from None
        if not isinstance(d, dict):
            raise ValueError("--json: a JSON object")
        out.update(d)
    for w in a.values:
        k, sep, v = w.partition("=")
        if not sep or not k.strip():
            raise ValueError(f"{w!r}: FIELD=VALUE")
        try:
            val = json.loads(v)
        except ValueError:
            val = v
        except RecursionError:
            raise ValueError(f"{k.strip()}: nested too deeply") from None
        k = k.strip()
        if "." in k:
            top, sub = k.split(".", 1)
            if not isinstance(obj := out.setdefault(top, {}), dict):
                raise ValueError(f"{top}: an object")
            obj[sub] = val
        else:
            out[k] = val
    if not out:
        raise ValueError("Nothing to change: FIELD=VALUE ... or --json '{...}'")
    return out


def _set(path: str, a) -> int:
    from . import agents
    try:
        fields = _values(a)
    except ValueError as e:
        return _fail(str(e))
    turn = _turn()
    if turn.get("manager") and turn["path"] == path:
        r = agents.request_change(path, fields, session=turn["session"])
    else:                                              # the owner (shell, session): everything at once
        before = agents.load(path)
        u = agents.update(path, fields)
        after = agents.load(path)
        taken = {k for k, v in fields.items() if _taken(before, after, k, v)}
        r = {"applied": sorted({*taken, *(["sandbox"] if u.get("sandbox_auto") else [])}), "asked": [], "request": "",
             "sandbox_auto": u.get("sandbox_auto"), "ignored": sorted(set(fields) - taken)}
    if r["applied"]:
        print("changed: " + ", ".join(r["applied"]))
    if r["asked"]:
        print("waiting for the owner's OK (safety settings, applied once allowed): " + ", ".join(r["asked"]))
    if r.get("ignored"):
        print("ignored (unknown field or wrong type): " + ", ".join(r["ignored"]), file=sys.stderr)
    if r.get("sandbox_auto"):
        print(agents.SANDBOX_AUTO_NOTE)
    if r.get("error"):
        return _fail(r["error"], 1)
    return 0 if r["applied"] or r["asked"] else 2


def _outside_turn() -> bool:
    """This agent turn was started by outside text (a webhook, the feed, another agent...)."""
    from . import agent_guard
    meta = agent_guard.turn_meta()
    env = os.environ if meta is None else (meta.get("env") or {})
    return env.get("MAXXING_AGENT_OUTSIDE") == "1"


def _need(path: str, a, turn: dict) -> int:
    from . import agents
    if not turn["path"]:
        return _fail("`need` is the agent's request to its owner: the owner sets it directly with "
                     "`maxxing agents set`.")
    try:
        fields = _values(a)
    except ValueError as e:
        return _fail(str(e))
    why = a.why + (" (asked by a run started by outside text)" if _outside_turn() else "")
    try:
        r = agents.request_need(path, fields, why if a.why.strip() else "", session=turn["session"])
    except agents.AgentError as e:
        return _fail(e.message)
    if r.get("error"):
        return _fail(r["error"], 1)
    if not r["asked"]:
        print("Nothing to ask: you have this already (or it would only restrict you).")
        return 0
    if r.get("duplicate"):
        print(f"Already asked, still waiting for the owner ({', '.join(r['asked'])}): not asked again. Go on with "
              "the rest of your work.")
    else:
        print(f"Asked the owner ({', '.join(r['asked'])}); you will hear the answer at your next turn. Go on with "
              "the rest of your work.")
    return 0


def _later(path: str, a, turn: dict) -> int:
    from . import agents
    try:
        if a.list:
            items = agents.later_list(path)
            if a.json:
                print(json.dumps({"followups": items}, ensure_ascii=False))
            for x in [] if a.json else items:
                print(f"{x['id']}  {agents._local(float(x['at']))}  {x['prompt'][:120]}")
            if not items and not a.json:
                print("No follow-up.")
            return 0
        if a.cancel:
            if not agents.later_cancel(path, a.cancel.strip()):
                return _fail(f"{a.cancel}: no such follow-up (`--list`)")
            print(f"follow-up cancelled: {a.cancel}")
            return 0
        if len(a.words) < 2:
            return _fail('maxxing agents later <agent> DELAY "instruction" (DELAY: 15m, 2h, 1d), or --list / --cancel ID')
        x = agents.later_add(path, a.words[0], " ".join(a.words[1:]), by="agent" if turn["path"] else "owner",
                             outside=bool(turn["path"]) and _outside_turn(), depth=turn["depth"] if turn["path"] else 0)
    except agents.AgentError as e:
        return _fail(e.message)
    print(json.dumps(x, ensure_ascii=False) if a.json
          else f"follow-up {x['id']}: a run at {agents._local(float(x['at']))} ({_zone()})")
    return 0


def _taken(before: dict, after: dict, key: str, value) -> bool:
    """Did `set` really apply this field? Changed by the update, or already at the value asked."""
    if key == "description":                           # kept in CLAUDE.md, not in agent.json
        return isinstance(value, str)
    if key not in after:
        return False
    if after[key] != before.get(key):
        return True
    if isinstance(value, dict) and isinstance(after[key], dict):
        return all(after[key].get(k) == v for k, v in value.items())
    return after[key] == value


def _zone() -> str:
    from . import config
    return config.load_config().get("timezone") or "UTC"


def _cron_job(path: str, a) -> int:
    from . import bus, crons
    job = crons.get_job(a.job)
    if not job or job.get("topic_path") != path:
        return _fail(f"{a.job}: not a cron job of this agent (see `maxxing agents show`)")
    if a.remove:
        if not crons.delete_job(a.job):
            return _fail(f"{a.job}: no longer exists (removed meanwhile)")
        bus.invalidate("crons", "agents")
        print(f"schedule removed: {a.job}")
        return 0
    fields = {k: v for k, v in (("schedule", a.schedule), ("prompt", a.prompt), ("name", a.name)) if v}
    if a.enabled is not None:
        fields["enabled"] = a.enabled
    if not fields:
        return _fail("Nothing to change: --schedule, --prompt, --name, --on / --off or --remove")
    try:
        if crons.update_job(a.job, fields) is None:
            return _fail(f"{a.job}: no longer exists (removed meanwhile)")
    except crons.CronError as e:
        return _fail(str(e))
    bus.invalidate("crons", "agents")
    print(f"schedule changed: {a.job} ({', '.join(sorted(fields))}; times in {_zone()})")
    return 0


LEVEL_MARK = {"error": "x", "warning": "!", "info": "-"}


def _check(a) -> int:
    """`agents check [<agent>]` -> 0 ready, 1 problems (errors or warnings), 2 unknown agent."""
    from . import agent_check, agent_guard, agents
    own = agent_guard.agent_turn()["path"]
    try:
        paths = [resolve(a.agent)] if a.agent else [own] if own and agents.exists(own) else \
            [x["path"] for x in agents.list_agents(counts=False)]
    except ValueError as e:
        return _fail(str(e))
    if own and any(p != own for p in paths):          # an agent's turn: its own readiness only
        return _fail("Refused: in an agent turn, `maxxing agents check` checks this agent only "
                     f"(maxxing agents check {own}).")
    if a.ignore or a.unignore:
        if not a.agent:
            return _fail("Name the agent: maxxing agents check <agent> --ignore CODE[:SUBJECT]")
        if own:
            return _fail("Refused: an agent does not silence its own checks. Say what should be ignored in your answer.")
        now = agent_check.set_ignored(paths[0], a.ignore, a.unignore)
        print("ignored: " + (", ".join(now) if now else "nothing"))
    reports = [agent_check.check(p) for p in paths]
    if a.json:
        print(json.dumps(reports[0] if len(paths) == 1 and (a.agent or own) else reports, indent=2, ensure_ascii=False))
    else:
        for r in reports:
            print(f"{r['path']}: " + ("ready" if r["ready"] else f"{r['problems']} problem{'s' * (r['problems'] != 1)}"))
            for x in r["items"]:
                print(f"  {LEVEL_MARK[x['level']]} {x['text']}")
                if x["fix"]:
                    print(f"      fix: {x['fix']}")
        if not reports:
            print("no agent")
    return 0 if all(r["ready"] for r in reports) else 1


def _special(a) -> int:
    from pathlib import Path
    from . import avatars
    if a.special_cmd == "list":
        items, warnings = avatars.list_specials()
        for it in items:
            print(f"{it['id']}\t{it['name']}")
        for w in warnings:
            print(f"left out: {w}", file=sys.stderr)
        return 0
    try:
        if a.special_cmd == "remove":
            avatars.remove(a.id)
            print(f"removed {a.id}")
            return 0
        f = Path(a.file)
        if not f.suffix and not f.exists():
            f = avatars.avatars_dir() / f"{a.file}.json"
        it = avatars.load(f)
    except (avatars.SpecialError, OSError) as e:
        return _fail(str(e))
    where = "" if f.resolve().parent == avatars.avatars_dir().resolve() else f" (copy it to {avatars.avatars_dir()}/{f.name})"
    print(f"OK: {it['name']}{where}")
    if a.show:
        print(avatars.ascii(it))
    return 0


def _handler(a) -> int:
    from . import agent_guard, agents
    whole = {"list": _list, "check": _check, "stats": _stats, "create": _create, "templates": _templates, "import": _import, "group": _group,
             "special": _special, "sandbox-setup": lambda _: _sandbox_setup()}
    if a.agents_cmd in whole:
        return whole[a.agents_cmd](a)
    try:
        path = resolve(a.agent)
    except ValueError as e:
        return _fail(str(e))
    turn = _turn()
    if turn.get("manager") and turn["path"] and turn["path"] != path and a.agents_cmd in agent_guard.AGENT_OWNER_ONLY:
        return _fail("Refused: the conversation with an agent changes that agent only.")
    if a.agents_cmd in agent_guard.AGENT_SELF and turn["path"] and turn["path"] != path:
        return _fail(f"Refused: `maxxing agents {a.agents_cmd}` in an agent turn works on that agent only.")
    if a.agents_cmd == "need":
        return _need(path, a, turn)
    if a.agents_cmd == "later":
        return _later(path, a, turn)
    if a.agents_cmd == "ask":
        return _ask(path, a, turn)
    if a.agents_cmd in ROLE_CMDS:
        return _role(path, a, turn)
    if a.agents_cmd in ("on", "off", "silent", "loud"):
        try:
            agents.update(path, {"enabled": a.agents_cmd == "on"} if a.agents_cmd in ("on", "off")
                          else {"silent": a.agents_cmd == "silent"})
        except agents.AgentError as e:                  # a broken agent.json: a plain error, not a traceback
            return _fail(e.message)
        print(f"{path}: {a.agents_cmd}")
        return 0
    if a.agents_cmd == "export":
        from . import agent_format
        md = agent_format.export_md(path)
        if a.output and _turn()["path"]:     # root writing any file an agent names: stdout only
            return _fail("Refused in an agent turn: `--output` writes a file with the owner's rights. "
                         "Run it without `--output`.")
        if a.output:
            try:
                with open(a.output, "w", encoding="utf-8") as f:
                    f.write(md)
            except OSError as e:
                return _fail(f"Cannot write {a.output}: {e}")
            print(f"written {a.output}")
        else:
            sys.stdout.write(md)
        return 0
    if a.agents_cmd == "show":
        own = agent_guard.sandboxed_turn()
        if own and own != path:
            return _fail("Refused: in a sandboxed agent turn, `maxxing agents show` shows this agent only "
                         "(`maxxing agents list` gives the others' paths and names).")
        d = agents.get(path)
        try:
            role = (agents.folder(path) / "CLAUDE.md").read_text(encoding="utf-8", errors="replace")
        except OSError:
            role = ""
        print(json.dumps({**{k: d.get(k) for k in ("path", "display_name", "enabled", "model", "permission_mode",
                                                    "approvals", "trust_outside", "keys", "telegram", "silent", "sandbox", "domains",
                                                    "writable", "rules", "subagent", "chat_model", "subagent_model", "fallback", "browser", "devices", "mcp", "limits",
                                                    "triggers")},
                          "claude_md": role, "crons": [{k: j.get(k) for k in ("id", "name", "schedule", "prompt", "enabled")}
                                                       for j in agents.cron_jobs(path)],
                          "webhooks": [{k: v for k, v in h.items() if not own or k != "url"}
                                       for h in agents.hooks(path)]}, indent=2, ensure_ascii=False))
        return 0
    try:
        if a.agents_cmd == "set":
            return _set(path, a)
        if a.agents_cmd == "cron" and a.job:
            return _cron_job(path, a)
        if a.agents_cmd == "cron":
            if not a.schedule:
                return _fail("--schedule is needed to add a schedule (or --job ID to change one)")
            job = agents.add_cron(path, a.schedule, a.prompt, a.name, enabled=a.enabled is not False)
            print(json.dumps({"cron": job.get("id")}) if a.json else f"schedule added: {job.get('id')} ({a.schedule}, {_zone()})")
            return 0
        if a.agents_cmd == "webhook":
            w = agents.add_webhook(path, a.kind, a.prompt, _levels(a.levels), a.match, unsigned=a.unsigned)
            hook, boxed = w["hook"], bool(w["agent"].get("sandbox_auto"))
            if a.json:
                print(json.dumps({**{k: hook.get(k) for k in ("id", "name", "kind", "url", "new_secret") if k in hook},
                                  **({"sandbox_auto": True} if boxed else {})}))
            else:
                print(f"webhook added: source {hook['name']}\nURL: {hook.get('url')}")
                if hook.get("new_secret"):
                    print(f"signing secret (shown once): {hook['new_secret']}\nThe caller signs each call with "
                          "X-Signature: sha256=<HMAC-SHA256 of the body>.")
                if boxed:
                    print(agents.SANDBOX_AUTO_NOTE)
                if a.kind != "generic":
                    print(f"Set its signing secret in the agent page -> Triggers (a {a.kind} webhook refuses "
                          "deliveries until then).", file=sys.stderr)
            return 0
        if a.agents_cmd == "watch":
            u = agents.add_trigger(path, {"kind": "feed", "source": a.source.strip(), "levels": _levels(a.levels),
                                          "match": a.match, "prompt": a.prompt})
            boxed = bool(u.get("sandbox_auto"))
            print(json.dumps({"agent": path, **({"sandbox_auto": True} if boxed else {})}) if a.json
                  else f"{path} now watches the feed source {a.source.strip()}")
            if boxed and not a.json:
                print(agents.SANDBOX_AUTO_NOTE)
            return 0
        if a.agents_cmd == "after":
            try:
                other = resolve(a.other)
            except ValueError as e:
                return _fail(str(e))
            agents.add_trigger(path, {"kind": "agent", "agent": other, "on": a.chain_on, "match": a.match,
                                      "prompt": a.prompt})
            print(json.dumps({"agent": path, "after": other}) if a.json
                  else f"{path} now starts after each automatic run of {other} ({a.chain_on})")
            return 0
    except agents.AgentError as e:
        return _fail(e.message)
    text = " ".join(a.text).strip()
    sender = turn["path"]
    if a.agents_cmd == "run" and not sender:
        r = agents.fire(path, trigger="manual", source="command line",
                        **({"text": text} if a.data else {"prompt": text}))
        _jarvis_board(path, r, text, turn["depth"] + 1)
        return _print_fire(path, r, a.json)
    if a.agents_cmd == "run" and sender == path and turn.get("manager"):
        # the owner asked its conversation to run the automation now: a run of its own (a new session, shown as an
        # automation in the flow), not the work done inside the conversation
        agents.hand_over(path, turn.get("session") or "")
        r = agents.fire(path, trigger="manual", source="conversation", prompt=text)
        return _print_fire(path, r, a.json)
    # send (or run from an agent's turn): from one agent's turn to another agent - the text is the sender's output,
    # framed as data, one hop more
    if sender == path:
        return _fail("An agent cannot send work to itself.")
    if not text and a.agents_cmd == "send":
        return _fail("Nothing to send.")
    if agents.is_agent_path(sender):
        trigger, source = f"agent:{sender}", f"agent {_name(sender, agents.parse(sender)[2])}"
    else:
        trigger, source = "agent:session", "session"
    r = agents.fire(path, trigger=trigger, text=text, source=source, depth=turn["depth"] + 1)
    if not agents.is_agent_path(sender):
        _jarvis_board(path, r, text, turn["depth"] + 1)
    return _print_fire(path, r, a.json)


def _ask(path: str, a, turn: dict) -> int:
    """`maxxing agents ask`: a review request of the agent (agent_reviews.py). In an agent turn, on itself only."""
    from . import agent_reviews, agents
    if turn.get("path") and turn["path"] != path:
        return _fail("Refused: an agent asks for a review of its own work only (`maxxing agents ask <itself> …`).")
    try:
        if a.list:
            items = agent_reviews.list_reviews(path, pending_only=True)
            if a.json:
                print(json.dumps(items, indent=2, ensure_ascii=False))
            for r in [] if a.json else items:
                print(f"{r['id']}  {' / '.join(r['options'])}  {' '.join(r['question'].split())[:80]}")
            if not items and not a.json:
                print("no review request waiting")
            return 0
        if a.cancel:
            r = agent_reviews.cancel(path, a.cancel.strip())
            print(json.dumps({"cancelled": r["id"]}) if a.json else f"cancelled {r['id']}")
            return 0
        question = " ".join(a.question).strip()
        if not question:
            return _fail("Say what the owner should look at: maxxing agents ask <agent> \"question\" [--file PATH]")
        files = [os.path.abspath(f) for f in a.file]       # relative to where the command runs (the agent folder)
        r = agent_reviews.ask(path, question, files, a.option, session=str(turn.get("session") or ""),
                              agent_turn=bool(turn.get("path")))
    except agents.AgentError as e:
        return _fail(e.message)
    if a.json:
        print(json.dumps({"review": r["id"], "agent": path, "options": r["options"]}))
    else:
        print(f"review {r['id']} asked: the owner's answer starts a new run of {path}. End this run now.")
    return 0


ROLE_CMDS = ("teach", "propose-role", "role-history", "role-restore")


def _proposal_text(file: str, path: str, turn: dict) -> str:
    """The proposed role. In an agent turn, only a file of its folder or of the temp folder (this command runs with
    the owner's rights)."""
    import tempfile
    from pathlib import Path
    from . import agent_role, agents
    f = Path(file).expanduser()
    if turn["path"]:
        real = Path(os.path.realpath(f))
        roots = [Path(os.path.realpath(agents.folder(path))), Path(os.path.realpath(tempfile.gettempdir()))]
        if not any(real == r or r in real.parents for r in roots):
            raise ValueError(f"Refused: write the new role in your folder ({agents.folder(path)}) and give that file.")
    try:
        with open(f, "rb") as fh:
            raw = fh.read(agent_role.PROPOSAL_MAX + 1)
    except OSError as e:
        raise ValueError(f"Cannot read {file}: {e.strerror or e}") from None
    if len(raw) > agent_role.PROPOSAL_MAX:
        raise ValueError(f"A role is at most {agent_role.PROPOSAL_MAX // 1024} KB: make it shorter.")
    return raw.decode("utf-8", errors="replace")


def _role(path: str, a, turn: dict) -> int:
    """teach / propose-role / role-history / role-restore (agent_role.py). Its runs only propose, on itself; its
    conversation teaches itself (agent_guard.AGENT_MANAGER); restoring is the owner's."""
    from . import agent_role
    me = turn["path"]
    try:
        if a.agents_cmd == "teach":
            if me and not (turn.get("manager") and me == path):
                return _fail("Refused: `maxxing agents teach` is the owner's (a session, or the agent's conversation "
                             "on itself). To change your role, use `maxxing agents propose-role`.")
            r = agent_role.teach(path, " ".join(a.text), a.section or None,
                                 by="conversation" if me else "owner")
            print(f"taught ({r['section']}): {r['rule']}" + (f" - previous role kept as version {r['version']}"
                                                             if r["version"] else ""))
            return 0
        if a.agents_cmd == "propose-role":
            if me and me != path:
                return _fail("Refused: an agent proposes a role for itself only.")
            try:
                text = _proposal_text(a.file, path, turn)
            except ValueError as e:
                return _fail(str(e))
            r = agent_role.propose(path, text, a.why, session=turn.get("session") or "",
                                   by="run" if me and not turn.get("manager") else "conversation" if me else "owner")
            if a.json:
                print(json.dumps(r))
            else:
                print(f"role proposed (+{r['plus']} / -{r['minus']} lines): it waits for the owner's Apply or Refuse"
                      + (" (it replaces the proposal that was waiting)" if r["replaced"] else ""))
            return 0
        if a.agents_cmd == "role-history":
            h = agent_role.history(path)
            if a.json:
                print(json.dumps(h))
            elif not h:
                print("no earlier version of this role")
            else:
                import time as _t
                for x in h:
                    print(f"{x['version']:>4}  {_t.strftime('%Y-%m-%d %H:%M', _t.localtime(x.get('at') or 0))}  "
                          f"{x['chars']:>6} chars  {x.get('by') or ''}: {x.get('why') or ''}"[:200])
            return 0
        if me:                                          # role-restore
            return _fail("Refused: restoring a role is the owner's (the agent page, or a session).")
        r = agent_role.restore(path, a.version)
        print(f"version {a.version} restored (the role it replaced is version {r['version']})")
        return 0
    except agent_role.RoleError as e:
        return _fail(e.message)


def _jarvis_board(path: str, r: dict, text: str, hops: int) -> None:
    """`agents run` from Jarvis's conversation: the run goes on its work board (its answer comes back to Jarvis)."""
    from . import agent_guard, jarvis
    meta = agent_guard.turn_meta()
    if not (isinstance(r, dict) and meta and meta.get("path") == jarvis.PATH and jarvis.feature_on()):
        return
    s = r.get("session")
    if isinstance(s, dict) and s.get("id"):
        sid = s["id"]
    elif r.get("waiting"):
        sid = ""                        # it waits for the run in progress: bound to its session when it ends
    else:
        return
    jarvis.register(sid, path, f"agent {_name(path, path)}", text, hops=hops)


def _name(path: str, default: str) -> str:
    """The agent's display name, else its folder name (`default` when it cannot be read)."""
    from . import agents
    try:
        return agents.load(path)["name"] or agents.parse(path)[2]
    except Exception:  # noqa: BLE001
        return default


cli.register("agents", "agents: create, add triggers, list, run, send work from one agent to another, switch on / off",
             _configure, _handler)
