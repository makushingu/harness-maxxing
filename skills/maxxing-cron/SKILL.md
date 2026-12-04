---
name: maxxing-cron
description: Create, change, disable or debug Harness Maxxing scheduled jobs (shell commands or Claude prompts run in a topic on a cron schedule, with Telegram reports). Use when the user wants something to happen every day/hour/week or once later ("remind me in 30 min", "tomorrow at 9, check…"), asks about crons, or a job did not run.
---

# Scheduled jobs

Not at set times but **when something happens** (a service calls, a notification arrives, an agent run or a cron run
ends) -> a webhook or an event, without AI: skill `maxxing-webhooks` (e.g. "when the backup job fails, post to ntfy").
With judgement (AI) on an event -> an agent (skill `maxxing-agents`).

Jobs are managed by Harness Maxxing and stored in `{{STATE_DIR}}/crons/jobs.json`. Each
enabled job is one line of a **managed block** in root's crontab calling `maxxing cron run <id>`;
lines outside the block are never touched. Run history: `crons/runs.jsonl` (shown in Settings -> Crons).

## Prefer the UI
Settings -> Crons -> New job: name, schedule (with a live preview of the next runs), type, notify policy,
timeout. "Run now" and history are there too.

## Job fields
| Field | Meaning |
|---|---|
| `name` | short label (max 80 chars) |
| `schedule` | 5-field cron expression (`""` for a one-time job) in the **server system time zone** (keep it equal to the config time zone - `maxxing doctor` checks it) - `min hour day month weekday`; also `@daily`, `@hourly`, `@weekly`, `@monthly`, `@reboot` |
| `kind` | `shell` (runs `command` with bash) or `claude` (sends `prompt` to a Claude session in `topic_path`) |
| `command` | shell only, e.g. `{{WORKSPACE}}/projects/acme/scripts/report.sh` |
| `topic_path` | claude only: `projects/acme/topics/blog` (`""` = workspace root) |
| `prompt` | claude only: the instruction, self-contained (the job has no conversation context unless `reuse_session`) |
| `model` | claude only, `""` = default model |
| `reuse_session` | claude only: keep one session for every run (it accumulates context) instead of a new one per run |
| `enabled` | on/off |
| `notify` | `never` \| `failure` (default) \| `always` - Telegram report in the "Crons" thread |
| `timeout_s` | max duration, 10 s to 7 days (default 3600) |
| `budget_usd` | claude only: most it may spend per run in dollars (`--max-budget-usd`), `0` = no cap (default); a run cut by it is reported as stopped by its budget and not retried |
| `check` | claude only, optional: a shell command run first in the topic folder, without Claude (60 s max). Exit 0 = the prompt runs, with what it printed added in a `<check-output>` block; exit 1 = run skipped ("nothing to do": no session, no cost, no report); any other exit = failure. Propose one whenever a scheduled prompt only has work when something new exists (new mail or files, a page that changed, new commits): `test -n "$(ls inbox/)"`, `curl -s URL \| jq -e '.items\|length>0'`, `git fetch -q && git log HEAD..@{u} --oneline \| grep .` |
| `once_at` | one-time job instead of `schedule`: `"YYYY-MM-DDTHH:MM"`, wall time in the configured zone; runs once, then `enabled: false` + `done_at` |
| `delete_after` | one-time job: removed once it ran (archived, `maxxing cron deleted`) instead of disabled |
| `catch_up` | default `true`: a run missed while the server was down (last 24 h, jobs at most hourly) runs once when it is back (not if the next run is close) |
| `fallback` | claude only: engines that carry the run on when it stops on its engine's usage limit or an API error, in order (`["codex", "claude-code:sonnet"]`, ≤ 4); `[]` = Settings -> Engine's list (empty by default) |
| `retries` | shell only, 0-5 (default 0): retry a failed command after 5, 15, 30 min. Claude jobs retry by themselves after a usage limit or an API/network error (3 max); a timeout is never retried |

Schedule examples: `0 7 * * *` every day 07:00 · `*/15 * * * *` every 15 min · `30 8 * * 1-5`
weekdays 08:30 · `0 9 1 * *` 1st of the month 09:00 · `0 */6 * * *` every 6 h.

## One-time jobs ("remind me in 30 min", "tomorrow at 9")
Turn the request into a `once_at` in the configured time zone (`maxxing status` or config `timezone`; compute it with
`TZ=<zone> date -d '+30 min' +%Y-%m-%dT%H:%M`), with `schedule: ""`. A reminder = a Claude job whose prompt writes the
reminder text, with `notify: "always"` so it arrives on Telegram, and usually `delete_after: true`. Tell the user the
exact date and time you set. A past `once_at` is refused.

## Nothing to report
A Claude job may answer exactly `[SILENT]`: no Telegram report (with `notify: "always"` its turn is told so).
For watch jobs, say it in the prompt too: "if nothing changed since the last run, answer [SILENT]".

## Without the UI (CLI)
Change an existing job with the CLI, never by writing jobs.json yourself: two sessions rewriting the file at once
lose one of the changes without an error.
- `maxxing cron show <id>` - the job as JSON (with its `updated` stamp).
- `maxxing cron edit <id> --prompt "..." | --prompt-file F | --schedule "30 20 * * *" | --name ... | --on | --off ...`
  changes only the fields given, under the server's lock. `--if-updated <stamp from show>` refuses (exit 3) when
  someone changed the job since you read it.
- `maxxing cron delete <id> [<id>...]` - remove jobs (kept: `cron deleted`, `cron restore`).
- A job of an agent changed or removed from another session (or by hand) is reported on the feed with an Undo
  button.

Creating a job without the UI (no `cron create` yet):
1. Read `{{STATE_DIR}}/crons/jobs.json` (`{"version": 1, "jobs": [...]}`).
2. Add or edit a job object with the fields above plus a unique `id` (`c_` + 6 hex chars, e.g.
   `c_3fa91c`), `created`/`updated` (Unix seconds). Keep unknown fields and every other job. Read and write in
   the same step, under the lock the server uses (`flock {{STATE_DIR}}/.crons.lock python3 - <<'EOF' … EOF`),
   never from a copy read earlier; write atomically (write a temp file in the same folder, then rename).
3. `maxxing cron sync` - rewrites the crontab block. `maxxing cron list` - check.
4. `maxxing cron run <id>` - test it now (records a run, sends the report per `notify`).

## Good practice
- Claude jobs: say exactly what to produce and where to write it; mention the skill to use if one
  exists ("Use the memory-compaction skill…"). Claude jobs appear as sessions flagged *cron*.
- Shell jobs: absolute paths, idempotent scripts, write their own logs if long; the run keeps the
  last 2 KB of output.
- Long work: raise `timeout_s` rather than chaining jobs. Overlapping runs of the same job are skipped.
- A job disappeared: `maxxing cron deleted` lists the removed ones (deleted, or gone after a hand edit of
  jobs.json), `maxxing cron restore <id>` puts one back with its id.
- Debug: `maxxing cron list` (last result, done / missed one-time jobs, waiting retry), `maxxing cron run <id>`,
  `crontab -l`, `systemctl status cron`. A run's `trigger` in runs.jsonl says who started it (`schedule`, `manual`,
  `catch-up`, `retry` with `attempt`).
- Never edit lines inside the `# >>> claude-maxxing (managed) >>>` block by hand: they are rewritten.
