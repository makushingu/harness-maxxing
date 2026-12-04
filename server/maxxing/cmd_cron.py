"""`maxxing cron …` sub-commands.

  maxxing cron run <id>   run a job now, in this process (what the job unit of "Run now" runs)
  maxxing cron run <id> --detach   start it in its transient systemd unit (what the crontab lines call)
  maxxing cron run <id> --trigger catch-up|retry [--attempt N]   what the server's tick starts (checked again here)
  maxxing cron tick       start the missed runs and the retries that are due (the server does it every 5 min)
  maxxing cron sync       rewrite the managed crontab block from jobs.json
  maxxing cron list       print the jobs, their schedule and last result
  maxxing cron deleted    the removed jobs kept (deleted, or gone from jobs.json after a hand edit)
  maxxing cron restore <id>   put a removed job back, with its id
  maxxing cron show <id>  one job as JSON (its `updated` stamp for edit --if-updated)
  maxxing cron edit <id> [--name|--schedule|--prompt|--command|--on|--off|...]   change only the fields given
  maxxing cron delete <id> [<id>...]   remove jobs (kept in `cron deleted`, back with `cron restore`)
Never write jobs.json by hand: two sessions doing it at once lose one of the changes. `edit` changes only the fields
given, under the lock shared with the server, so two edits of different fields both stay.
"""
from __future__ import annotations

import datetime as dt
import os
import sys

from . import cli, config


def _configure(p) -> None:
    sub = p.add_subparsers(dest="cron_cmd", required=True)
    r = sub.add_parser("run", help="run a job now and record the result")
    r.add_argument("id")
    r.add_argument("--if-due", action="store_true",
                   help="run only if the schedule matches now in the configured zone (server clock kept)")
    r.add_argument("--detach", action="store_true",
                   help="start the run in its transient systemd unit (memory cap, jobs budget) and return; "
                        "runs here when systemd is not available")
    r.add_argument("--trigger", choices=["schedule", "catch-up", "retry"], default=None,
                   help="what started the run (default: the schedule when detached, else by hand)")
    r.add_argument("--attempt", type=int, default=1, help="attempt number of a retry")
    sub.add_parser("sync", help="rewrite the managed crontab block")
    sub.add_parser("tick", help="start the missed runs and the retries that are due")
    sub.add_parser("list", help="list jobs")
    sub.add_parser("deleted", help="list the removed jobs that can be restored")
    r = sub.add_parser("restore", help="put a removed job back, with its id")
    r.add_argument("id")
    r = sub.add_parser("show", help="one job as JSON")
    r.add_argument("id")
    r = sub.add_parser("edit", help="change only the given fields of a job (never edit jobs.json by hand)")
    r.add_argument("id")
    for f in ("name", "schedule", "prompt", "command", "model", "topic", "notify", "check", "once_at"):
        r.add_argument("--" + f.replace("_", "-"), dest=f, default=None)
    r.add_argument("--prompt-file", default=None, help="read the prompt from this file ('-' = stdin)")
    r.add_argument("--timeout", type=int, default=None, help="seconds")
    r.add_argument("--budget", type=float, default=None, help="max $ per run, 0 = none")
    g = r.add_mutually_exclusive_group()
    g.add_argument("--on", dest="enabled", action="store_true", default=None)
    g.add_argument("--off", dest="enabled", action="store_false")
    r.add_argument("--if-updated", type=float, default=None,
                   help="refuse when the job changed since this `updated` stamp (from `cron show`)")
    r = sub.add_parser("delete", help="remove jobs (kept in `cron deleted`, back with `cron restore`)")
    r.add_argument("ids", nargs="+")


def _stamp(ts, zone) -> str:
    try:
        return dt.datetime.fromtimestamp(ts, zone).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError, TypeError):
        return "????-??-?? ??:??"


def _handler(a) -> int:
    from . import crons
    if a.cron_cmd == "run":
        job = crons._raw_job(a.id)
        if job is None:
            print(f"unknown job {a.id}", file=sys.stderr)
            return 2
        if a.if_due:
            try:
                due = crons.job_is_due(job)
            except crons.CronError as e:
                print(f"job {a.id}: {e}", file=sys.stderr)
                return 2
            if not due:
                return 0
        detach = getattr(a, "detach", False) or os.environ.pop(crons.DETACH_ENV, "") == "1"   # read once: never inherited
        trigger = getattr(a, "trigger", None) or ("schedule" if detach or a.if_due else "manual")
        attempt = getattr(a, "attempt", 1) or 1
        if trigger == "schedule" and crons.is_once(job) and not crons.once_pending(job):
            return 0                                   # the line of a one-time job fires every year on that date
        # installed before 2.0.0a70 (cron_keep_background): scheduled runs stay in the cron process, as they were -
        # the background programs a job leaves keep living, and no unit name stays taken by them
        if detach and config.load_config().get("cron_keep_background"):
            detach = False
        if detach and crons.units_available():
            try:
                crons.spawn_run(a.id, trigger, attempt)
            except crons.CronError as e:
                print(f"job {a.id}: {e}", file=sys.stderr)
                if e.code == "already_running":
                    return 3
                if e.code == "spawn_timeout":
                    return 1                       # the unit may still start; the tick's catch-up recovers the slot
                # no unit (systemd busy, D-Bus error...): run it here rather than skip it without a trace
            else:
                return 0
        run = crons.run_job(a.id, trigger, attempt)
        if run is None:
            print(f"job {a.id} is already running", file=sys.stderr)
            return 3
        if run.get("skipped"):
            print(f"job {a.id}: not run ({run['skipped']})", file=sys.stderr)
            return 0
        return 0 if run["ok"] else 1
    if a.cron_cmd == "tick":
        for cid, why in crons.tick():
            print(f"started {cid} ({why})")
        return 0
    if a.cron_cmd == "sync":
        if crons._read_raw() is None:
            print(f"{crons.jobs_path()} cannot be read: crontab left as it is", file=sys.stderr)
            return 1
        text = crons.sync_crontab()
        print(f"crontab synced ({len(crons.managed_lines(crons._load_raw()))} managed lines, "
              f"{len(text.splitlines())} lines total)")
        return 0
    if a.cron_cmd in ("show", "edit", "delete"):
        return _manage(a, crons)
    zone = crons.tz()
    if a.cron_cmd == "deleted":
        rows = crons.deleted_jobs()
        if not rows:
            print("no removed jobs")
        for d in rows:
            j = d["job"]
            when = _stamp(d.get("at"), zone)
            print(f"{j['id']}  {when}  {j.get('name', '')}  - {d.get('reason', '')}")
        return 0
    if a.cron_cmd == "restore":
        try:
            j = crons.restore_job(a.id)
        except crons.CronError as e:
            print(str(e), file=sys.stderr)
            return 2
        print(f"restored {j['id']}  {j['name']}  ({'on' if j['enabled'] else 'off'})")
        return 0
    jobs = crons.list_jobs()
    if not jobs:
        print("no jobs")
    for j in jobs:
        last = j["last_run"]
        last_txt = "never run" if not last else (
            ("ok" if last["ok"] else "stopped by its budget" if last.get("budget_stop") else f"failed ({last['code']})") + " "
            + _stamp(last["at"], zone))
        state = "on " if j["enabled"] else "off"
        when = str(j["schedule"])
        if crons.is_once(j):
            state = "done" if j.get("done_at") else state
            when = "once"
            last_txt += " (missed)" if j.get("missed") else ""
            last_txt += ", removed after it runs" if j.get("delete_after") else ""
        if j.get("retry_at"):
            last_txt += ", retry at " + _stamp(j["retry_at"], zone)
        cap = ", max %g $/run" % j["budget_usd"] if j.get("budget_usd") else ""
        print(f"{j['id']}  {state:<3}  {when:<15} {j['name']}  [{j['kind']}{cap}]  {j['human']}  - {last_txt}")
    ext = crons.external_jobs()
    if ext:
        print(f"\n{len(ext)} other crontab line(s) not managed by Harness Maxxing")
    return 0


def _manage(a, crons) -> int:
    import json
    if a.cron_cmd == "delete":
        bad = 0
        for cid in a.ids:
            try:
                ok = crons.delete_job(cid)
            except crons.CronError as e:
                print(f"job {cid}: {e}", file=sys.stderr)
                return 2
            print(f"deleted {cid}" if ok else f"unknown job {cid}", file=sys.stdout if ok else sys.stderr)
            bad += not ok
        return 2 if bad else 0
    job = crons._raw_job(a.id)
    if job is None:
        print(f"unknown job {a.id}", file=sys.stderr)
        return 2
    if a.cron_cmd == "show":
        print(json.dumps(job, indent=2, ensure_ascii=False))
        return 0
    fields = {k: getattr(a, k) for k in ("name", "schedule", "prompt", "command", "model", "notify", "check",
                                         "once_at", "enabled") if getattr(a, k) is not None}
    if a.topic is not None:
        fields["topic_path"] = a.topic
    if a.prompt_file is not None:
        fields["prompt"] = sys.stdin.read() if a.prompt_file == "-" else open(a.prompt_file, encoding="utf-8").read()
    if a.timeout is not None:
        fields["timeout_s"] = a.timeout
    if a.budget is not None:
        fields["budget_usd"] = a.budget
    if not fields:
        print("nothing to change (see maxxing cron edit --help)", file=sys.stderr)
        return 2
    try:
        j = crons.update_job(a.id, fields, if_updated=a.if_updated)
    except crons.CronError as e:
        print(f"job {a.id}: {e}", file=sys.stderr)
        return 3 if e.code == "changed" else 2
    if j is None:
        print(f"unknown job {a.id}", file=sys.stderr)
        return 2
    print(f"{j['id']}  {'on' if j['enabled'] else 'off'}  {j['schedule'] or 'once'}  {j['name']}  "
          f"(changed: {', '.join(sorted(fields))}; updated {j.get('updated')})")
    return 0


cli.register("cron", "scheduled jobs (run, sync, list, tick, deleted, restore, show, edit, delete)", _configure,
             _handler)
