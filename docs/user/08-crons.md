---
section: Using Harness Maxxing
---
# Scheduled jobs (Crons)

**Settings -> Crons** runs things on a schedule: a **shell command** or a **Harness prompt** in a
topic. Each run is recorded (status, duration, output) and can be reported on Telegram. (Crons used to be a
page of the sidebar; old links to `/crons` open Settings -> Crons.)

Not at set times but **when** something happens: a service that calls your server is a [webhook](webhooks), and
"when this job fails (or ends), do that" is an [event](events) (post to ntfy, call a URL, run a script). Work that
needs judgement on a schedule or an event is an [agent](agents).

## Creating a job

Click **New job** and fill in:

| Field | Meaning |
|---|---|
| Name | short label |
| Schedule | **Repeat**: a cron expression; the editor shows it in words and lists the next runs. **Once**: a date and time (see [One-time jobs](#one-time-jobs)) |
| Catch up a missed run | repeating jobs: run once a run missed while the server was off (on by default, see below) |
| Type | **Shell** (a command run with bash) or **Harness prompt** (a prompt sent to a session in a topic: a *Claude job* on this page) |
| Shell command | shell: e.g. `/root/maxxing/projects/acme/scripts/report.sh` |
| Topic, prompt, model | Claude: where the session runs (follows a rename of the topic or its project), what to do, which model |
| Reuse session | Claude: keep one session across runs (it accumulates context) instead of a new session each time |
| Permission mode | Claude: what Claude may do in this job. *Same as the topic (or the global setting)* by default; pick a stricter one for a job that reads content from outside - see [Settings and keys](settings-and-keys#permission-mode). Unattended: what the mode does not allow is refused (in **Ask me**, the request goes to the notifications and Telegram, and is denied without an answer) |
| Report | Telegram report: never, on failure (default), always |
| Budget per run | Claude: the most this job may spend in one run, in dollars. Empty = no cap (the default). Claude stops the run once it has spent that much; the history, the notifications and the Telegram report then say *stopped (budget per run reached)* and the run is not started again. Not for an [agent](agents)'s schedule: its own daily budget decides |
| Run only if… | Claude: an optional shell command run first, in the topic folder, without Claude (60 seconds at most). When it ends with code 0 the prompt runs, with what the command printed added to it; with code 1 the run is skipped - no session, no cost, no notification, *Skipped · Nothing to do* in the history; any other code is a failure. Example: `test -n "$(ls inbox/)"` runs the job only when the inbox folder has something |
| If the engine stops, carry on with | Claude: engines tried in order when the job stops on its engine's usage limit or an API error, e.g. `codex, claude-code:sonnet` (empty = the list of [Settings -> Engine](engines), itself empty by default) |
| Timeout | maximum duration (default 1 hour) |
| Retries after a failure | shell: try a failed command again, up to 5 times (none by default) |

**Run now** starts a job immediately. The history shows the last runs with their output tail; for
Claude jobs, a link opens the session.

## One-time jobs

For a reminder or a single task ("remind me in 30 minutes", "tomorrow at 9, check the deployment"), choose
**Once** in the editor and pick a date and time (in the time zone of Settings -> General). The job runs once at that
minute, then turns itself off and shows **Done** in the list (its history stays). With **Delete the job once it ran**,
it is removed instead (`maxxing cron deleted` still lists it). To use it again, give it a new date and switch it on.
Harness creates such jobs when you ask in a session.

## Missed runs and retries

**Catch-up.** If the server was off (or the cron daemon stopped) when a job should have run, Harness Maxxing runs it
**once** when it is back, even if several runs were missed. Only the most recent missed run of the last 24 hours
counts, and only for jobs that run at most every hour (a job every 15 minutes simply runs again soon); `@reboot` jobs
are never caught up, nor a job created or changed after the missed time, nor one whose next regular run is close
(within 10 minutes, or a tenth of the time between two runs: 2.4 hours for a daily job). A run stopped halfway (server
restarted while it ran) counts as its run: it is not started again. The server checks a minute and a half after it
starts, then every 5 minutes. The run is marked "Catch-up" in the history and the report says which run it makes up
for. Turn **Catch up a missed run** off for a job that must only run at its exact time. A one-time job missed by
more than 24 hours is not run: it shows **Missed**.

**Retries.** A Claude job that fails for a passing reason is tried again by itself:
- the usage limit of your Claude plan was reached: one minute after the limit resets (the reset time Claude Code
  reported, or the one in its message, such as "resets 4pm (UTC)"; else 30 minutes later); not when the reset is more
  than a day away (a weekly limit: the next scheduled run does it). **Settings -> Usage -> Start again after the usage
  limit** turns this off or changes the minute;
- Claude's API was overloaded or unreachable (errors 5xx, 529, 429, network): after 5, then 15, then 30 minutes.

At most 3 retries. A shell job is retried only when you set **Retries after a failure** (`retries`), after any failure,
with the same delays. A job that hit its timeout is never retried, and a waiting retry is cancelled when you switch
the job off, delete it, or it runs again meanwhile. Retries are started by the Harness Maxxing server: while it is off,
a failure is final at once, and a retry it could not start within an hour of its time is reported as the final failure. The history shows "Attempt 2", "Attempt 3"...; Telegram gets
only the final outcome (a failure that will be retried appears in the notifications feed as "Cron will retry", not on
Telegram).

## Nothing to report

A Claude job that reports every run (notify "always") is told it may answer exactly `[SILENT]` when there is nothing worth reporting (no new order, nothing
changed on the watched page...). Such a run sends nothing on Telegram and shows as a
success marked "Nothing to report". You can also ask for it in the prompt of any Claude job: "if nothing changed, answer [SILENT]".

## Schedule syntax

Five fields: `minute hour day-of-month month day-of-week`.

| Expression | Runs |
|---|---|
| `0 7 * * *` | every day at 07:00 |
| `*/15 * * * *` | every 15 minutes |
| `30 8 * * 1-5` | weekdays at 08:30 |
| `0 9 1 * *` | the 1st of each month at 09:00 |
| `0 */6 * * *` | every 6 hours |
| `@daily`, `@hourly`, `@weekly`, `@monthly`, `@reboot` | shortcuts |

### Time zone

The cron daemon fires jobs in the **server's system time zone**, while the UI (schedule preview,
next runs, history) uses the time zone of Settings -> General. Both must be the same, otherwise a
job shown "at 07:00" runs at another hour. On a fresh server, the zone you pick in the onboarding
(or Settings -> General) also becomes the system zone; `maxxing doctor` warns if they differ. If the system
zone cannot be switched (a container without `timedatectl`, for example), Harness Maxxing keeps the server clock
(see below) so jobs still run at the times shown.

On a server already in use (other scheduled jobs, other services), the installer **keeps the server
clock** (`system_clock = keep` in the configuration): Harness Maxxing then writes each job's crontab
line to fire every hour at its minutes, and `maxxing cron run <id> --if-due` checks the schedule in
your zone before running - so jobs still run at the times you see, daylight saving included, and
the other programs keep their clock. Switch with `maxxing init --system-clock keep|follow`.

On daylight saving days, a job at a fixed time (`30 2 * * *`) runs once when the clock goes back, a job
that runs every hour or every few minutes also runs in the repeated hour, and a time skipped in spring
runs just after the change. The schedule preview and Today's schedule show the same runs.

To change the system zone by hand (mode `follow`):

```bash
timedatectl set-timezone Europe/Paris && systemctl restart cron
maxxing init --timezone Europe/Paris && systemctl restart claude-maxxing
```

## Built-in jobs

- **Memory compaction** – daily 05:00, Claude job using the `memory-compaction` skill (created at
  installation, turned on when you finish the onboarding with Claude signed in - so it never fails before
  Claude is connected; if you skipped that step, enable it in Settings -> Crons; you can edit, disable or delete it).
- **Memory backup** – created when you configure the [Backup](backup) (default 04:40).
- **Check for updates** – Mondays 09:00, shell job `maxxing update --check --notify`: when a new
  version exists, a Telegram message tells you to open the topic `system/harness` (`system/update` on servers installed before 2.0.0a33) and say "update".
  It never updates by itself. On a server with neither a git remote nor a license (a local copy) it is created
  disabled (nothing to check); `maxxing update --check` then says "updates unavailable (no git remote)".
- **Clean caches and old versions** – Sundays 04:30, shell job `maxxing deps clean --quiet`: old versions of the
  external components, unused browsers, leftovers, oversized logs.
- **Check dependencies for vulnerabilities** – Mondays 10:00, shell job `maxxing deps check --notify`: a
  notification when an installed component has a known vulnerability.
- **Morning tasks** (disabled) – daily 08:00, Claude job in `general/inbox` (`system/tasks` before 2.0.0a33):
  overdue and today's tasks, sent on Telegram. Enable it in Settings -> Crons.
- **Renewal reminder** – created when you ask for subscription reminders (Mondays 09:30, in the topic that keeps
  `accounts.md`); servers installed before 2.0.0a33 have it disabled in `system/accounts`.
- [Starter projects](starter-projects) add their own jobs, created disabled.

Built-in jobs are created once, at installation (or by the update that introduced them); a job
you delete is never re-created. With notify "always", the report includes the job's output (the
answer of a Claude job), so a reminder arrives as a readable message.

## How it works

Each enabled job becomes one line in root's crontab, inside a block that Harness Maxxing manages:

```
# >>> claude-maxxing (managed) >>>
0 5 * * * MAXXING_CRON_DETACH=1 /usr/local/bin/maxxing cron run c_3fa91c >/dev/null 2>&1
# <<< claude-maxxing <<<
```

Lines outside the block are yours and never touched; they are listed read-only as "external" jobs. If the
closing line of the block gets deleted by hand, only the `maxxing cron run` lines are treated as managed: your own
lines after it are kept.
A one-time job's line names its date (`30 9 8 11 *`); it is removed once the job ran.
From a terminal: `maxxing cron list`, `maxxing cron run <id>` (runs it in your terminal and waits),
`maxxing cron sync` (rewrites the block), `maxxing cron tick` (starts the missed runs and the retries that are due,
what the server does every 5 minutes), `maxxing cron deleted` (the removed jobs kept) and
`maxxing cron restore <id>` (puts one back), `maxxing cron show|edit|delete <id>` (change only the fields given:
Claude uses it instead of rewriting jobs.json, where two sessions at once would lose a change). Two runs of the same job never overlap.

An [agent](agents)'s schedule is a job of this page too: its link opens the agent, and the agent's limits decide
(switched off, daily budget or runs per hour reached: the run is skipped, with the reason in its history).

**Daily budget of the server.** With a budget in **Settings -> Usage**, a scheduled prompt job that comes due
once the day's budget is reached is skipped (its history says so) and runs again the next day. **Run now** and
the command jobs (no Claude) always run, unless you switch on *The daily budget also stops my messages* there.

### Memory and time limits

A scheduled run starts exactly like **Run now**: in its own systemd unit (`maxxing-cron-<id>`, see
`journalctl -u maxxing-cron-<id>`), so a greedy job cannot take the whole server down at night:

- each job may use at most `unit_memory_max` of the RAM (default 75 %, the same cap as a session);
- all the jobs running at the same time share one budget, `jobs_memory_max` (default 75 % of the RAM, the
  `maxxing-jobs.slice` unit). To change it, set `jobs_memory_max` in `/var/lib/claude-maxxing/config.json`
  (`"3G"`, `"50%"`, or `""` for none), then run `maxxing init`;
- past its timeout, a shell job gets a stop signal, then 5 seconds later everything it started is killed, even a
  program that ignores the stop signal.

When the job ends, the programs it left running in the background end with it. To start a program that must
keep running (a server, a bot), make it a systemd service instead of a cron job (ask Claude). Installations made
before 2.0.0-alpha.70 keep the old behavior: their scheduled jobs run in the cron process as before, so the programs
they leave in the background keep running, without the memory caps above (`"cron_keep_background": true` in
`config.json`; set it to `false` to get the job units). Same for the protections of sessions and jobs
(`"unit_hardening": false` there; `true` turns them on).

On a server without systemd (some containers), the job runs inside the cron process: the timeout still applies,
the memory limits do not.

Secrets flagged "expose" in Settings -> Keys are available as environment variables to shell jobs
and Claude sessions. A key limited to some projects or topics (**Topics** in its dialog) only reaches the jobs of
those topics.

A shell job runs with the same Claude setup as your sessions (Harness' Claude Code folder and the Claude
account connected in Harness), so a script can call `claude -p "..."` itself - for example a script that
prepares data, asks Claude for a text, then publishes it.

## Tips for Claude jobs

Write the prompt as a complete instruction: what to produce, where to write it, which skill to use.
The job has no previous conversation unless "Reuse session" is on.
