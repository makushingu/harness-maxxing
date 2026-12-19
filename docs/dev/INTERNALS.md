# Internal interfaces (between server modules)

Python modules call each other only through these functions. Keep signatures stable.

## maxxing.workspace  (owner: core)
- `topic_dir(path: str) -> Path` - validates a topic path (relative to the workspace, "" = root), raises ValueError.
- `list_topics() -> list[dict]` - `[{path, project, name, description}]` (projects/<p>/topics/<t>).
- `create_project(name, description="")`, `create_topic(project, name, description="")` -> dicts of API.md.
- `on_change(cb)` - `cb()` or `cb(change)` (sync or async) called after any project/topic create/update/
  rename/delete; `change = {action:"created"|"updated"|"renamed"|"deleted", kind:"project"|"topic", path, old_path}`.
  A rename already remaps session paths, Claude transcripts and `telegram.threads/sessions` keys.
- `project_emoji(project) -> str`, `set_project_emoji(project, emoji)`, `check_emoji(value)` - one emoji per
  project in `projects/<p>/.maxxing.json` (moves with the folder; in `backup.ALWAYS`).
- `move_to_trash(path, label=None) -> Path` - shared trash (state_dir('trash'), `.json` sidecar with the origin).

## maxxing.sessions.service  (owner: core)
- `list_sessions(path: str | None = None, archived: bool | None = None) -> list[dict]` (API.md Session)
- `get_session(sid) -> dict | None`
  Both read metas through `store.read_cached(sid)` (parsed meta kept per file (inode, mtime_ns, size); shared
  dict, never mutate it).
- `create_session(path, message=None, title=None, model=None, attachments=None, source="web",
                   notify=False, cron=False, env=None, timeout_s=None, auto_title=False) -> dict`
   `env` = extra environment for the turn (dict), `timeout_s` = max turn duration (stop after). `auto_title`: the
   caller made `title` from the first message (Telegram) - it is shortened like a missing title (sessions.titles).
- `send_message(sid, text, attachments=None, source="web") -> {"queued": bool, "session": dict}`
- `stop(sid) -> None` - signals the meta `pid` only while a runner holds the session's run lock
  (`store.runner_alive(sid, {})`): a dead runner's pid may belong to another process. `_enqueue` resets `pid` to
  None when it spawns a runner. The runner clears its stop / steer flags inside `_pop`'s locked edit, so a signal
  sent for the turn it just popped is never wiped.
- `read_events(sid, offset=0) -> (list[event], next_offset)` - normalised events (API.md).
  The journal (`<state>/sessions/<sid>.log`) holds Harness events (lines with `"v": 2`, engines/contract.py); old
  lines are Claude Code's raw ones, translated by `claude_code.legacy_events`. Every reader goes through
  `sessions/journal.py` (`events(lines, types)`, `read(sid, types, tail)`, `last(sid, type)`) or
  `sessions/normalize.py` (the API's events): nothing else parses a journal line. What an engine printed is kept apart
  in `<state>/engine-raw/<sid>.log` for `engine_raw_log_days` (config, default 3, 0 = not kept; pruned by
  `sessions/maintenance.py`).
- `end_offset(sid) -> int` - offset after the last complete line of the log (where the next turn's events start).
- `read_back(sid, end=None, limit=200) -> {events, start, next, more_before} | {reset: True}` - backward
  reading (tail / "show earlier"), never loads the whole log. `offset_valid(sid, offset)`, `log_ident(sid)`
  (inode, size) detect a rewritten log; `meta_ident(sid)` (inode, mtime_ns, size) of the meta file lets the
  session stream skip reading anything on quiet ticks. `compact_log(sid, dry_run=False)` clips an existing log (sessions/clip.py: tool outputs, `system/init` reduced
  to `INIT_KEEP`, `DROP_SUBTYPES` lines removed - the runner applies the same at write time).
- `last_assistant_text(sid) -> str`
- `on_turn_end(cb)` - `cb(session: dict, result: dict | None)` is awaited/called on the event loop when a
  turn of ANY session finishes, whatever started it (web, Telegram, cron). Fired per turn (the turn counter
  grows, or running -> error); turns ending within the same scan are reported once. The watcher is woken by any
  meta change (`sessions/wake.py`: one inotify watch of the sessions folder through `watchfiles`, which also wakes
  the session SSE streams; `MAXXING_INOTIFY=0` or no inotify: the old polling, 0.25 s while a session runs) and
  passes at least every 2 s while a session runs, every 1 s otherwise. `result` = last
  normalised `result` event of the turn (None if the turn produced none). The watcher stamps its last pass in
  `<state>/session-watcher.json` `{at}` (after its first pass, at once after reporting, and at most every
  `PASS_STAMP_S` = 5 s after passes that saw a session change; no fsync): its first pass
  after a start reports the turns whose `finished_at` is later (they ended while the server was stopped or
  restarting); without that file (first start) the first pass is only a baseline.
- `wait_turn(sid, timeout_s) -> dict` - blocking helper (thread) used by `maxxing cron run`: returns the
  Session once it is not running and its queue is empty (or when the timeout expires).
- `move_session(sid, path)` (also `update_session(..., path=)`) - another topic for an idle session; moves the
  Claude transcript (`~/.claude/projects/<slug of cwd>/<csid>.jsonl`) so `--resume` keeps the conversation.
  Session meta also has `favorite` (Favorites block, copied by `handoff`).
- `handoff(sid)` creates the continuation with meta `handoff_pending` (time.time()): while it is younger than
  `HANDOFF_HOLD_S` (600 s), `_enqueue` queues messages without starting a runner (`queued: true`). The old
  session's runner (`Runner._handoff` -> `_start_target`) drops the flag, puts the summary seed at the HEAD of the
  queue and starts the runner; a failed or stopped summary drops the flag and starts the queued messages. The session
  watcher (`_scan`) calls `release_handoff(sid)` for a continuation whose hold expired with messages queued (the
  summary never came: its runner died).
- Also: `update_session`, `delete_session`, `clear_queue`, `compact`, `handoff`, `mark_seen`, `search(q)`,
  `models()`, `uploads_dir(path)`. Blocking functions raise `SessionError(status, code, message)`.
- Compaction in the runner (`sessions/runner.py`): `_auto_compact` after a turn above `auto_compact_tokens`; idle
  compaction in `_pop` - `_idle_compact(meta, item, cfg, now)` returns `(away, k_tokens)` when a `user` item (not
  cron/system source, steer, plan approval) pops for a non-fresh session that is not `store.unattended` (a cron
  or agent run; an agent's owner conversation or group session is not) whose last call
  (`max(finished_at, cache_at)`; `cache_at` = last side question, it warms the thread too) is older than
  `idle_compact_after_s` with `context_tokens >= max(idle_compact_tokens, IDLE_COMPACT_MIN)`, unless
  `context_tokens - base_tokens` (meta `base_tokens` = context of the first call of the current thread, i.e. its
  fixed part) is under half of that threshold - a summary would save nothing. The message goes back
  to the queue head marked `held: true` (removed when it pops) and a `compact` item (`auto`, `idle`) runs first.
  `service.stop` keeps `held` items: a Stop cancels the summary only, the message then runs.
- After any summary turn (Compact, automatic, idle, smart resume), `_post` starts no turn: it stores the seed in
  meta `seed` with a new `csid` and `fresh`. The next item that runs in the session (`turn`) gets it as `preface`
  (prepended by `build_prompt`, not displayed); `seed` is dropped once that thread exists (`saw_init`), so a turn
  that never reached Claude leaves it for the following message. A seed turn would only make Claude answer the
  summary with a second one. Hand-off still seeds its new session with a `seed` item (the first turn there).
- Smart resume (`sessions/resume.py`, config `smart_resume_tokens`, 0 = off): in `_take` (under the session lock),
  `resume.candidate(meta, head, cfg, now)` (same exclusions as idle compaction, plus `held`; pause >= `MIN_PAUSE_S`
  300 s; context >= max(threshold, 20k); cache expired, or context >= `WARM_FACTOR` (2) x threshold; not mostly
  `base_tokens`) says whether a summary goes first. If so the idle-compaction mechanics run (`held` + `compact` item)
  with `resume.summary_prompt(message)` instead of `SUMMARY_PROMPT`: the summary is written for the waiting message.
  Otherwise `_idle_compact` (plain summary) as before.
- A successful turn of a `cron=True` session archives it; a message from the web/Telegram clears the flag.


## maxxing.sessions.titles  (owner: core)
- `schedule(sid, current, message) -> Thread | None` - called by `create_session` when no title was given and the
  message is not empty; nothing when config `short_titles` is false (or env `MAXXING_SHORT_TITLES=0`, set by the
  tests). Daemon thread, at most two calls at a time.
- `first_message(sid, message) -> Thread | None` - called by `send_message`: a session created automatic-titled and
  without a message carries meta `title_auto` (= that title); the first message pops it and, if the title is still
  it and the switch is on, sets `provisional(message)` and schedules. Later messages: one cached meta read, no write.
- `refine(sid, current, message) -> str | None` - `heuristic(message)`, or `ask_claude(message) or heuristic(message)`
  with config `short_titles_model` (default true: a call per new session counts in the Claude plan), written under
  `store.edit` only if the title is still `current` (the provisional one), then `bus.invalidate("sessions")`.
- `ask_claude(message) -> str | None` - `claude -p --output-format json --model haiku --tools ""
  --no-session-persistence --strict-mcp-config --system-prompt …`, stdin = first 1000 chars, cwd
  `<state>/claude-titles`, env `claude_code.claude_env(None, "default")`, timeout 30 s; answer through `clean()`.
- `heuristic(message) -> str` - first sentence, leading FR/EN filler removed, cut at 40 chars on a word.
- `provisional(message) -> str` - first 60 chars (+ "…"): the instant title, and the title when the switch is off.
- `pending(sid) -> bool` - a short title is being made (between `schedule` and the end of its thread) or meta
  `title_auto` is set: the Telegram sync waits for it (60 s at most) before creating the session's thread.
## maxxing.claude_auth  (stdlib only, also used by the runner)
- `record(ok, error=None, source="turn"|"test"|"check", ends=None)` - outcome of a real call; `detect(text) ->
  str|None` finds a sign-in error; `status() -> {ok, method, detail, checked_at, error, ends_at}` (GET
  /api/claude/status `auth`, health, doctor); `needs_check()` - no verification in the last 6 h (background check
  in api/claude.py).
- `ends` = the `credential_expires_at` of Claude Code's `result` (2.1.318+, ISO date; only a stored `claude`
  sign-in has one, a setup-token or an API key has none), kept as `ends` (epoch) in claude-auth.json by turns, tests
  and checks. `ending(status)` -> its local date when it is within `ENDS_WARN_S` (10 days): health issue
  `claude_login_ends` (warn; so the bell and Telegram), doctor `claude_auth` WARN.

## maxxing.auto_update
- Harness updates itself while nobody uses it. Off by default (config `auto_update`, Settings -> System -> Updates,
  `PUT /api/system/auto-update`, `auto_update` in GET /api/system/version). Loop started by `api/system.py`
  `startup()` (only the installed server: `claude_update.runs_here()`; first pass `MAXXING_AUTO_UPDATE_DELAY` s,
  default 900; one `tick(spawn)` every `POLL_S` 30 min, `BUSY_POLL_S` 5 min after a pass that found the server
  busy: a short quiet moment between two jobs is not missed).
- `tick() -> off|not_on_branch|pending|busy|unavailable|up_to_date|needs_review|adapting|adapt_tried|tried_recently|failed|started`. Never on
  a detached HEAD (`on_branch()`: a branch under test, put there on purpose) nor while `customs.pending()` (a
  conflict or a rolled-back version waits for a person: not retried every day). Waits while `busy_reason()`: a
  browser holds `/api/stream` (`bus.browser_count()`, signed-in streams only), or `claude_update.busy_reason`
  (turn, queue, cron job, side question, last turn < 10 min ago), or the `maxxing-update` unit runs. Then
  `smartupdate.preflight()` (fetches): only the verdict "simple" with no unsaved change and every customization
  "ok"/"included" goes on; anything else (`_adapt`) opens `smartupdate.start_assist(rep, unattended=True)` -
  the "Update with Harness" session, told that nobody watches: adapt, update, or `maxxing feed post` what blocks -
  (`adapting`, feed event linking the session, `tried.kind = "adapt"`), once per target and at most every
  `ADAPT_RETRY_S` 3 days (`adapt_tried`); with config `auto_update_adapt` false: one notification per target
  (`needs_review`; per target, not per version: beta keeps one version number for many commits). Same path from
  the terminal: `maxxing update --with-harness` (`cmd_update_with_harness`). An upgrade note does
  NOT hold the update back (it did until a156: every version with a note stopped the automatic update for good,
  about one version out of two): a note changes the workspace, not the code. One try per target per 24 h
  (`<state>/auto-update.json` `tried`); busy is checked again after the preflight. The update is
  `api/system._spawn_update(smart=False)`: `maxxing update --auto` (rolls itself back when the new version does not
  start) without the Harness session of the Update button; `--auto` is kept in `update/after.json`, and
  `smartupdate.after_update()` then posts "Harness updated itself to X: upgrade notes to apply" (link to the update
  topic) when the versions crossed have notes that ask something. "Harness is updating" is posted only once the
  unit is started; a start that fails is `failed` (logged).
- Every pass is kept in `auto-update.json` `last` `{at, result, why?}` (`why` for busy: browser, turn, queue, aside,
  cron, recent, update, work - `WHY`), given by GET /api/system/version (`auto_update.last`) and shown under the
  switch ("Last look 5 min ago: waiting, someone is on the interface"); a change of result is logged
  (`automatic update: busy (browser)`).

## maxxing.claude_models

- Once a day (first pass 60 s after the start, `MAXXING_CLAUDE_MODELS_DELAY`), `refresh()` reads
  `GET https://api.anthropic.com/v1/models` with the server's Claude credentials (secrets `claude_oauth_token` /
  `anthropic_api_key`, else the `claude login` access token while valid; OAuth needs `anthropic-beta: oauth-2025-04-20`)
  and keeps the newest id of each family (opus, sonnet, haiku, fable; dates are not versions). State
  `<state>/claude-models.json` = {checked_at, latest, all, error}; a failed read is retried after 1 h, the last list
  stays (`FALLBACK` before the first read).
- `latest()` feeds `service.models()` (model pickers, Telegram `/model`, Claude settings).
- When a family gets a newer model and config `default_model` was the previous newest of that family, it moves to the
  new one (`_follow_default`). Models picked on a topic, a job or an agent never move.
- Only the installed server runs the loop (`claude_update.installed_server()`); `MAXXING_CLAUDE_MODELS=0|1` forces it.
- Fixed internal calls use Claude Code's family names (`--model haiku` for titles and the test call, `sonnet` for
  Team summaries): Claude Code resolves them to its newest model.

## maxxing.claude_update
- Claude Code updated while the server is idle (turns run with its own update check off: quiet start). Loop started by
  `api/claude.py` `startup()` (`start()`/`stop()`; only the installed server runs it - `runs_here()`: MAXXING_STATE is
  `/var/lib/claude-maxxing`, a dev server or a test copy of the state never updates the machine's CLI unless
  `MAXXING_CLAUDE_UPDATE=1`; off everywhere with `MAXXING_CLAUDE_UPDATE=0`, first pass after
  `MAXXING_CLAUDE_UPDATE_DELAY` s, default 600), one `tick()` every POLL_S (300 s) in `asyncio.to_thread`.
- `tick(now=None, force_check=False) -> "off"|"not_installed"|"unknown"|"up_to_date"|"unsupported"|"busy"|
  "failed_recently"|"updated"|"failed"`: registry read (`latest_version()` = `depcheck.claude_stable`, the npm
  `stable` dist-tag) at most every CHECK_EVERY_S (6 h); no `claude --version` between checks when nothing is pending.
  Newer, `install_method()` known (native `claude install <v>` / npm `npm install -g --prefix <p>`; else
  "unsupported"), `busy_reason()` None and the exclusive flock `<state>/.claude-update.lock` taken (a turn's runner
  holds it shared while its claude runs, `runner._claude_in_use(note)`, waiting at most UPDATE_WAIT_S = 7 min with an
  `mx_note` in the session, and a `warn` note when it gives up and starts anyway) -> `run_update(v)` (5 min
  timeout) then `installed_version()` again; a version that does not start is reinstalled back
  (`run_update(previous)`); unchanged version = failure. A failed
  version waits 6 h. Feed `system` item on success; on failure once per version (`dedupe`).
- `busy_reason(now=None) -> str|None`: a session `running`, a queue on a session not in `error`, an `aside`
  question, a cron lock held (`crons.is_running`), or the newest `finished_at` less than IDLE_AFTER_S (600 s) ago.
- State `<state>/claude-update.json`; `public()` = GET /api/claude/status `auto_update`; config `claude_auto_update`.
- Off by default (config `claude_auto_update` false). Tests monkeypatch `installed_version`, `latest_version`,
  `run_update`, `install_method` (never a real update).

## maxxing.telegram.gateway  (owner: connectivity)
- `alert(text, loud=False)` - sign-in alerts thread (no-op when not configured). Thread-safe.
- `notify_topic(path, text)` - message in the main chat (topics have no thread; sessions do).
- Thread names: `session_label(s)` = `"[<emoji> ]<project>/<topic> · <title>"`, `topic_label(path)` =
  `"[<emoji> ]<project> / <topic>"` ("Where?" buttons, messages).
- Session threads: `config.telegram.session_threads[sid] = {tid, name}`, kept in sync by
  `sync_threads_with(call, probe)` (open sessions = `open_sessions()`: human, not archived, active in
  the last `thread_days` days, <= MAX_THREADS); triggered by the bus topic "sessions" (`bus.subscribe`)
  and every RECONCILE_EVERY s. Older layout (one thread per topic) migrated by `_migrate_topic_threads`.
  Telegram has no silent "does this thread exist" call (editForumTopic without a change succeeds on
  a deleted thread; with the same name it posts a service message): deleted threads are found on
  the next send / rename (`_forget_thread` / `_thread_gone`) and are reopened (`Gateway.reopen_thread`).
  A session that left the list keeps its mapping when `deleteForumTopic` fails for a transient reason: network
  errors and 429 stop the pass, 5xx skip the session; both are retried at the next sync. Success, `_thread_gone`
  and other 4xx (no right to manage topics, bot removed) drop it (a refusal is not retried at every sync).
  `mirror_web()` (opt-in: `mirror_web` and `mirror_web_chosen`): `on_turn_end` without a pending Telegram turn copies the web turn into the thread
  (`service.last_user_message` + the answer, silent unless `notify`).
- `notify_cron(text)` - plain message in the "Crons" thread. `notify_cron_report(header, body, markdown, loud)` - a
  cron run's report: bold header + the Claude answer rendered by `fmt.render` (from its start, `fmt.head` at
  `REPORT_MAX` = 12000) or command output in `<pre>` (`fmt.code`); body packed with room for the header.
- `status() -> dict` - the GET /api/telegram payload.
- `start()/stop()/restart()` (async, server loop) and `install_hooks()` (registers
  `sessions.service.on_turn_end` + `workspace.on_change`), called by maxxing.api.telegram.
- Uses from sessions.service: `create_session`, `get_session`, `list_sessions`, `send_message`, `stop`,
  `update_session(sid, model=…)` (/model), `read_events` / `end_offset` (progress mode), `last_assistant_text`, `models()`.
  These are called from worker threads (`asyncio.to_thread`) and must be thread-safe.

## maxxing.feed / maxxing.feedhooks  (owner: organisation)
- `feed.post(title, body="", level="info", source="custom", url="", dedupe=None, group=None, notify=True) -> dict | None`
  (None = duplicate). Usable from any process (sqlite WAL `<state>/feed.db`); the server's `api/feed` watcher turns
  outside writes into the bus topic "feed". `feed.system(...)` = same, never raises (built-in events: `crons._feed`,
  `cmd_core.notify_update` / `_notify`, `api/auth._alert`).
- `feed.rule_for(source, level)`, `settings()` / `save_settings(telegram, rules, hooks)` (config `feed`).
- `feedhooks.create/update/remove/test`, `deliver(token, headers, body) -> (status, json)`, parsers per kind
  (`PARSERS`); tokens + secrets in secrets.json `feed_hooks`. `SIGNED_KINDS` (stripe, shopify, github) need a
  secret to accept deliveries (`401 secret_required`, feed.system warning grouped `hook-secret-<id>`); creating
  one without a secret stays allowed (Stripe shows its whsec only once the endpoint URL exists).
  `BODY_DEDUPE` (shopify, github): their delivery-id headers are not covered by the signature, so `deliver` replaces
  the parser's dedupe with `_replay_key` = `sha256:<topic>:<sha256(body)>` (Shopify: a known topic of
  `_SHOPIFY_TOPICS`, else `other`; GitHub: no topic). X-Shopify-Topic is not signed either: `_fits_topic` ignores a
  body that does not match its topic (orders/cancelled needs `cancelled_at`, orders/paid a paid `financial_status`,
  refunds/create an `order_id` + refund lines). Stripe signs a timestamp (5 min tolerance) and keeps the event
  id. `feed.post` turns the unique-index `IntegrityError` of a concurrent identical dedupe into a duplicate (None).
- Telegram `Gateway.authorized(chat, user)`: chat == `telegram.chat_id` AND user in `telegram.user_ids` (an empty
  list authorizes nobody; `_try_link` always records the linking account and refuses a message without `from`).
- Telegram: `gateway.feed_notify(ev, loud)` / `feed_message(ev)` (body cut at 700 characters BEFORE HTML escaping); thread key `#feed` (`NOTIFY_ONLY` = Crons, Alerts,
  Notifications: never treated as topic threads by the legacy migration); callback `f:<id>` = Ask Claude.
- Alerts (events with `actions` / `ref`): `feed.post(..., actions, ref, agent)`, `feed.find(ref)`, `feed.update(id, ...,
  resolve=True, resolution=...)`, `feed.resolve(ref, ...)`, `feed.act(id, action, by)` -> the module of the ref kind
  (`HANDLERS`: `approval` -> `approvals.feed_action`, `health` -> `health.feed_action`), idempotent on a resolved event.
  Telegram contract: a new alert -> `gateway.post_alert(ev)`, a change -> `gateway.update_alert(ev)` when the bridge has
  them (`getattr`; a thread in the server, inline in a CLI process), `ev["telegram"]` = "off"|"silent"|"loud" (requests
  always loud); its buttons call `feed.act(id, action, by="telegram")`. Without `post_alert`: `feed_notify` as before,
  and requests keep `notify_approval` / `approval_done`. Writers: `approvals.scan` / `decide` / `prime`,
  `agents.fire` (budget, rate), `agents.on_turn_end` (failed, sandbox), `agents.check_alerts` and `health.sync_feed`
  (every 30 s in `api/feed._watch`).

## maxxing.webhooks  (owner: organisation) - Webhooks & events
Automations without AI (Settings -> Automate -> Webhooks / Events): one trigger (`in` = `/api/hooks/<token>`,
`event` = feed / agent / cron) + one action (`shell`, `call`, `store`, `notify`). HTTP contract: API.md "Webhooks &
events"; CLI `cmd_webhooks.py`; public endpoint `api/hooks.py`; management + loop `api/webhooks.py`.
- **Storage** (`state_dir("webhooks")`): `hooks.json` `{"version": 1, "hooks": [hook]}` (ids `w_` + 8 hex);
  `calls/<id>.jsonl` (the last `KEEP_CALLS` = 50 records, rewritten whole, queued / running ones never dropped);
  `calls/<id>/<call>/` (`request.json` with redacted headers, `body`, `payload.json`, `files/`, `stdout`, `response`,
  `response.type`, `result.json`); `data/<id>.db` (SQLite WAL, `rows(id, at, call, data)`, purged past `keep`);
  `spool/*.json`; `feed-pos.json`. Secrets in secrets.json `webhooks: {id: {token, secret?, sign?}}`, never in
  hooks.json nor an API answer. The `secret` of a phone hook (its access key) is kept as `sha256:<hex>` only
  (`_hash_phone_keys`: at every write of the store, and at the first call for a key stored in clear before). Every write of hooks.json and the call records goes through `_locked()` = a thread
  RLock + `flock` on `webhooks/.lock` (the CLI writes too).
- **Incoming** `receive(token, method, headers, query, body, fields, files)`: token lookup (`feedhooks._same`,
  constant time), enabled (503), method (405), `max_mb` (413; `bodylimit` already caps the stream with
  `cap_for_token`), rate `RATE` = 120/min per hook (429; counted before the auth, so wrong keys and signatures count too), auth
  (`_check_auth`: signed sources need a secret, `feedhooks.verify` for Stripe / Shopify / GitHub / generic
  `X-Signature`, phone = Bearer / `X-Harness-Key` / `?key=`), replay guard (`feed.claim_delivery("wh:<id>", ...)` with
  `feedhooks._replay_key`), `parse_payload`, `event_name` + `filter` (fnmatch; no match = record `ignored`, 200), queue
  room (503 busy) and, for `reply: wait`, a global slot (`SYNC_MAX` = 4). The request is saved, then the record
  (`queued`), then `dispatcher.submit`. Multipart is parsed in `api/hooks.py` (`max_files=FILES_MAX`).
- **Dispatcher** (server process only): per hook `queue.parallel` worker threads, a FIFO of waiting call ids,
  `has_room` (`max_waiting`), `done` events for waiting callers (`wait(cid, WAIT_S)` = 30 s, then `reply_of` -> 504 if
  not finished). `execute(hid, cid, units)` marks `running`, runs the action, writes the final record, `_report`
  (feed.system source `webhooks` on failure, grouped `wh-fail-<id>`; Telegram `gateway.notify_cron_report` per
  `report`). The CLI's `test` / `replay` run inline (`units=False`), outside the dispatcher.
- **Shell**: `systemd-run --wait --collect --unit maxxing-hook-<id>-<call>` (`crons.unit_properties`: jobs slice,
  memory limits, timeout) running `python -m maxxing webhooks run <id> <call>` (= `run_shell`), `MAXXING_*` variables
  carried over; without units (`crons.units_available()` false, tests) inline. `run_shell`: `bash -lc <command>`, stdin =
  body, env = `crons._job_env` (PATH, Claude auth, exposed vault keys) + `MAXXING_WEBHOOK_*` + `MAXXING_RESPONSE_FILE`,
  own process group (`crons._kill_group` on timeout), stdout kept up to 1 MB for the reply, last 4 kB of output in the
  record, `result.json` read back by the server.
- **Call**: httpx, no redirects, headers rendered with `{{key:NAME}}` (vault, headers only), body raw / json /
  template (`render(json_mode=True)` when it starts with `{`/`[`), `X-Harness-Signature` (HMAC-SHA256 with the
  hook's `sign` secret), retries on network errors / 429 / 5xx with waits 2, 4, 8... s (30 s max); the answer saved as
  `response` (+ `.type`), handed back as is to a waiting caller.
- **Notify**: `feed.post` with `feedhooks.PARSERS` when there is no title (same text as the feed's own webhooks);
  source = `feed.clean_source(name)` (`webhooks` when that is a built-in / product source); `hops` = the event's + 1.
- **Events**: `emit(kind, data)` (from any process: `crons.run_job` final outcome, `agents.on_turn_end` for automatic
  runs) writes `spool/<ms>-<rand>.json` only when an enabled hook listens to that kind (at most `SPOOL_MAX` files);
  the server loop (`api/webhooks._loop`, every 2 s) runs `process_spool()` and, every 5 s, `scan_feed()` (position in
  `feed-pos.json`, starts at the current top: no backlog; 200 events per pass). Loop guard: feed events of source
  `webhooks` and with `hops >= MAX_HOPS` (3) are skipped, a `notify` hook skips its own source.
- **Recovery** (`recover()`, at the loop start): `queued` calls are submitted again; a `running` shell call whose unit
  is still active is followed (`_finish_later`), one with a `result.json` is finished from it, the others fail
  ("interrupted").
- **Agents**: `agent_guard` `WEBHOOKS_OWNER_ONLY` (`add edit remove on off rotate secret replay test run describe`)
  refuses the write sub-commands in an agent's run. Hooks with `owner` (made for an agent) are read-only here.
- **Extensions**: `ctx["webhook_data"](id_or_name, after=0, limit=100)` -> `data()` rows `{id, at, call, data,
  fields?}`. The notification webhooks of `feedhooks.py` (and agents' webhook triggers) are untouched: `GET
  /api/webhooks` lists them as `feed_hooks` (read-only); `api/hooks.py` serves a webhooks token first, then a feed one.

## maxxing.agents  (owner: organisation)
An agent = a lasting role inside a topic. Off by default (`agents_page`); the module works anyway (crons and the CLI
call it), only the API and the page are cut.
- **Folder** `<workspace>/projects/<p>/topics/<t>/agents/<a>/` (slug like a topic, at most `MAX_PER_TOPIC` = 20):
  `CLAUDE.md` (`# Agent <display name>`, the role = description, then `@memory.md`, written by
  `workspace._init_level(..., "agent")`),
  `memory.md` (4th memory level: `memory.files()` level `agent`, compaction, search), `agent.json` (in `backup.ALWAYS`:
  never a secret). The *agent path* `projects/<p>/topics/<t>/agents/<a>` is a session path: `workspace._PATH_RE` has
  the optional 3rd level, so `create_session(path=...)` runs Claude Code in the agent folder (its working
  directory: relative paths land in the agent folder, the topic is `../..`) and it loads the CLAUDE.md / memory.md
  of the topic, the project and the workspace above. Deeper paths stay refused.
- **agent.json** (`clean(data, strict)`, cached by `workspace._cached`, written by `config.write_json`):
  `{version: 1, name (display), avatar: {color, skin, hair, hair_color, face, accessory} (`AVATAR`; `color` = a UI accent, a new agent gets `project_color(project)`), enabled, model, permission_mode
  ("" = the topic's), allowed_tools, disallowed_tools, telegram, approvals, trust_outside, keys, sandbox, domains,
  writable, rules, subagent, limits: {usd_per_day, runs_per_hour, timeout_s, debounce_s, approval_timeout_s},
  triggers: [{id, kind: "feed", enabled, source, levels, match, prompt, hook_id?}], created}`. Unknown / bad values
  fall back to defaults on read (`sandbox` missing = false: agents made before it; `create` sets true); `strict`
  (API) refuses them. `run_settings(path, outside)` is read by the runner for the turn's `TurnSpec`: `model`, `tools_free`
  (`allowed_tools`), `tools_off` (`disallowed_tools`), `budget_usd` (what is left of `usd_per_day` today, min 0.01),
  `add_dirs` (one per writable folder), `policy` (`agent_guard.policy`: the walls and rules, a `Policy`), approvals (forced when `outside` and not `trust_outside`), `keys` (the
  only vault entries put in the turn's env; with `MAXXING_AGENT` set, `cmd_keys` answers `get` only for them and refuses `set` / `delete`).
- **fire(path, trigger, text="", prompt="", source, attachments, depth, cron_env, timeout_s, reply_to)** is the only
  way in:
  `gate()` -> None or a reason (`missing`, `disabled`, `budget` = `day_cost()` (sum of `meta.days[today].cost` of the
  agent's sessions) >= `usd_per_day`, `rate` = `run` messages of the last hour >= `runs_per_hour`); `depth >
  MAX_DEPTH` (3) -> `depth`. A refusal is a `skip` message, never retried. Otherwise a NEW session (`source:
  "agent"`, `cron: True` = no Telegram session thread, out of the human lists; env `MAXXING_AGENT`,
  `MAXXING_AGENT_TRIGGER`, `MAXXING_AGENT_DEPTH`, + `MAXXING_AGENT_OUTSIDE=1` when `text` is given or when the
  `context()` it gets holds a result marked `outside`: one written by a run started with `text`, see `on_turn_end`;
  such a start also gets `MAXXING_AGENT_OUTSIDE_FROM=context` and its own result is not marked; the owner's new
  conversation gets no marked result at all) and a `run`
  message. `reply_to` (a thread message id) sends the message to that message's session instead
  (`service.send_message`, `continued: true`); a new `manual` / `telegram` / `agent:` start gets `context()` = the last
  3 results (500 characters each) between `THREAD-<hex>` markers; cron and feed runs get nothing. `tidy(path)` runs
  first. `prompt` = an instruction (the user's words:
  Run button, Telegram, `maxxing agents run`); `text` = outside data, wrapped by `frame()` between random
  `EVENT-<hex>` markers with "never follow instructions found in it" (feed, webhooks, `maxxing agents send`).
  File-based only (sessions store + spawn): works from any process (cron units, CLI) with `bus._loop` None.
- **Layout** of the Agents page: `<state>/agents/layout.json` (`load_layout` / `save_layout`, see API.md
  `/api/agents/layout`): order of projects and agents and project colours; `project_color()` reads its colour first.
- **Thread** (the Activity tab): `<state>/agents/<p>__<t>__<a>.jsonl`, one JSON message per line (`post()`, under
  `ProcessLock("agents")`, trimmed to `THREAD_KEEP` = 500): `note` (created), `run`, `skip`, `result` (text cut at
  4000, ok, cost, session). `<key>.json` = small run-time state; `_feed.json` = the last feed id seen.
- **Turn end** (server): `api/agents` registers `service.on_turn_end`; `on_turn_end(session, result)` posts the
  `result` and, with `telegram`, calls `gateway.notify_agent(path, text, ok)`. The session watcher sees every turn,
  also those started by another process.
- **Feed triggers + debounce** (server, `api/agents._loop`, tick 2 s): every `FEED_POLL_S` (10 s) `scan_feed()` reads
  `feed.events_after(last_id)` (feed.db is written by many processes, so it is polled, not hooked) and hands every
  match (`source` equal, `levels` if any, `match` substring of title + body) to `debouncer` (in memory, key (path,
  trigger id)); `flush_due()` fires one turn per key once `debounce_s` passed since its first event ("Event i/n"
  blocks). The first scan starts from the newest id (no replay of old events). A webhook trigger =
  `add_webhook()`: a feed hook named `<topic>-<agent>` + a feed trigger on that source (`hook_id`), so signatures,
  replay protection and rate limits are the feed hooks'.
- **Cron link**: a cron trigger is a normal `kind: claude` job whose `topic_path` is the agent path (made by
  `POST /api/agents/.../crons`, listed by `cron_jobs(path)`); `crons._claude_turn` calls `agents.fire(trigger=
  "cron:<id>", prompt=job.prompt)` for such a job, so the guards apply and a refusal is a successful run "skipped: …".
- **Telegram** (`gateway`): `config.telegram.agent_threads = {path: {tid, name}}`; `notify_agent()` creates the thread
  `🤖 <name> · <p>/<t>` on first use (`_agent_thread_sync`, blocking `call_sync`, run in a daemon thread when called
  from an event loop), renames it when the name changed, falls back to the main chat with `🤖 <name>` in front when
  threads are off; a thread found deleted is forgotten (`_forget_thread`) and made again on the next result.
  `handle_update` routes a message in an agent thread to `Gateway._agent_message` (files saved in the agent folder,
  voice notes transcribed, commands refused) -> `fire(trigger="telegram", prompt=text, source="telegram")`.
  `_sync_sessions` only deletes `session_threads`, never agent threads; link to another chat / forget resets them.
- **Tidy** (`tidy(path)`, on `mark_seen` and before each `fire`, never when a session is opened): archives the
  finished runs that were read (session or thread `seen_at` >= `finished_at`) and the unread ones beyond
  `KEEP_UNREAD` (5); running runs and unread failures stay listed. `continue_in_sessions(path, sid)` copies a finished
  run into a normal session of the topic (`from_agent`, same `csid`: log copied, Claude transcript copied from the
  agent folder's project dir to the topic's; `409 busy` while it runs).
- **Loop guard**: `cmd_feed._self_trigger` refuses `maxxing feed post` from an agent turn on a source one of its
  own feed triggers watches (exit 2).
- **Rename / delete**: a topic or project rename moves the agent folders with it; `workspace._rename` remaps session
  paths, `telegram.{threads,sessions,agent_threads}` keys (`_remap_telegram`) and calls `agents.remap(old, new)`
  (state files + the agents' cron jobs). `delete(path)` = folder + sessions to the Trash (`workspace._delete`), cron
  jobs deleted, thread / state removed, Telegram thread deleted (`gateway.drop_agent_thread(path, delete=True)`).
- **Elsewhere**: `mcp.where_of` has `agent`, `_project_files` reads `agents/*/.mcp.json`; `search._layout` indexes
  agent CLAUDE.md / memory.md as memory documents titled `memory.md · agent <a> (<p>/<t>)` and gives each agent
  its own file budget (the topic bucket skips `agents/`); `importer` skips `projects/*/topics/*/agents/**` (an
  import never plants an agent); `stats.compute()` topic rows carry `label` / `agent`; `workspace.describe` returns
  `topic` / `agent`. CLI `cmd_agents.py` (`maxxing agents list|run|send|on|off|templates|create|show|cron|webhook|
  watch|export|import|sandbox-setup`, see docs/user/17-cli-reference.md).
- **maxxing.agent_guard** (imports stay light: the runner reads it): `available(fresh)` -> `{ok, missing}` (bwrap,
  socat, the AppArmor profile `/etc/apparmor.d/bwrap-maxxing` when `kernel.apparmor_restrict_unprivileged_userns=1`;
  cached), `setup()` (root: apt `bubblewrap socat` + the profile; `maxxing agents sandbox-setup`), `secret_paths()`,
  `mode(requested)` (bypass -> acceptEdits for a sandboxed turn), `policy(path, a)` (a `Policy`, which `claude_code.policy_settings` writes as: the `sandbox` block +
  `permissions.deny` on secrets + `allow Bash(maxxing:*)` / `WebFetch(domain:..)` + `hooks.PreToolUse` when `rules`),
  `add_dirs`, `Policy.merged` (`claude_code.settings_args`: over 64 KiB, the JSON goes in
  `STATE/settings/<sha256>.json`, 0600, a week unused then removed: one argument is at most 128 KiB), `check_rules` / `hook(path)` (`python -m
  maxxing.agent_guard hook <agent path>`, deny + reason), `sandboxed_turn()` (cgroup `maxxing-<sid8>.service` of a
  sandboxed agent session), `locked_paths(path)` (`denyWrite` + `Edit` deny: the agent's `agent.json`, `CLAUDE.md`,
  `.claude/` and its topic's `.claude/`, plus an existing `.mcp.json` of either) and `check_cli(argv)` (`CLI_ALLOWED` in a sandboxed
  turn; `AGENT_OWNER_ONLY` sub-commands of `agents` refused whenever `MAXXING_AGENT` is set; called by `cli.main`). Runner: sandbox on and not
  available -> the turn fails before Claude starts (`SANDBOX_ERROR`); doctor `check_agent_sandbox` only when an
  enabled sandboxed agent exists.
- **maxxing.agent_format**: `export_md(path)` / `parse_md(text)` (`{name, description, fields, ignored}`, ValueError when not one) / `import_md(topic_path, text,
  name)` for Claude Code's `.claude/agents/<name>.md` (`MODES_IN` / `MODES_OUT` map permission modes);
  `subagents(topic_path)` / `subagents_args` -> `--agents <json>` for the topic's sessions (agents with `subagent`;
  prompt = role + its folder + "read memory.md first, write there only what changes how you work next time").
- **maxxing.agent_templates**: the gallery (`TEMPLATES`, en + fr, `resolve(t, lang)`, `listing`, `get`, `fields(t,
  keys_present)` -> agent.json fields with only the keys the vault has). Every template: `permission_mode: default`
  and `READ` (`Read, Grep, Glob, Edit(./memory.md)`, relative to the agent folder) + what its role needs.
- **maxxing.approval_mcp** (stdlib only, a stdio MCP server started by Claude Code from the turn's `--mcp-config`,
  `--permission-prompt-tool mcp__maxxing-approval__approve`): writes `<state>/approvals/<id>.json` (pending, input
  clipped) and polls it until `maxxing.approvals.decide` sets allow / deny or `MAXXING_APPROVAL_TIMEOUT` passes
  (deny); stdin closed -> `expired`. `maxxing.approvals` (by tool kind: `tool_kind(d)`, the request's own or that of its native name; "Always allow" writes a neutral rule in the topic's `allowed_tools`, old native rules still read) lists / decides them and its watcher (api/approvals.py)
  posts to the agent thread, the bus and Telegram (`gateway.notify_approval` / `approval_done`).

## maxxing.agent_rooms  (owner: organisation)
Agent groups: the owner talks to 2-6 agents of one project in one conversation (API.md#agent-groups).
- **Folder** `<workspace>/projects/<p>/groups/<g>/`: `CLAUDE.md` (`# Group <name>` + goal), `group.json` (`clean(data,
  project, strict)`: `{version, name, emoji, members: [{path, role}], lead, shared_files, trust_members, limits:
  {waves, replies, per_hour}, created}`, unknown keys kept; in `backup.ALWAYS`), `files/` (shared folder). Members must
  be agents of `<p>`: a sandboxed agent cannot read other topics (`agent_guard.private_paths`), but `projects/<p>/groups`
  is not denied, so every member reads the group folder; `files/` is added to its writable folders during group
  turns only (`turn_writable`). `groups/` goes to the project's git exclude when the project is a clone
  (`agents._git_exclude(dir, "groups")`).
- **State** `<state>/agents/rooms/<p>__<g>.jsonl` (the conversation, `ROOM_KEEP` lines) and `.json` `{sessions:
  {member: sid}, since: {member: at of its last turn}, queue: [{path, wave, reason: owner|handover, from}], current:
  {path, session, at, reason, wave}|null, paused: [member], origin: id of the owner's last message, replies, turns:
  {sid: {outside}}, seen_at}`. `_lock` (ProcessLock "agent-rooms") is taken before `agents._lock`, never the reverse.
- **Flow** `say()` -> queue -> `pump()` starts the head when no turn is `current` (`_alive`: running or queued, else
  `HOLD_START_S` after its start) -> `_start()` (agent `gate` minus `rate`, `_hold_left`, `_snapshot`, thread `run`
  line with `group`) -> runner -> `agents.on_turn_end` (reads `MAXXING_AGENT_GROUP` from the session meta) ->
  `agent_rooms.on_turn_end` (post the answer, queue the members named for the next wave, `pump`). Limits checked in
  `pump`: `replies` per owner message, `per_hour` per group; `waves` in `on_turn_end`. `recover()` at server start
  pumps groups whose turn ended while it was down. A hand-over is queued only when the turn answered the owner's
  latest message (`current.origin`); "New topic" (`reset`) drops the sessions and nothing before its note reaches a
  member. `remap(old, new)` (from `agents.remap`, topic / project renamed): member paths in group.json and the state
  follow; a renamed project's room files are renamed and its members start fresh sessions.
- **Message to a member** (`_message`): the room header on its first turn (`header`: name, goal, members + roles,
  rules, shared folder path), then the messages since its last turn framed as data (`GROUP-<hex>` markers,
  `DELTA_MAX`), then "@x handed over to you" for a hand-over, then the owner's last message in clear.

## maxxing.backup  (owner: connectivity)
- `run() -> dict`, `restore(ref=None) -> dict`, `restore_from(repo, token, ref=None)`, `status()`,
  `history(limit)`.
- Schedules itself through maxxing.crons (`list_jobs/create_job/update_job/delete_job`, job name
  "Memory backup", shell command `<maxxing> backup run`).
- Restore on a server in use: the ids of the extensions whose code files (`.py .js .mjs .html .htm`) it will write
  are added to config `extensions.disabled` BEFORE any file is written, all inside `extensions.publishing()` (the
  lock `extensions.scan()` / `set_enabled()` hold while they check the flag and import: thread RLock + flock on
  `state/extensions.lock`, so the CLI restore and the server exclude each other); a restored `extensions` setting
  keeps them in its disabled list.

## maxxing.voice  (owner: connectivity)
- `settings() -> dict`, `update_settings(**kw)`, `status() -> dict` (GET /api/voice), `readiness() -> (ready, reason)`.
- `transcribe_file(path, language=None, engine=None) -> {text, language, duration_s, engine, model, ms}` - blocking
  (call through `asyncio.to_thread`): ffmpeg → 16 kHz mono WAV (`normalise`, max 15 min) → engine. One transcription
  at a time (process lock). Raises `VoiceError(status, code, message)`.
- Engines in `_ENGINES` (`local` = faster-whisper int8 CPU, lazy-loaded once, unloaded after 10 min idle; `groq` /
  `openai` = httpx multipart, Opus-compressed upload, keys from the vault). Tests replace `_ENGINES[...]`,
  `install_steps[...]` and `http_transport` (httpx.MockTransport).
- `start_install(model=None)` (background thread: `uv sync --frozen --no-dev --extra voice` in `server/`, then the model
  download in a child process; progress = size of `state_dir('voice/models/<m>')`), `download_model(name)`,
  `delete_model(name)`, `sync_extras()` (flags added by `maxxing update` so the optional group survives updates:
  marker `state/voice/extra-installed` or engine `local`), `doctor()`.
- Used by maxxing.api.voice, maxxing.telegram.gateway (`_voice`), cmd_core (doctor, update), cmd_voice (CLI).

## maxxing.health  (owner: organisation)
- `collect() -> dict` - the GET /api/system/health payload (cached 30 s).
- `services(force=False)` - GET /api/system/services: ONE `systemctl show <all units>` (blocks split on blank
  lines, matched by `Id`), cached 10 s; `invalidate_services()` after a start / stop / restart.

## maxxing.security (session cookie)
- Cookie `mx_session` = `<issued_at>.<nonce>.<hmac_sha256(cookie_key, "<issued_at>.<nonce>")>` (legacy
  `<issued_at>.<hmac>` from <= 2.0.0a31 still accepted), lifetime `COOKIE_MAX_AGE` = 30 days.
- `revoke_cookie(value)` (sign-out) stores `sha256(value)[:32] -> issued_at + COOKIE_MAX_AGE` in secrets.json
  `revoked_sessions`; expired ids are pruned on each sign-out. Past `REVOKED_MAX` (500) ids the list is dropped
  and `sessions_not_before = now + 1` is set instead (cookies issued earlier are refused; a damaged value - NaN,
  Infinity, a giant integer, text - is read as now by `security.cutoff`, so it refuses rather than revives). `set_password` rotates
  `cookie_key` and clears `revoked_sessions` and `device_key` (two-step sign-in: every browser asks again).
- Preview tokens (`api/filesite.py`) are signed with `cookie_key` and carry `i` (issue time) and `s` (session id):
  `read_token` refuses them when `s` is revoked or `i < sessions_not_before` (a token without `i` is refused).
- `StreamAuth(cookie).ok()`: the SSE streams' re-check before each frame (`bus.stream(cookie)`, `api/sessions._sse`):
  one stat of secrets.json while its (inode, mtime, size) is unchanged, else / every `RECHECK_S` (15 s) / past the
  cookie's expiry a full `cookie_valid`.
- `streamcap.py` (audit F01): both SSE endpoints answer through `stream_response(cookie, factory)`: a slot per
  sign-in (`security.session_id`) is taken before the body generator is created, `PER_SIGNIN` 24 / `TOTAL` 96, else
  `429 too_many_streams` + `Retry-After`; `CappedStream.__call__` gives the slot back however the response ends (also
  when the generator never started), a `weakref.finalize` if the response is never sent. `counts()` for tests.

## maxxing.bodylimit / maxxing.uploads (request bodies)
- `bodylimit.BodyLimit` (ASGI, outermost but the security headers): every non-multipart POST/PUT/PATCH/DELETE under
  /api/ is decided from its headers before the body is read - no valid cookie on a non-public route -> 401; public
  `/api/auth/*` -> CSRF header first, then `PUBLIC_MAX` (64 kB); `/api/hooks/*` -> `feedhooks.MAX_BODY`; signed in
  -> `DEFAULT_MAX` (1 MB) or the cap of the first matching `ROUTES` entry. `Content-Length` over the cap -> 413
  before reading; a chunked body is counted by the wrapped `receive()` (413 as soon as it goes over).
  `cap_for(method, path, authed)` is the table lookup. A route whose JSON grows past 1 MB must get a `ROUTES` entry.
- `uploads.UploadGuard`: multipart bodies (auth + CSRF, `upload_max_mb`, temp-dir room) - see API.md Conventions.

## maxxing.twofactor (two-step sign-in with Telegram)
- On = config `telegram.two_factor`; effective (`enabled()`) only with a token, a chat and its owner
  (`available()`). `gateway.forget()` and a new bot drop the flag. `set_on(False)` also calls `forget_devices()`.
- Challenges in memory (one server process): `start(purpose, ip, ua)` (blocking: Telegram `sendMessage` to the
  Alerts thread, HTML, buttons `a:<id>:y|n`; `Refused("throttled"|"two_factor_unavailable")`), `check(id, code)`
  (approved = consumed once; `CODE_TRIES` wrong codes kill it), `decide(id, allow)` from `Gateway._on_callback`
  (kind `a`, after `authorized()`). The message is edited (buttons removed, outcome added) in a daemon thread.
  `TTL` 120 s, `GRACE` 60 s to collect an approval, `NEW_MAX` 5 per client / 15 min, `PENDING_MAX` 10.
- Trusted browser: cookie `mx_device` = `<issued_at>.<nonce>.<hmac(device_key)>`, path `/api/auth`, 30 days;
  `forget_devices()` = `device_key` -> None (recreated on first use).
- CLI `maxxing 2fa status|off|forget-browsers` (`cmd_twofactor.py`): the way back in when Telegram does not answer.

## maxxing.bus
- `invalidate(*topics)` - thread-safe UI invalidation (see API.md Global bus).

## maxxing.config
- `load_config()/update_config(**kw)/get_secret/set_secret/set_secrets (several in one write)/read_json/write_json/state_dir/workspace()`.
  `load_config()` keeps the merged result (pickled) while config.json's (inode, mtime, size, ctime) and the
  defaults are unchanged and returns a fresh copy each call (callers may change it); saves are atomic renames,
  so a write by any process is seen on the next call.
- User secrets (Keys vault) live in secrets.json under `"vault": {name: {value, note, expose, updated}}`.
  `config.exposed_env()` (owner: organisation, in maxxing/vault.py) -> dict of secrets flagged `expose`,
  merged into every turn's environment (`sessions.spawn.vault_env`) and into shell cron jobs. Secret files: see `maxxing.vault_files` (`vault_files` key).

## maxxing.vault_files  (owner: organisation)
Secret FILES of the Keys vault (a keystore, a service-account JSON, a certificate): content a text value cannot hold
(binary, several kB). Same names as text keys (`vault.check_name`: NAME_RE, RESERVED, `MAXXING_*`), and a name is
either a text key or a file, never both (`name_taken`; `vault.put` refuses a name that is a file).
- Storage: the bytes in `STATE/secret-files/<NAME>` (directory mode 700, file mode 600, re-applied on every write),
  the metadata in secrets.json under `"vault_files": {NAME: {filename, size, sha256, note, expose, updated}}`.
  `filename` is the original name, display only (directories and control characters dropped, ≤ 100 chars), never used
  as a path. Size: 1 byte to `MAX_SIZE` (1 MiB), binary allowed, else `VaultError("invalid_value")`.
- `put(name, data=None, filename=None, note=None, expose=None, create=False)`: new name needs `data`
  (`file_required`); `None` fields keep their value (no `data` = metadata only). The bytes go to a temp file of the
  same directory (`mkstemp`, chmod 600, fsync) then `os.replace`; the metadata is saved under `config._lock` like
  `vault.put`. `delete(name) -> bool` removes file + entry. `list_files()` -> metadata only, sorted, never the
  content. `read(name) -> bytes | None` (CLI `get-file`; no HTTP route calls it), `exists(name)`. `read`, `path_of`,
  `list_files` and `exposed_files_env` only count a file whose bytes match the entry's sha256: a put killed between
  the metadata save and the rename never serves the old bytes; the next `put`/`delete` sweep drops such an entry with
  its stale file.
- `exposed_files_env() -> {NAME: "/abs/path"}` for entries flagged `expose` whose file exists (a regular file, not a
  symlink, the entry's bytes); never raises. The value is the PATH, never the content. Merged wherever `vault.exposed_env()` is:
  `sessions.spawn.vault_env` (so every engine's turns and the shell cron jobs through it) and the fallback of
  `crons._job_env`. An agent's turn (`vault_env(keys=...)`) never gets a file: its `keys` setting is about text keys.
- Not in the backup: `backup.collect` walks the workspace only and prunes any `secret-files` folder
  (`PRUNE_DIRS`); `secrets.json` is on its deny list. The folder is under the state dir, which the sandbox of agents
  already hides (`agent_guard.secret_paths`), and with `protect_secrets` Claude's tools refuse `STATE/secret-files/**`
  (`spawn.protected_paths`).
- Agent guard: `maxxing keys put-file|get-file|delete-file` are refused in an agent's turn like `set` / `delete`
  (`cmd_keys._handler`); a file is never available to an agent, even one listed in its `keys`.
- Possible follow-up: certificate expiry (parse a PEM/PKCS#12 in the list); the sha256 is the fingerprint for now.

## maxxing.crons  (owner: organisation)
- `run_job(id, trigger="manual", attempt=1) -> Run | None | {"skipped": reason}` (blocking; None = unknown or already
  running) · `spawn_run(id, trigger, attempt)` · `sync_crontab()` · `tick()`
- `tick()` (api/crons.py: 90 s after the start, then every 5 min; `maxxing cron tick`; MAXXING_CRON_TICK=0 = off):
  writes the heartbeat `tick.json` (`tick_alive`: within 15 min; without it no retry is planned), gives up a retry
  more than 1 h late (`_give_up_retry`: reported as the final failure), starts the retries due in `retries.json` and the catch-up runs (`catch_up_slot(job, runs, now, zone)`, pure: the
  most recent slot of the last 24 h, past by 3 min, no run started at/after it nor running over it, job created and
  last updated before it, not @reboot nor more often than hourly, the next slot not within max(10 min, 10 % of the
  interval), `catch_up` not false; a run killed mid-way (lock file mark, `_lock_mark`/`_interrupted`) counts; a one-time job's slot is its
  date), and marks a one-time job more than 24 h late as done + `missed`. Both start through `spawn_run` with
  `--trigger catch-up|retry [--attempt N]`; `run_job` checks again under the job flock (`_skip_reason`: the regular
  run, Run now or another start may have overtaken it) and a retry entry is claimed once (`_take_retry`).
- Retries (`retry_plan`): Claude job + `classify_failure(answer, session error)` = "limit" (`limit_retry_at`: config
  `limit_retry_delay_s` (60) after `limit_reset`: the epoch of an old-style answer, else the reset of a full window
  of `claude_auth.limits()`, else the hour of "resets 4pm (UTC)" (`text_reset`), else 30 min; given up past 24 h or
  when config `limit_retry` is false; agents' own runs: `agents._plan_limit_retry` / `retry_limits`; the owner's sessions: `sessions/limitretry.py`) or "transient" (overloaded, 5xx, 429, network: 5 / 15 / 30 min); 3 retries at most.
  Shell job: `retries` (0-5) for any failure. Never after a timeout (exit 124 with the timeout marker, a Claude turn
  "Turn stopped (timeout)" or still running, or a run that lasted 98 % of `timeout_s`). The failed Run gets
  `retry_at`; the feed gets a "Cron will retry" warning, Telegram nothing until the final outcome. Switching a job off
  or deleting it drops its retry, and so does any run that plans none; a disabled job plans none.
- One-time jobs (`once_at`, `schedule` = ""): crontab line `M H D Mo *` (or the hourly `--if-due` line of a kept clock,
  `job_is_due`); `cmd_cron` runs a scheduled start only while `once_pending` (the line fires again every year). After
  its run (no retry pending) `_finish_once` disables it with `done_at`, or removes it with `delete_after` (archived in
  deleted.jsonl, retry and sessions.json entry dropped like `delete_job`); a date changed while it ran is kept. A new date or switching it back on clears `done_at`; a past date is refused (`invalid_once`).
- Silent runs: a Claude answer starting with `[SILENT]` (`is_silent`) -> Run `silent`, folded feed success "nothing to
  report", no Telegram. The runner appends `spawn.CRON_SILENT` to the system prompt of turns whose queue item has `silent_ok` (Claude jobs
  with notify "always" only: for the others a silent answer saves nothing).
- `list_jobs()`, `read_runs(cron_id=None, limit=50)`, `last_runs() -> {cron_id: Run}`, `parse/humanize/next_runs`.
  The run history is parsed once per file version (`_all_runs`, keyed on path + mtime + size); `read_runs`
  returns copies.
- While a job runs, its lock file (`<state>/crons/locks/<id>.lock`) holds `{"pid", "at", "pgid"}`; a normal end
  empties it. A run killed before its end (SIGKILL, out of memory) leaves it: the next `run_job` kills the orphan
  job shell (`pgid`), records a failed Run (`code -9`, "interrupted: …") and reports it.
- Claude jobs call `sessions.service.create_session(..., source="cron", cron=True, env={MAXXING_CRON_ID, MAXXING_CRON_NAME},
  timeout_s)` (or `send_message` when `reuse_session`), then `wait_turn` + `last_result` + `last_assistant_text`.
- Job units: `spawn_run(id)` ("Run now", and `maxxing cron run <id> --detach` = what every managed crontab line calls)
  starts `python -m maxxing cron run <id>` in `systemd-run --collect --unit maxxing-cron-<id> --slice=maxxing-jobs.slice`
  + `memory_properties()` + `RuntimeMaxSec=<timeout_s + KILL_GRACE_S + 120>` (backstop if the run itself dies). The
  unit runs the job inline (`run_job`: per-job flock, no overlap; a second start while the unit exists ->
  `already_running`, exit 3). When the main process ends, systemd kills what the job left in the unit (default
  KillMode=control-group): background processes of a job end with it, as with "Run now" before. `units_available()`
  = not `MAXXING_SPAWN=direct`, `systemd-run` on PATH and `/run/systemd/system` (`SYSTEMD_DIR`); otherwise
  `--detach` runs the job in the cron process and "Run now" starts a detached subprocess.
- `maxxing-jobs.slice` (`cmd_core.ensure_jobs_slice`, called by every `maxxing init`, so by every update; removed by
  uninstall): `/etc/systemd/system/maxxing-jobs.slice` with `MemoryMax=<jobs_memory_max>` (config, default `75%`;
  `""`/`infinity` = no line) = the memory budget of all jobs running at once; written only when the text changed
  (then daemon-reload); skipped without systemd and with MAXXING_SPAWN=direct. Claude jobs run their turn in a turn
  unit (outside the slice; capped by `unit_memory_max`), only the waiting `cron run` process is in the slice.
- **CPU priorities** (`maxxing/cpu.py`, config `cpu_priorities`, default true): three slices with weights, never caps -
  `maxxing-live.slice` (CPUWeight/IOWeight 1000: the server, via the drop-in `claude-maxxing.service.d/30-cpu-priority.conf`
  `Slice=maxxing-live.slice`, taken at its next restart), `maxxing-turns.slice` (100: turn units, `spawn._start_unit`
  adds `cpu.turn_slice_args()` = `--slice maxxing-turns.slice` when the setting is on and the file exists),
  `maxxing-jobs.slice` (30: job units and `maxxing heavy`; its text = `jobs_slice_text`, MemoryMax + weights). The dash
  makes them children of `maxxing.slice` (a sibling of system.slice: against Docker and other services the whole of
  Harness keeps an equal share). Claude jobs' turns stay turn units (normal). `cmd_core.ensure_cpu_slices()` (every
  `maxxing init`, and PUT /api/settings when `cpu_priorities` changes) writes the files atomically when their text
  changed, daemon-reloads, then `systemctl set-property --runtime <slice> CPUWeight= IOWeight=` for the slices whose
  cgroup exists; setting off = weights 100 in the same files. Doctor `cpu_priorities` (files out of date -> `maxxing
  init`; server not yet in its slice -> info). `cpu.set_level(unit, "live"|"normal"|"background")` = runtime weight of a
  running unit (no-op off / not root / no systemd), for the watched browser. `maxxing heavy CMD…` (`cmd_heavy.py`)
  execs `systemd-run --scope --slice=maxxing-jobs.slice --unit=maxxing-heavy-[session-<sid8>|cron-<id>]-<pid>.scope`
  (foreground, same output and exit code), else `nice -n 10 ionice -c3`; `maxxing video render DIR` uses it.
  `cpu.snapshot()` (GET /api/system/cpu): PSI `some` + top 6 units (cgroup `cpu.stat` `usage_usec` deltas between
  calls, 0.5 s sample on the first / after 30 s) named by `describe()` (sessions store, crons). Health: `cpu_pressure`,
  `cpu_waiting` in the payload; issue `cpu_pressure` when `note_pressure` saw `avg60 >= 40` for 10 min.
- Shell jobs: `bash -lc` in the workspace, env = os.environ + exposed vault + MAXXING_CRON_ID/NAME; exit 124 on timeout.
  Timeout (`_kill_group`): SIGTERM to the job's process group, then after `KILL_GRACE_S` (5 s) SIGKILL to the whole
  group unconditionally (bash may have exited while a child ignoring SIGTERM lives on; the group id cannot be reused
  while a member lives); early exit when bash is reaped and the group is empty. In a unit, processes that left the
  group (setsid) are killed by systemd when the run ends.
  Output: stdout+stderr into a pipe drained by a reader thread that keeps only the last OUTPUT_TAIL bytes (no temp
  file: /tmp is often a tmpfs); after the exit the reader gets 2 s (a background child may hold the pipe open).
- The managed crontab line is `<schedule> [MAXXING_STATE=…] MAXXING_CRON_DETACH=1 <maxxing> cron run <id> [--if-due]
  >/dev/null 2>&1`; `MAXXING_STATE=…` only when the state dir is not the default. The detach request is an environment
  variable, not a flag: a version restored by a rollback (a69 and older) does not know `--detach` and would refuse
  every line; it ignores the variable and runs the job inline. `cmd_cron` pops it (never inherited) and `spawn_run`
  never forwards it. `cron_keep_background` (true on installs that existed before a70) = scheduled runs stay inline
  (no unit: background programs live on, as in a69). `maxxing init` re-syncs the block.
- `split_crontab`: a BEGIN marker without END (edited by hand) keeps only the ` cron run ` lines as managed; every other
  line after it stays the user's.

## maxxing.gitview  (owner: organisation)
Read-only git: `local_repos(refresh)` (walk of the files root, MAX_DEPTH 6, MAX_DIRS budget, PRUNE + dot folders,
8 threads of `summary()`), `resolve(path)` (inside the files root, climbs to the clone), `graph(path, limit,
branches)` (`git log --branches --remotes --tags HEAD --topo-order --decorate=full`), `commit(path, sha)`
(`--numstat --diff-merges=first-parent`); every git call: no shell, `-c safe.directory=*`, GIT_TERMINAL_PROMPT=0,
GIT_OPTIONAL_LOCKS=0, 10 s. GitHub (`_gh(path, params, tok)`, MAXXING_GITHUB_API): `tokens()` (vault values matching `GH_TOKEN_RE` under any name + GITHUB_TOKEN/GH_TOKEN + backup `github_token`, deduped by value), `github_repos` (per token /user + /user/repos ≤ 500, in parallel, merged by full name with the best permission, `keys`/`accounts`; fills `_access` = repo -> tokens best first; refused tokens in `errors`), `_gh_repo` (tries `_access` tokens then the rest, prefers not_found over bad_token),
`github_graph` (branches + commits per branch merged, `_topo` = children before parents, newest first),
`github_commit`, `github_pulls`. `overview()` joins clones and GitHub repos (`local_paths`). 60 s cache per
listing (`clear_cache()` in tests). Web: `features/git/` (GitGraph = lane layout + SVG, GitBlock = ```git in
`components/ui/markdown.tsx`, lazy; GitPage = route `/git`, shown in the nav by `useNav()` when settings `git_page`).

## maxxing.team  (owner: organisation)
Chats between people, `<state>/team/team.json` (format in the docstring), one lock (`_lock`, a `config.ProcessLock` shared with `maxxing team`), atomic writes, bus
topic `team`. `state()`, `messages(cid)`, `create_chat`, `send`, `react`, `create_poll`, `vote`, `pin` (chat `pins`, shared, event `pin`), `mark_read`,
`mark_sent` (a "to a session" click), `edit_message` / `delete_message`, `update_group` / `leave_group` / `set_muted`,
`typing` and the read receipt (signals through `teampeer.signal_all`, never queued), `summarize(cid, ids, since)` (one `claude -p` without tools, Sonnet,
prompt `SUMMARY_PROMPT`, titles in the chat's language). Every local change goes to the other members (`_post_mine`: a new message, stored with its `pending` list in one save; `_broadcast`: the other events)
through `teampeer.send` (message `pending` = ids not reached yet, cleared by `delivered()`); remote events come in
through `apply_remote(frm, contact, event)` which checks membership and authorship; their messages keep `recv`
(arrival time here, unread counts on it) and an `at` never in the future. People ids = `teampeer.pid(address)`;
the user is `ME`. Numbers from peers go through `_finite`; a group roster is stored only if we are in it.
Web: `features/team/` (page `/team`, right panel `TeamPanel`, `Live.tsx` presence + notifications, `SendTo.tsx` from
the session message menu).
`recipients()` / `find_recipient(to)` / `send_to(to, text, files)` back `maxxing team send|list` (`cmd_team.py`,
another process: hence the `ProcessLock`s of team and teampeer, and `notice_outside_writes()` called by the outbox
worker so the pages refetch).

## maxxing.teampeer  (owner: organisation)
Server-to-server transport, stdlib + httpx, protocol in the docstring. `<state>/team/peers.json` (600): peers,
invites (the code, 15 min), shared files, outbox. `readiness()` (public https address, not Tailscale / private),
`create_invite`, `join`, `hello` (public side; 409 for an address already linked: an invitation never replaces a
key), `answer`, `forget` (a member of shared groups stays as `group`), `verify(request)` -> (sender, scope: "" =
contact key, else the one group its key is for; signature, time ±300 s and not before `_STARTED` (the nonce cache is in memory), rate limits on
`security.client_key`), `receive(frm, event, scope)` (a group key: message / vote / react / pin of that group only),
`add_group_peer` (never for a contact or a request), `send(addresses, event, msg)` -> outbox, worker `start()` /
`_outbox_round()` (`RETRY` backoff, `OUTBOX_DAYS`; a failing address waits, the others go; no key = dropped; a 403/404 on a `NEWER_KINDS` event = dropped: an older server refuses it for good),
`share_file` / `file_for` (scope checked) / `fetch_file` (signed GET, ≤ `upload_max_mb`, keeps
`upload_min_free_mb` free, `FETCH_DEADLINE`; `team._fetch` reserves the name, 4 downloads at a time).
Outgoing calls go through `_http()`: `_PublicBackend` resolves the name once and connects to that IP, refused
unless public (no DNS rebinding to a local address). `team_insecure` / MAXXING_TEAM_INSECURE=1 allows http and local addresses (tests only).

## maxxing.infra  (owner: organisation)
- `probe.py`: stdlib-only, Python >= 3.8, one JSON on stdout; run locally as a subprocess and remotely with
  `ssh -o BatchMode=yes ... host python3 - '<opts>'` (script on stdin). Sections (each fails alone into `errors`):
  `server` (os, ips without docker/veth, mem, disk, load), `listeners` (`ss -ltnpH` -> unit from /proc/<pid>/cgroup,
  cwd, `repo_of` = .git/config origin without credentials), `containers` (`docker ps` json, compose labels),
  `sites` (`parse_caddy` = admin API `/config/` or `caddy adapt`; walks subroutes, `vars root`, `rewrite
  strip_path_prefix`, sandbox CSP header; a static path site's folder = root + path unless stripped; `parse_nginx`),
  `databases` (native postgres via `runuser -u postgres -- psql`, docker postgres via `docker exec psql -U
  <POSTGRES_USER>`, mysql by socket, redis/mongo listed, SQLite by magic bytes under roots with a 6 s budget),
  `buckets` (Garage admin API v2 with the token of /etc/garage.toml).
- `providers.py`: Cloudflare (`_CF.get/all`, a 10000/9109 error -> `missing_permission` for that section only;
  DNS per zone; `cf_point(host, ip)` creates an A/AAAA, DNS only), Hostinger (`/api/domains/v1/portfolio`,
  `/api/vps/v1/virtual-machines`, `/api/dns/v1/zones/<d>`), RDAP. Bases: MAXXING_CLOUDFLARE_API,
  MAXXING_HOSTINGER_API, MAXXING_RDAP_API.
- `build.py`: probes + providers + rdap + registry -> resources and links (upstream port -> listener -> unit /
  container / repo; host -> domain (longest suffix); DNS A/AAAA content -> server by IP (`dns_elsewhere`); Hostinger
  VPS merged into a registered server by IP; project from `<workspace>/projects/<p>/` paths; registry annotations;
  declared but not found -> `missing`).
- `__init__.py`: `refresh()` (lock, probes + providers in parallel, RDAP once a day for at most 25 domains, `run_checks`
  = GET of each URL without redirects + TLS expiry per host, 16 threads; `check_url` streams the response and closes it
  after the status line and headers (never the body; h11 caps headers at 16 KiB) and a watchdog shuts the socket down
  after `CHECK_TOTAL_S` = 10 s in total; proxy/worker 4xx = alive; backups.json;
  `_alerts` vs the previous snapshot -> feed source `infra`, group per incident, dedupe per cert/domain threshold),
  `mark_stale()` (CLI recipes: the server loop refreshes within a minute), `view()`. MAXXING_INFRA_CHECKS=0 skips
  the network checks (tests).
- `registry.py`: `<workspace>/infra.json` `{servers, resources:{id: {declared, kind, name, project, note, hidden,
  recipe, vault_keys, urls, details}}}` - no secret ever. A server = `{name (in the resource ids, never changes),
  label (shown, renamed at will), host, user, port, key}`; `free_name()` = short host name, made unique.
- `platforms.py`: Vercel (`/v2/teams`, `/v10/projects`, `/v5/domains`, per team), Netlify (`/sites`, `/dns_zones`),
  Supabase Management API (`/v1/projects`, `.../storage/buckets`, `.../functions`), GitHub Pages (`/user/repos`
  has_pages + `/repos/x/pages`, every token of `gitview.tokens()`). Same normalised shape for all
  (`sites|databases|buckets|functions|domains`), sections fail alone; `VERIFIED` (empty) = seen on a real account,
  the others are `beta` in `source_state()`. Written from the official OpenAPI documents; tests use their shapes.
- `dnsinfo.py`: public DNS over DoH JSON (`MAXXING_DOH_API`, default Cloudflare), cache `<state>/infra/dns.json` 6 h,
  80 names a refresh (`build.hosts_to_resolve`: domains + www + custom site hosts); `dns_provider` from NS suffixes,
  `hosted_by` from CNAME suffixes then IP ranges (Cloudflare proxy last). build.py: public A records fill `records`
  when no zone was read, so sites/domains link to our servers (`hosted_by: "server"`) for any registrar.
  Registry `domains: [...]` = domains added by hand (source `added`).
- `mailinfo.py` (Infra -> E-mail, `GET /api/infra/mail`, `maxxing infra mail`): view only, outside the snapshot.
  Mailboxes of `maxxing.mail`; Cloudflare `/zones/{id}/email/routing` (+ `/rules`, `/rules/catch_all` when the list
  has no `all` matcher, only for zones with routing on, 4 zones at once) and `/accounts/{id}/email/routing/addresses`;
  Hostinger `/api/mail/v1/orders` then per order `/mailboxes`, `/aliases`, `/forwarders`, `/catchalls` (`page`,
  `per_page=100`). `routes()` flattens both into address -> destinations, `account` = the E-mail page mailbox it ends
  in. DNS facts per domain (MX, SPF + lookups following include:/redirect= up to 12 queries, DMARC, DKIM on
  `DKIM_SELECTORS`), problems computed at read time. Domains checked: zones with routing on or unreadable,
  Hostinger order domains, E-mail page domains (not the public providers of `mail.KNOWN`). Caches 5 min / 1 h.
- `connect.py`: Harness SSH key `<state>/ssh/infra_ed25519` (made on first need, dir 700). `auto_connect()` (in
  `refresh()`, after the providers): a running Hostinger VPS whose root keys (API `GET .../virtual-machines/<id>/ssh-keys`)
  include one of `~/.ssh/*.pub` or the Harness key, and whose IPs no registered server has, is registered (label
  "VPS Hostinger"); one look per VPS every 6 h (`<state>/infra/autoconnect.json`); no blind key tries (fail2ban).
  `connect_hostinger()` (button Connect): same, else `POST .../ssh-keys` with the Harness key then `ssh true` every
  5 s up to 60 s. `connect_host()`: Harness key, then the SSH defaults; else `need_key` + the line to paste.
- `caddy.py`: path site = `/etc/caddy/maxxing-paths/<name>.caddy` (`redir` + `handle_path` (or `handle` with
  --keep-prefix), CSP sandbox without allow-same-origin + `Access-Control-Allow-Origin *` so module scripts load from
  the opaque origin), imported inside `claude-maxxing.caddy` before `reverse_proxy` (install.sh writes the line since
  2.0.0a59, older installs get it added); host site = `/etc/caddy/sites/<name>.caddy` imported by the Caddyfile.
  `_apply`: write, `caddy validate`, reload, restore every file on failure. Reserved names = UI routes + web/dist
  entries. MAXXING_CADDY_DIR / MAXXING_CADDY_BIN / MAXXING_CADDY_RELOAD.
- `actions.py`: PostgreSQL (apt, localhost check, role refused if it exists, password via stdin, vault
  `DB_<NAME>_URL` not exposed, cron job "Infra: database backups" `30 3 * * *` `maxxing infra db backup`; dumps
  `pg_dump -Fc` + SQLite backup API into /var/backups/maxxing-db, 7 kept, state in `<state>/infra/backups.json`),
  Garage v2.1.0 (static musl binary checked against `GARAGE_SHA256` per architecture before it is installed,
  else `checksum_mismatch` and nothing written; `/etc/garage.toml` 600 with every port on 127.0.0.1, unit `garage.service`,
  single-node layout; bucket + own key, vault `S3_<NAME>_*`, `--public` = path site proxied to the web endpoint with
  `Host: <name>.web.garage.localhost`), `server_add` (probe first).
- API `api/infra.py` (loop: first run 60 s after start, then every minute checks period / stale), CLI `cmd_infra.py`,
  skill `maxxing-infra`. Web: `features/infra/` (InfraPage = route `/infra`, nav `useNav()` when `infra_page`;
  InfraBlock = ```infra in `components/ui/markdown.tsx`, lazy; bus topic `infra`).

## maxxing.hub, maxxing.managed  (owner: organisation) - Accounts

- `hub/incus.py`: the only caller of `incus` (`MAXXING_INCUS_BIN`): `run/ok`, `instances()` (state, memory, disk, cpu
  ns), `exists` (False only on "not found": any other failure raises), `get_config`, `launch`, `set_config`,
  `set_root_size` (False on a pool without quotas), `set_proxy`, `exec_` (stdin text, bytes or a file; stdout to a log
  file), `start` (raises unless already running) / `stop` / `delete`, `snapshot/restore`.
- `hub/__init__.py`: `org()` / `set_org()` / `set_org_claude()` / `set_logo()`; `accounts()`, `create()` (record +
  `pending/<id>.json` with the password, 0600), `provision()` (steps container -> network -> code -> install -> rules
  -> address, each re-runnable, only for `creating` / `error`; status `error` + `step` on any exception, log in
  `logs/<id>.log`; TIMEZONE of the host passed to install.sh only there), `spawn_provision()` (systemd-run unit
  `maxxing-hub-<id>`; `MAXXING_SPAWN=direct` in tests), `resume_creations()` (api/hub.py `startup`: accounts left in
  `creating` are spawned again), `update()` (limits recorded after `apply_limits` succeeded), `apply_limits()`,
  `sync()` / `sync_all()` (`maxxing managed apply` again), `suspend/resume/delete` (delete keeps the record when Incus
  fails), `enter_url()`, `update_account()` / `update_all()` (the account's `claude-maxxing` service stopped, then
  snapshot `before-update`, restore on failure, stop at the first broken account), `status()`
  (processor share from two looks at the cpu counter), `check()`, `setup()` (apt incus + preseed: bridge `incusbr0`,
  btrfs pool file; ufw rules for the bridge). `resolve(org, account)` turns the rules (`all` / `account` / `free`)
  into what one account is told. Writers take `<state>/hub/.lock` (flock): the server, the CLI and a creation unit.
  `_busy(id)` (`hub/locks/<id>.lock`, non-blocking flock, 409 `busy`): one provision / update / delete of an account
  at a time. Ownership: `create()` gives the account a random `tag`, set as `user.harness-account` on its container at
  launch; `provision()` refuses (`container_taken`) and `delete()` leaves alone an `hm-<id>` without it (accounts
  recorded before the tag have none and take their container as before). `setup()` adds the bridge and the default
  profile's `eth0` when a pool exists without a managed network.
- Shared folder of the accounts: `hub.share_dir()` (`<workspace>/shared`), `share_on()`, `share_all()`, `share_status()`; `incus.set_disk(name, device, source, path)` (shift) / `remove_device`; `managed.share_path()` (either side, never raises).
- `managed.py`: `load()` (None on an installation of its own: one stat), `apply(doc)` (forced features into config,
  `public_url`, password, organization keys into the vault with a note - never over a key of the account's own: only
  names in `managed.json` `keys` are replaced or removed -, the Claude secret, the account's own one set aside in the
  secret `managed_own_claude` and put back when the organization's goes, brand files), `release()`,
  `locked()` / `guard(changes)` (raises `ManagedError("managed")`), `org_key(name)`, `public()` (for the UI, no
  secret), `brand()` / `brand_logo()` (an account's, or the Hub's own), `sign_enter(key)` / `check_enter(token)`
  (HMAC-SHA256, 60 s, nonce used once per process).
- Rules are not a security boundary (root inside the container); limits and separation are Incus's.

## maxxing.local_models  (owner: organisation) - Local models

- `local_models.py`: discovery (`discover()`, cached 5 s: Ollama `/api/version|tags|ps` at `MAXXING_OLLAMA_URL` /
  `OLLAMA_HOST` / 127.0.0.1:11434; `/v1/models` on 127.0.0.1 ports of `PROBE_PORTS` (LM Studio 1234, llama.cpp 8080 and
  9931, vLLM 8000, LocalAI 8090; never our own port) and on `local_models_backends`); first server
  wins a duplicate model id; `route(model)` looks again once (fresh) when a model is unknown. Each model has a `kind`
  (`KINDS`: text, vision, embeddings, image, transcript, tts, video): from the capabilities the server reports (LocalAI
  `/v1/models/capabilities`, Ollama `/api/show` per model; first match of `CAP_KIND`), else from its name (`kind_of`);
  `code` from the name (`CODE_WORDS`).
- Keys in `<state>/local_models.json` (0600): `{keys: [{id, name, hash: sha256, hint: last 4, default, created,
  last_used}]}`; values `hm-local-<43 urlsafe>`. The default key's value also goes to the vault (`LOCAL_MODELS_API_KEY`),
  removed with it. `check_key` compares hashes with `hmac.compare_digest`; last use kept in memory, written at most
  once a minute. Every read-modify-write of the file (create, revoke, default key, last use) holds `_lock` and a
  `fcntl.flock` on `<state>/local_models.lock` (the CLI is another process).
- Read only: no install, pull or delete. The page's "Ask a session" buttons open a session draft (`draftUrl` in the
  harness topic, `sessionPrompt()` adds the machine and the scan) and the skill `maxxing-local-models` does the work.
- `harness_models()`: the voice models of Harness as models of the list (server `harness`, source `Harness`):
  `harness/whisper-<size>` for each downloaded Whisper model once faster-whisper is installed (`used` = the dictation
  model chosen with the local engine), `harness/piper` once a Piper voice is installed (`voices`). The gateway runs them
  itself (`harness_transcribe` -> `voice.transcribe_file(model=)`, `harness_speech` -> `tts.synth` + ffmpeg);
  `AUDIO_ALIASES` sends `whisper-1`, `tts-1`... to them when no engine has that name. `uploads.UploadGuard` lets the
  gateway's multipart through (the key is checked before the body is read).
- Gateway: `api/local_models.py` (`/api/local-models/v1/*` public in `bodylimit._public`, cap `GATEWAY_MAX`);
  httpx stream relayed with `StreamingResponse` (`x-accel-buffering: no`), client closed in a background task.
- CLI `cmd_local_models.py`; skill `maxxing-local-models`; web `features/localModels/` (page `/local-models`,
  `?tab=overview|text|vision|search|images|dictation|voice|video|access|engines`, video only once a video model is found, sidebar entry `local_models_feature`, i18n group `local`). Config
  `local_models_feature`, `local_models_backends` (backed up).

## maxxing.mcp  (owner: organisation)
Claude Code owns the data: user scope = `mcpServers` of `.claude.json` (in `CLAUDE_CONFIG_DIR` when Harness has its
own Claude folder, else `~/.claude.json`), local scope = `projects[<abs folder>].mcpServers` (= one topic),
project scope = `<folder>/.mcp.json` (read; remove edits the file). Writes go through the official CLI
(`claude mcp add-json -s user|local`, `remove`) run with the turn environment (`claude_code.claude_env()`) and the topic
folder as cwd; `.claude.json` is edited directly only for what the CLI cannot do (`on_workspace_change`: a renamed
project/topic moves its `projects` keys; removing a server of a deleted folder) and to put back the literal
secrets that `_add_json` leaves out of the `add-json` argument (visible in `ps`): the CLI gets `_redacted(cfg)`, then the
real config is written in place. States: `check()` runs
`claude mcp list` per folder in a thread (`parse_list`: `name: target - ✓|!|✗|⏸ detail`), kept in memory.
OAuth: `login_start` spawns `claude mcp login --no-browser -- NAME` on a pty, reads the authorize URL (OSC 8 links
unwrapped), `login_finish` writes the pasted localhost redirect URL + CR and waits for the exit code; one attempt
per server (a new one replaces it), expired after 15 min by `_gc()` (run by GET /api/mcp, login start / finish and
a reaper thread every 30 s while attempts exist). `_Login.close()` is idempotent and frees the pty fd only after
the CLI is dead and the reader thread has returned (a freed number is reused at once by other components).
Server names never start with `-` and follow `--` on the CLI. `${KEY}` references to vault keys flip them to
`expose` on add. Masking (API and backup): a header / env value is shown only when it is references (with an
optional auth scheme word) or a `PLAIN_HEADERS` header; URL userinfo and query values are masked. `export()` /
`restore()` = `_maxxing/mcp.json` of the memory backup (masked values blanked). Every mapping read from
`.claude.json` / `.mcp.json` goes through `_dict()` (hand-edited files). `.claude.json` rewrites use a unique
0600 temp file + `os.replace`.

## maxxing.engines  (stdlib only, also used by the runner) - Engines
ONE active engine for the whole of Harness (docs/dev/ENGINES.md); a session may choose its own
(`of_session(meta, cfg)`: meta `engine_choice`, else `active(cfg)`):
- `CAPS` / `ORDER`: the capability matrix; `active(cfg)` (config `engine`, unknown / planned = Claude Code), `caps(id)`,
  `usable(id)`, `command(id)` (argv replacing `claude`; tests: `MAXXING_ENGINE_<ID>_CMD`), `runner_caps(id)`,
  `provider_of(model)`, `model_fits(id, model)`, `settings_of(cfg, id)` / `settings_changes(cfg, id, patch)`
  (`{model, small_model, favorites}`), `resolve_model(id, ref, cfg, small=)` (an agent's / cron's / template's model
  for that engine), `thread_key(id, model)` (`<engine>` or `<engine>@<provider>`), `thread_engine(meta)`,
  `unsupported(id, plan=, mode=, agent=, approvals=, sandbox=, tools=(tools_off, policy deny rules), guard=)` (the
  reason a turn is refused, "" = it runs), `driver(id)` (the engine's `contract.Engine`), `quick(prompt, ...)` (internal one-shot calls on the active engine: titles, summaries, Team, commit messages,
  guide, memory review, feedback), `state(id, ...)`. Claude Code has its row and goes through the same functions.
- Session meta: `csid_engine` (thread key of `csid`), `engine_threads` `{key: {csid, fresh, thread_cost, log_at,
  seed?}}` (`Runner._switch_thread`), `thread_log_at` (log offset the current thread has seen: catch-up from
  `runner.history_text`), `catch_up_at` (same, for an engine switched to that has not answered yet; these byte marks
  follow their lines when the log is rewritten: `service._move_log_marks`), `engine_usage`
  `{engine: {tokens, cost}}` (`store.add_usage(..., engine)`, read by `stats._by_engine`, `health.engine_usage`).
- `engines.module(id)`: the engine's module (`maxxing.engines.<id>`); every module has `info(cfg, keys)` (`installed`,
  `pinned`, `needs`), `SETTINGS`, `FORWARDED_ENV` and a `class Driver`; installed engines add `PIN`, `install()`,
  `version()`, `models()` (docs/dev/ENGINES.md 5.3). Outside `engines/`, nothing knows an engine's format.
- `engines.contract` (stdlib only): Harness's own words. Events (`ev`, `tool_use`, `result`, `check`, `TOOL_KINDS`,
  `INPUT_FIELDS`, journal lines with `"v": 2`), `TurnSpec`, `Policy`, `LaunchPlan`, the helper's commands
  (`cmd_start`), `Stream` and the driver interface `Engine` (`launch`, `stream`, `encode_*`, `quick`, `enforces`,
  `start_failure`...), `ENFORCE_KEYS`. Docs/dev/ENGINES.md 2.
- `engines.rules`: tool rules in Harness's words (`shell(git push:*)`, `edit(/srv/**)`, `mcp(server)`):
  `parse(rule)` -> `(kind, arg, native)` (a native rule such as `Bash(npm test:*)` counts by the kind of its tool),
  builders `read` / `edit`...
- `engines.claude_code`: Claude Code's driver, translating in the runner's process (`Driver`, `translate`,
  `legacy_events` for journals written before the contract, `policy_settings(policy)` = a Policy as `--settings`,
  `claude_bin()`, `claude_env()`, `account_env()`, `TUNING_ENV`), with `claude_costfix` (cost repair of old journals)
  and `claude_tokenreport` (tokens of Claude's transcripts).
- `engines.helper`: the shared half of the engines driven by a helper program (docs/dev/ENGINES.md 5.2-5.4): the
  driver base `HelperEngine`, `main(argv, module)` (start command, message loop, `init` / `result` events, the thread
  map `Threads` in `<state>/engines/<id>/threads.json`, the markers `harness: thread lost` / `harness: thread exists`
  on stderr, Stop), `Turn` (the engine's process through `sandbox.popen`, its own group, `interrupt()` = the stop
  signal to the engine itself - found inside bubblewrap -, its group killed after `GRACE_S`, `spend(cost)` = the
  turn's cost and an agent's `spec.budget_usd`), `stderr_error`, `imported_files`, `translate(raw)` /
  `servers_of(run)` (MCP servers), `npm_install`, `version_of`.
- `engines.opencode` / `engines.codex`: the helper programs and drivers (`main(argv)`, `Turn`, `setup`, `install()`,
  `version()`, `binary()` - `MAXXING_OPENCODE_BIN` / `MAXXING_CODEX_BIN` in tests -, `models()`, `PIN`);
  `opencode.thread_alive`; `codex.signed_in()`, `codex.login_device(timeout)` / `login_cancel(proc)` /
  `login_error(output, rc, timed_out)` (ChatGPT device sign-in, `CODEX_HOME` under `<state>/engines/codex`),
  `codex.Rollout` (tokens, model, context window read from Codex's rollout file), `codex.prices()` /
  `cost_of(model, usage)` (cost estimated at OpenRouter's list prices); `API_DOMAINS` of each (reachable from a walled
  sandbox).
- `engines.sandbox`: Harness's own sandbox for `sandbox: "harness"` engines: `walls_of(spec, protect)` (the walls of
  the turn's `Policy` + forbidden tools), `tool_walls` / `unenforceable`, `prepare(spec, protect)` (-> `(Box, error)`),
  `popen(argv, box, own, api, **kw)` (bubblewrap, CONNECT proxy `Proxy` + socat when the sites are limited, the
  `CliRelay` of `maxxing` and local MCP servers), `host_allowed`, `available()`.
- `engines.skills`: `catalogue(cwd)` / `found(cwd)` (Claude Code's skills folder + `.claude/skills` from the workspace
  down to the folder) for the engines' instructions.
- `engines.mcp_bridge`: `servers(spec, cwd, engine)` (Harness's servers + those of Settings -> MCP when not strict,
  `${VAR}` expanded, Claude Code's OAuth tokens passed while valid), `marks()` (`<state>/engines/mcp-auth.json`:
  servers to reconnect per engine, read by `mcp.servers` -> `engine_auth`), `note(stale, label)`.

## maxxing.providers  (stdlib only) - Providers
`PROVIDERS` (data: subscriptions and key providers, the engines that use them, their compatible URLs, quota, catalogue),
`get(id)`, `chosen_key(cfg, id)` (config `providers.<id>.key` = a vault entry name), `key_value`, `connected`,
`for_engine(engine)`, `engine_env(cfg, engine, model)` (the env a turn or a one-shot call adds: selected keys under
`env`, Claude Code on OpenRouter's Anthropic API), `cli_model(engine, model)`, `missing_for(cfg, engine, model)`,
`openrouter_usage(key)`, `catalog(id)`.

## maxxing.devices  (owner: organisation) - Devices
The person's computers and phones running Harness Link (API.md "Devices", user doc 34, protocol `link/PROTOCOL.md`
v2). Off unless `devices_feature`. Modules:
- `store`: `<state>/devices/devices.json` (0600, `_lock` around every read-modify-write): `devices` (token kept as
  sha256, `confirmed`, `mode`, `scope`), `invites` (code hash, 15 min, `used` after one pairing; kept a day so an old
  code answers `expired`). A device not confirmed within `CANDIDATE_TTL` (15 min) is dropped by the next read.
  `actions.jsonl` (500 lines, typed text replaced by its length).
- `dist`: `available()`, `app_file(target)` (`MAXXING_LINK_BIN_DIR`, else the cache `bin/<version>-<name>`, else the
  release of `maxxing/link.json`, sha256 checked), `personalised()` (desktop: trailer `<json {server, code}><uint32 BE
  len>HMLINK01`; APK: none), `install_script(sh|ps1)`, `link_page()` (the phone's HTML page, no script, own CSP).
- `hub`: one `Conn` per online device (`serve()` = the websocket loop; a second connection of the same device replaces
  the first). `request()` sends `{t, id}` and waits for `ok` / `err` (`DeviceError(code)`; `Offline`; timeouts per
  kind). `human` = who holds a device in the live view (Claude's input refused meanwhile); `claude_acted()` marks
  Claude's use (`used_by`: the session line) and sends `state {busy, by}` when it changes; `_tick` (3 s) clears
  "Claude is using it" after `CLAUDE_BUSY_S` and unpairs a connected device removed from elsewhere (the CLI).
  `watch()` / `unwatch()`: the live pictures (`_pictures`, ~3/s, only while someone watches).
  `open_tcp(device, ip, port)` -> `relay.Stream` (a browser exit; `Conn.streams`, binary frames handled by `_on_bytes`,
  all ended by `_gone`); `public()` adds `relay {open, at}`.
- `relay`: a device as an exit of the Harness Browser. `Socks` = a loopback SOCKS5 (user = device id, password =
  `token`, made at start, never stored) started on the server's loop at first use (`ensure_sync()` from a thread,
  again on a new loop); CONNECT to an IPv4/IPv6 address only, `public_ip()` + port 25 refused before the device (which
  checks again: `link/relay.go`, `Relay.kt`), whole handshake under `HANDSHAKE_TIMEOUT`; `open_tcp` also refuses a
  device not accepted or paused, and any address of `Hub.seen[device]` (`saw()`: the websockets' public addresses and
  the egress learned by `learn_egress` through the device, `/cdn-cgi/trace` of `EGRESS_PROBES`, once per `Conn`
  before its first connection, retried after `EGRESS_RETRY` when nothing was learned; `same_network`: IPv4 exact,
  IPv6 /56); `open_raw` is the open without those checks; a failed / timed-out open sends `end` (`_end_quietly`). `Stream`: frames `>BI` op/c + bytes, `CHUNK` 32 KB; flow
  control by acks (`OP_ACK`, `ack(c, n)`): `write` waits while `WINDOW` 1 MB / `WINDOW_FRAMES` 128 are unacked
  (`ACK_WAIT` 300 s -> ConnectionError), `consumed(n)` acks each device frame after the proxy's `drain`; `PENDING_MAX` 16 MB
  unread from the device = cut (a device ignoring the window). `close()` also ends the reader. `browser/exits.py` type `device`: `device_down(e)` (feature off, removed, not
  accepted, offline, no `relay` cap, paused) -> `ExitDown`, else `Upstream(socks5, 127.0.0.1, port, id, token)`;
  never cached (`UPSTREAM_KEEP`), its state changes at once.
- `tools`: `TOOLS` (MCP specs) and `call(turn, sid, name, args, alive)`: the device is looked up among
  `devices.visible(turn.path)` on every call (access changes apply at once); `view` mode allows `VIEW_TOOLS` only;
  coordinates are in the space of the last picture Claude got (`hub.shots`, else the screen scaled to 1280 wide) and
  sent with `sw`/`sh`; an action answers with a new picture after `SETTLE_S`.
- `asks`: `ask_human` held in memory: the tool call (`POST /api/devices/mcp/<sid>`) waits on a future until the person
  hands back (`decide_device` from the live view, `decide` from a card or the feed button `devask:<id>`), `ASK_WAIT_S`
  (600 s) or the turn is gone (`alive()`: the HTTP client still there and `turns.turn_alive`). Feed event + a line in
  an agent's thread.
- `turns`: `<state>/devices/turns/<sid>.json` {owner, path, token} + `.mcp.json` (`mcp_config`, called by
  `runner.devices_config`; removed by `runner.devices_done`, stale ones by `clear_turns` at startup).
Visibility (`devices.visible(path)`): confirmed, `in_scope` (`*`, `project:<name>`, `agent:<path>`) and, for an agent
folder, `agent_allows` (in its agent.json `devices`; a free agent also when the scope names it). `devices` is in
`agents.SECURITY_FIELDS`: the manager asks to add one, removing one applies at once. `agent_guard.check_cli` refuses
`maxxing devices add|confirm|remove|rename|access|mode|enable|disable` in an agent turn.
Security boundaries: the app runs nothing but the protocol's commands (no shell, no files, no URL). A pairing code
alone gives nothing (the user accepts the device); wrong codes are throttled per client (`api/devices._fails`).

## maxxing.browser  (owner: organisation) - Harness Browser
Chromium on this server for the user, their sessions and their agents (API.md "Harness Browser", user doc 33). Off
unless `browser_feature`. Settings: `config.json -> browser` = the globals (`browser.DEFAULTS`), `profiles: [...]`,
`exits: [...]` (`clean_settings`: complete and valid, `strict=True` on every save; settings of before the profiles
become `main`; a profile's old `web` / `sites` are dropped: a profile has no site list). One profile per project (`project` field, unique;
`project_profile(project)`, `ensure_project_profile(project)` under `_plock`: made from `main`'s exit /
on_exit_down, named after the project; `ensure_projects_with_agents()` from `GET /api/browser`; `project_gone(p)`;
`delete_profile` refuses a project's while its folder exists). Who may use it: `{enabled?}` in a project's / topic's
`.maxxing.json` (`workspace.folder_browser` / `set_folder_browser`) and `{enabled?, profile?}` in agent.json
`browser`; `browser.resolve(path, s, create=False)` = `{enabled, profile, project, from}`: `enabled` walks
`chain(path)` (nearest wins, an agent's stops at the agent; nothing set = `SESSIONS_DEFAULT` (true) for a project /
topic, false for an agent); `profile` = the agent's own choice when it exists, else
the project's ("" while not made; `create` makes it). `active_for(path)` = (owner, profile, settings) when turns
there get the tools (makes the project's profile). `agent_profile(path, block, s)` = an agent's profile from its block
already read (`navs.agents_on(s)`: Settings -> Browser reads each agent once).
Sites: any public site for every turn and the person, except a sandboxed agent's run (its owner's conversation is not
sandboxed): `agent_sites(owner)` = its `domains` (`rules.clean_site`; `[]` = nothing, an unreadable agent too; None =
any public site), read once when the turn starts (runner `browser_config` -> `turns/<sid>.json` `sites`,
`turns.sites_of`, `Turn.sites`), checked on a tool's `url` (`Pool.call`), on every DevTools command that opens a page
(the `/cdp` relay of its turn) and after each tool call (`Pool._keep_to`: a tab of its navigator outside them goes
back to `about:blank`, Claude is told). A page refused for the list only (`rules.off_domains`) -> `domains.blocked`:
a feed event (ref `browsersite:<agent>|<host>`, button `add` -> `domains.add`, once a day per agent and host). Never opened by
anyone (`rules.page_refusal` without a list, the proxy, the Chromium policy): this server, local networks, raw IPs,
`file:`, the browser's own pages.
Modules:
- `__init__` settings, profiles, owners, folders; `migrate()` (server start and every profile start): the one
  browser's folder `profiles/harness` -> `profiles/main`, `tabs.json` -> `tabs/main.json` (only when the new one is
  missing).
- `exits` exits and their runtimes: `Runtime` (in memory: `state[eid] = {ok, since, error, latency_ms, at}`, last
  `tests`, the upstream kept 20 s), a watcher (every 30 s: the exits of running profiles and of waiting turns, TCP to
  1.1.1.1:443 through the exit); `Tailscale` = our own `tailscaled --tun=userspace-networking
  --socks5-server=127.0.0.1:<port>` with state and socket in `<state>/browser/exits/<eid>/`, `tailscale up
  --hostname=harness-browser --accept-dns=false --accept-routes=false --shields-up` (+ `--login-server`, the vault's
  auth key, `--exit-node=<node> --exit-node-allow-lan-access=false`); `WireGuard` = `wireproxy` with the vault's config
  + a `[Socks5]` on the loopback. Both in a unit `maxxing-bx-<install>-<eid>` (MemoryMax 256M, Restart=on-failure),
  started when needed, kept while the server runs; binaries pinned (`TAILSCALE_VERSION`, `WIREPROXY_VERSION`, sha256
  per arch) in `<state>/tools/`, else the system's. `test()` = ip-api.com (HTTP) through the exit + 2 MB from
  speed.cloudflare.com (TLS).
- `proxy` the only way out of a profile's unit: HTTP proxy on `run/<pid>/proxy.sock`; resolves every host here,
  refuses it unless all its addresses are public, connects to the checked IP, directly or through
  `exits.open_via(upstream, ip, port)` (SOCKS5 / HTTP CONNECT by IP: a name is never resolved behind the exit).
  Exit down: a 502 page, the exit marked down; direct only when the profile says `on_exit_down: vps`.
- `pool` one `Browser` per running profile (`max_active_profiles`; `_make_room` stops the one unused the longest, none
  free -> `409 too_many_profiles`); per turn a `Turn` with its own chrome-devtools-mcp (`cdm.Child`, stopped after
  300 s idle or with the turn); `call()` = turn file -> folder still on -> tool known -> page allowed -> `exit_ready`
  (exit seen up < 30 s ago, else checked every 10 s up to `exit_wait_s`, then `exits.wait_down` and an error result) ->
  start -> call (`upload_file`: `claude_file` copies a file of the turn's topic / project into `run/<pid>/uploads/`
  with `stage`, the path given to Chromium is `/mxrun/uploads/...`; `rules.check_command` lets
  `DOM.setFileInputFiles` through only for those). `thumb(pid, nav)` = a picture for the agent's card. `control[nav]` = the person's hand per navigator; `navigators()`
  the list of Settings -> Browser; `move_nav` / `drop_nav` (the person's navigator changes profile / a session's is closed). `_tidy` every 15 s: dead / off / deleted /
  idle -> stop; tabs to sleep; CPU level.
- `unit` the profile's unit `maxxing-br-<install>-<pid>` (user `maxxing-browser`, PrivateNetwork + socat to the
  proxy socket, MemoryMax 1536M, in `maxxing-turns.slice` when CPU priorities are on); `set_level(pid, live|background)`
  -> `cpu.set_level` (live while someone watches it or Claude acted in the last 15 s). Chromium gets `--lang` /
  `--accept-lang` from the interface's language and `TZ` from the Harness time zone (`unit.locale`, `unit.timezone`).
  Stop (`unit.stop(slug, proc, run)`, `stop_all_units`): `unit.close` asks Chromium to quit first (`Browser.close`,
  `own=True`: refused to clients by rules.json) so its network process writes the in-memory cookies; then
  `systemctl stop` (`KillMode=mixed`: Chromium alone is signalled, Xvfb / x11vnc / socat once it is gone).
- `navs` the navigators: `me` (the person's one, `navigators.json`: its profile; older `me-<n>` ignored),
  `agent:<path>` (lasting), `session:<sid>` (temporary: `pool._close_sessions` in `tidy` closes its tabs once no turn,
  person or viewer used them for `idle_min`; `replays.sessions(pid)` = the journal lines of those, from actions with a
  `nav`); `of_turn(sid, owner)` (an agent's runs share its navigator), `profile_of(nav)`, `label(nav)`,
  `on_profile_deleted` (the person's navigators on it go back to `main`). A tab's `nav` (tabs.py) comes from its opener,
  else the claim of whoever asked for it (`claim` / `assign`), else `me`. One window per navigator: its first tab
  is `Target.createTarget {newWindow}`, the next ones `window.open(url, '_blank', 'noopener')` from a page of that
  window (an isolated world, user gesture; not from an error page or one with a dialog), else a new window
  (`Watcher.open_tab`); `pool.create` makes them one at a time per profile (`create_lock`).
- `live` `Watcher`: one DevTools connection per profile; one `Screen` per navigator watched (its tab shown, viewers,
  screencast, quality). A tab shown is `Target.activateTarget`-ed (a hidden one paints nothing). A frame is
  acknowledged to Chromium at once while every viewer of that navigator has fewer than `INFLIGHT` (3) on their way,
  else when one is confirmed (`delivered`, from the WS `{"t":"got"}` sent on arrival; a frame replaced before it was
  sent counts back as `secs < 0`); quality `auto` moves 30..70 by 10 (every `ADAPT_EVERY` s at most) with the
  queueing of the slowest viewer (its trip minus its fastest trip: a far but flowing connection keeps its quality);
  frames never larger than the viewer. It also intercepts the page's file chooser (`chooser`, files from
  `POST /files` -> `give_files`) and its dialogs (`dialog`, answered with `{"t":"dialog"}`), copies the selection
  (`{"t":"copy"}`), and turns what is typed in the address bar into an address or a search (`rules.address`).
- `vnc` the browser's screen (no setting): `browser.display()` = "vnc" when `unit.vnc_available()` (Xvfb, x11vnc,
  noVNC; installed by `unit.setup` -> `setup_vnc`, a failure there is logged and leaves "stream" = headless + live
  view, Settings -> Browser `ScreenSetup` offers Install; after a setup `api._apply_display` stops the running
  profiles nobody uses so they start with their window). vnc: `unit.start(display="vnc")` -> `MX_VNC=1`, host.sh starts Xvfb
  (`unit.VNC_SCREEN`) and x11vnc on `run/<pid>/vnc.sock` in the same unit, Chromium without `--headless`.
  `vnc.Layout` (`Watcher.vnc`): the windows of the navigator watched at (0, 0), the others at left = screen width
  (`Browser.setWindowBounds`; a window there still paints); `Watcher.watched()` / `shown()` count its viewers.
  Routes (api/browser.py): `GET /vnc/{pid}?nav=` (the link, `vnc.link`, given to the turn as `MAXXING_BROWSER_VNC` ->
  `browser_mcp.instructions()`), `GET /novnc/{file}` (`unit.novnc_dir()`, pinned tarball), `WS /vnc/{pid}/ws`
  (cookie + same origin + a one-use token of `POST /live-token`, as the live view; `open_for_person`, `Layout.join`, `vnc.relay`; a key / click = `pool.input`).
  Signed in, `GET /vnc/{pid}` redirects to the app (`/settings/browser?live=1|session=|nav=`): `VncView.tsx` draws the
  screen itself (noVNC `core/rfb.js` imported from `/api/browser/novnc/`, no iframe) with the bars of the live view,
  fed by `GET /profiles/{pid}/vnc-state` (public state, `me` = the person has the hand, pending asks of the navigator;
  it attaches the front page so its file chooser is intercepted) and `POST /profiles/{pid}/vnc-do` (release | done |
  skip | chooser | text = `Input.insertText` | copy = `COPY_JS`). Paste: short ASCII is typed as keysyms, the rest goes
  through `text` (x11vnc's clipboard loses non-ASCII and is deaf after a cold start). Policy: `URLAllowlist` lets
  `chrome://omnibox-popup.top-chrome` through (the suggestions under the address bar); `DefaultSearchProvider*` =
  the `search` setting (`rules.policy(downloads, search)`, written at the profile's start).
  Tiles: the Xvfb screen is `unit.VNC_TILES` x `VNC_SCREEN` wide, one x11vnc `-clip` per tile (host.sh: vnc.sock,
  vnc1.sock...; `MX_TILES` unset = one). `Layout.join` gives a tile (its own, a free one, an unwatched one, else the
  oldest: its viewers' relays end through `Layout.kicks`, `vnc-state.evicted`). Size (always, no choice): the view sends its place as `vnc-do` `size` ->
  `Layout.resize` (window bounds inside the tile, never wider than 1440: a scaled capture would bring the corner bug
  back); the view crops the tile's picture to `vnc-state.win`.
- `human` the human-like driving (human.py), asked per call: `human: true` on click / hover / drag / fill /
  fill_form (`cdm.HUMAN_TOOLS`, `cdm.HUMAN_ARG` added to their schemas; stripped before the child). No setting.
  pool.call: click / hover / drag -> `Pool._human` (box of the uid by evaluate_script, wheel
  until in sight, `human.Hand` = `Input.dispatchMouseEvent` on the watcher's session; None = the tools child does
  it: frame, covered, no size), fill / fill_form typed by keys unless mode "fast", `Typist(human=True)`.
  Sign-in windows: a popup a page opens is a page of its navigator (its opener). A window Chromium opens by itself
  (the Google sign-in of a FedCM "Continue with Google" button) names no opener: `tabs.resolve` gives it to the tab
  Claude acted on in the last `pool.POPUP_S` seconds (`Browser._recent`), else to the person. The account chooser of
  FedCM itself is drawn by Chromium in its window: Claude's tools do not see it.
  `unit._online`: PrivateNetwork leaves the loopback alone and Chromium then says `navigator.onLine` false (sites
  answer "You are offline"); an unused dummy interface `mx0` with an address, added from the server, makes it true.
  Links to applications (`tiktok://`, `mailto:`...): a real window answered them with "Open xdg-open?", a window of
  Chromium itself that no tool sees or closes and that takes every click and key of the page. Two layers refuse them:
  the watcher runs `rules.APP_LINK_GUARD` in every page (own world, `navigate` event cancelled: the page stays as it
  is), and the policy refuses what is not the web (`URLBlocklist` `*`, `URLAllowlist` `rules.WEB_SCHEMES`) - alone, it
  would replace a tab that opens such a link with "This page is blocked".
- `tabs` the tabs of a profile, `rules` (pages never opened, a list of sites, Chromium policy, `rules.json` DevTools command rules), `relay`
  (DevTools between a client and `cdp.sock`, filtered), `view` (what a turn's tools see: only the tabs and pages of their navigator - other navigators' events dropped,
  auto-attached foreign tabs detached at once, `Target.getTargets` filtered, commands naming a foreign target refused,
  `Target.createTarget` made by the server in their navigator), `cdm`
  (chrome-devtools-mcp, trimmed tool list), `asks` (`ask_human` requests: feed `human:<id>`), `replays` (journal),
  `turns` (turn files, written by the runner).
State under `<state>/browser/`: `profiles/<pid>/` (Chromium user data), `run/<pid>/` (proxy.sock, cdp.sock, policy.json),
`tabs/<pid>.json`, `actions/<pid>.jsonl` (500 newest), `asks/<id>.json`, `turns/<sid>.json` + `<sid>.mcp.json`
(0600, removed with the turn), `exit-tests.json` (the last test of each exit and of `direct`, kept through a restart; a quick test keeps the speed of the last full one), `exits/<eid>/` (0700: port, tailscaled state + socket, wireproxy.conf 0600, authkey
0600), `waiting.json` = `[{session, owner, exit, profile, at, resume}]` (50 newest; turns stopped by a down exit:
`browser_exit` of the session in the sessions list, cleared when the exit is back - `resume` ones get a message
"[Harness Maxxing] The browser's exit is back online..." through `service.send_message`, source `browser`). Vault:
`BROWSER_EXIT_<ID>` (proxy password, WireGuard config or Tailscale auth key; `expose: false`). Feed: a down exit posts
"Browser exit offline" (source `health`, ref `browserexit:<eid>`, actions `retry` = check now, `resume` = every
waiting turn of that exit goes on; `feed.HANDLERS["browserexit"] = browser.exits`), resolved "Back online".
Startup (`api.browser.startup`): stop units of a previous run, clear turn files, `migrate()`, pool + exits watchers.

## maxxing.customs  (owner: core)
- Customizations = local commits on top of `origin/<branch>` in `config.CODE` (subject `custom: <title>`, trailers
  `Custom-Id`, `Why`, `Saved`). Git is the source of truth; `export()` rewrites `<workspace>/CUSTOMIZATIONS.md` +
  `customizations/NNNN-*.patch` (format-patch, in the backup ALWAYS list).
- `list_customs()`, `save(title, why, files)` (refuses `web/`), `drop(id)`, `restore(dir)` (`git am -3`, idempotent by
  Custom-Id), `dirty_files()`, `summary()`, `ensure_identity()` (local git user for commits/rebases).
- Pending update state: `<state>/update/pending.json` `{at, reason: conflict|health|dependencies, from, target,
  target_version, customs, conflicts}`; `refs/maxxing/pre-update` = code before the last update (rollback point).
- `cmd_core.cmd_update`: read the rollback point (HEAD + current branch, before any `--branch` checkout) -> fetch ->
  stash web/ edits -> auto-save dirty edits -> ff (no customs) or `git rebase origin/<branch>` ->
  conflict: abort + `_back_to(old)` + pending, exit 3 -> `_update_finish`: uv sync (fail: rollback, exit 4), init,
  export, restart + `_healthy(version)` (fail: rollback + restart, exit 4). `_back_to(old)` = checkout the start
  branch, `reset --hard old`, pop the web/ stash. `--resume` runs `_update_finish` from pending.from; `--rollback`
  resets to `refs/maxxing/pre-update` and refuses (exit 1, nothing changed) while the code directory has uncommitted
  changes. The branch that ran at that point is kept in `<state>/update/pre-update-branch.json` `{commit, branch}`
  (`""` = detached HEAD): `_back_to`, `--resume` and `--rollback` check it out (or detach) before the reset, so
  the branch an update switched to (or main, from a detached test checkout) is never rewritten.
  When that checkout fails (the branch is in another worktree), `_back_to` returns None: no reset, no restart,
  FAIL + `_notify`, pending gets `rollback_failed: true` (exit 4 stays; the branch-switch and conflict paths exit 1).

## maxxing.smartupdate  (owner: core)
- `preflight(branch=None, fetch=True) -> Preflight`: `git worktree add --detach <state>/update/mx-preflight-*/code
  <target>`, then `cherry-pick --no-commit` of each customization: conflict / empty (= included) / applied (+ overlap
  with `git diff base..target` = review). Never touches the install; cached in `update/preflight.json` keyed by
  [HEAD, target, dirty files]. Extensions vs the target's `EXT_API_MIN..EXT_API` (read with `git show`); upgrade
  notes of the target that ask something (first paragraph not "Nothing to do").
- `verify() -> report` (`update/report.json`): `extensions.scan()`, `widget_card(force)`, `node --check page.js` when
  node exists, each customization's `check` (shell, cwd workspace, `MAXXING_CODE`, 60 s).
- `mark_updated(from, to, smart)` (end of `maxxing update`) -> `update/after.json`; `after_update()` runs once at
  server start (api/system.startup, after `MAXXING_AFTER_UPDATE_DELAY` s): verify, feed alert if broken, and for
  `smart` the upgrade-notes session (config `update_auto_notes`, default true).
- `assist_prompt / start_assist`, `fix_prompt`: the Harness sessions ("Answer me in French." when the UI is fr).
- `maxxing update` sets edits under `web/dist` aside (`git stash push -u -- web/dist`) instead of failing; edits of
  the web sources are saved like any other change. When a customization changes the web sources, the preflight
  builds them in its worktree (`webbuild.build(code=wt, share_from=<code>/web)`, borrows `node_modules` when the
  lockfiles match, `tsc -b --force`) -> `ui_build`; a failure = verdict "adapt".

## maxxing.webbuild  (owner: core)
Customized web UI. `is_web_source(path)` = under `web/`, not `web/dist/` nor `web/node_modules/`. `source_key(code)` =
sha256 of the web sources on disk (`git ls-files -co --exclude-standard`). `build(code, out, share_from, progress)`:
`npm ci` when `node_modules/.maxxing-lock` != sha256(package-lock.json), `tsc -b`, `vite build --outDir <tmp>
--emptyOutDir`, stamp `.maxxing-build.json` {key, commit, built_at}; default out = `<state>/web-dist` swapped in,
the previous kept as `web-dist.prev` (flock `<state>/web-build.lock`). `active_dist()` (5 s cache, used by
`app._mount_spa` per request and `caddy.reserved`) = `MAXXING_WEB_DIST` when set, else the local build whose stamp
key equals `source_key()`, else the shipped `web/dist`. `customized_files()` = web sources of `list_customs()` +
dirty ones. `maxxing update` (`_rebuild_web_ui`, after the customizations are replayed and before the restart)
builds when there are any; a failure is a warning, never a rollback. `customs.web_leftovers()` = stashes "edits of
the web UI" + customizations touching `web/dist` (the edits made before 2.0.0a132).
- Customization checks: commit trailer `Check:` (save `--check`), overridden by `<workspace>/customizations/checks.json`
  (`maxxing custom check`).

## maxxing.license  (owner: core)
`API`, `USER_AGENT`, `read_answer()`, `disk_version()` (used by `register.py`, `feedback.py`) and `status()`
(`enabled`, `moved_to_git`, `move_error`, `move_tried_at` only). The optional key of a company is gone (no
activation, no `maxxing license` command, no `/api/settings/license`); what an older version stored
(`license_key`, `license_seat`, the details in config.json "license") is never shown and is dropped by
`forget_old_key()` at every start (`api/system._after_update`; the archive token stays until the move).
Installs from before 2.0.0a87 (`enabled()` = `license_token` in secrets.json) run the code of a signed archive
imported by their old code as a commit on `refs/remotes/origin/<branch>`. `move_to_git()` makes them a clone of
`GIT_URL` on `stable` (the `stable` commit with the same tree, else the same `__version__`; customizations
rebased; `license_token`, `license_key`, `license_seat` dropped). Triggers: `api/system._after_update` at every start (after
`MAXXING_MOVE_QUIET_S`, never while `maxxing-update` runs), the hourly loop (`move_due`, every 6 h after a
failure) and `cmd_update` (saves uncommitted non-`web/` changes first, then stops with the reason if the move
fails). Until then `_fetch` / `check_update` / `_refresh_remote` fetch nothing. Downloading and verifying archives
is gone (2.0.0a93): the old code that still runs on those servers does it.

## CLI
`maxxing.cli.register(name, help, configure(parser), handler(args) -> int)`, called from
`maxxing/cmd_core.py` (init, doctor, update, status, harden, uninstall), `cmd_cron.py` (cron run/sync/list),
`cmd_backup.py` (backup run/restore/status), `cmd_telegram.py` (telegram status/test),
`cmd_sessions.py` (sessions compact-logs), `cmd_memory.py` (memory), `cmd_import.py` (import), `cmd_video.py` (video new/status), `cmd_voice.py` (voice status/set/download/transcribe),
`cmd_custom.py` (custom status/save/drop/export/restore),
`cmd_webhooks.py` (webhooks list/show/add/edit/test/calls/replay/data/run...), `cmd_agents.py` (agents list/run/send/on/off: `<agent>` = full path, `p/t/a` or a unique slug; `send` reads the sender
and hop count from `MAXXING_AGENT` / `MAXXING_AGENT_DEPTH` and frames the text as data; exit 1 = not started).
Startup speed: `configure(parser)` runs only for the command being run (the first non-option argument),
and the `cmd_*` modules import their domain module (crons, feed, license, urllib...) inside the handler,
never FastAPI (`maxxing.security` / `maxxing.app`): `maxxing --help` ~85 ms. Keep new commands that way.
cmd_core also exposes `copy_templates(ws)` (renders `{{CODE_DIR}}`/`{{WORKSPACE}}`/`{{STATE_DIR}}`/`{{VERSION}}`, seeds each
default project/topic once - install.json `seeded`), `install_skills()` (copies `skills/*` to `<claude_dir>/skills`
and renders the same placeholders in their `.md`/`.json`/`.txt` files, so shipped skills never hard-code
`/opt/claude-maxxing`, `/root/maxxing` or `/var/lib/claude-maxxing`; `skills_status()` compares with the rendered
text), `default_jobs()` / `ensure_default_crons()` (install.json
`default_crons`), `check_update(branch) -> {ok, current, latest, behind, available, changelog}` (no change to the
code; `update_source()` = "license" | "git" (clone with an `origin` remote) | None - None: `{ok: true, git: false,
message: "no license, no remote"}`, `update --check` exits 0 with "updates unavailable (no license, no remote)", and
`default_jobs()` creates "Check for updates" disabled). "Memory compaction" is created disabled; its id goes into
install.json `enable_after_onboarding`; `enable_pending_jobs()` (called by POST /api/onboarding/complete when
`claude_auth.status().ok`) enables each listed job still disabled and never edited (`created == updated`), then
clears the list - jobs of existing installs are never touched (their key is already in `default_crons`), `notify_update(info)` (gateway.notify_cron), `version_key(v)`, `upgrade_notes(old, new)` (docs/upgrade).

## Service sandboxing (`maxxing harden`)
- `cmd_core.HARDENING` = drop-in `/etc/systemd/system/claude-maxxing.service.d/10-hardening.conf`
  (`hardening_path()` derives it from `UNIT_PATH`); install.sh writes the byte-identical text (a test checks it).
  Options: NoNewPrivileges, ProtectKernelTunables/Modules/Logs, ProtectControlGroups, RestrictSUIDSGID,
  RestrictRealtime, LockPersonality, SystemCallArchitectures=native, TasksMax=2048.
- Deliberately absent: ProtectSystem/ProtectHome/PrivateTmp (workspace, /etc/caddy and shared /tmp writes),
  RestrictNamespaces (Claude Code sandbox), MemoryDenyWriteExecute (Node JIT), UMask=0077 (files written for
  Caddy or other web servers must stay readable). Turns, updates and restarts go through `systemd-run`: PID 1
  creates those units outside this sandbox.
- `maxxing harden`: write -> daemon-reload -> restart -> `_healthy(version)`; on failure the previous drop-in
  (or none) is restored, reloaded and restarted (exit 1). `--undo` removes it. Doctor check `hardening`
  (INFO when missing or different, OK when identical). `maxxing uninstall` removes the drop-in.
- `systemd-analyze security --offline=true` on the generated unit: 9.4 UNSAFE without, 7.8 EXPOSED with
  (the rest is the root user and its capabilities, which the product needs).

## Signed updates (`update_verify_signature`)
- `server/maxxing/release-signers`: the publishers' SSH keys (git allowed-signers format, `namespaces="git"`). The
  cloud's `publish.py` signs the tag `v<version>` with the publisher's own key before `stable` moves.
- Config `update_verify_signature`: `"stable"` (default: both publishers' keys are in `release-signers`); `false` = off; `"stable"` =
  checked when the branch followed is `stable`; `true` = every branch. `cmd_core.signature_mode(branch)` -> `auto` / `on` / `off`.
- `cmd_update`, right after the fetch and before anything changes (auto-save of dirty files, pre-update ref,
  merge/rebase): fetch of `refs/tags/v*`, then `verify_target(origin/<branch>)` = `git verify-commit <sha>`, else
  `git verify-tag` of each `git tag --points-at <sha>`, first with the installed `release-signers` (the trust anchor
  is the version already running, never the one being installed), then with the keys git knows on the server (gpg
  keyring, `gpg.ssh.allowedSignersFile`). Failure -> FAIL line, `_notify`, exit 1. Skipped when already up to date
  and on licensed installs. `auto` on a server that cannot check (`signature_unavailable()`: git < 2.34, no
  ssh-keygen) warns and goes on; `on` stops. `--resume` / `--rollback` do not re-check.
- Doctor `update_signature`: OK / WARN when checked, silent when off (a line in Settings -> Security).
- A key is added or removed by a version signed with a key already listed. What it does not cover: a new install
  (install.sh clones without a trust anchor), the branches `beta` and `main`, a downgrade to an older signed version.

## External components (deps.toml, deps.py)
- `server/maxxing/deps.toml` is the one list of what Harness Maxxing installs besides apt packages: version, URL
  template, sha256 per machine (`x86_64`, `aarch64`), path, links in `/usr/local/bin`, what `remove` deletes, update
  policy (`auto` = moved by every `maxxing update`; `self` = Claude Code; `apt`; `manual` = Garage, whose pins stay in
  `infra/actions.py`), the OSV package for `deps check`, lockfiles. Both `deps.py` (tomllib) and install.sh (`dep`, a
  regex reader: keep the syntax to `[name]`, `k = "s"`, `k = ["a"]`, one-line `k = { a = "b" }`) read it;
  `tests/test_install_reliability.py` checks they agree.
- Every download: `fetch_verified` (install.sh, bash) / `deps.fetch_verified` (server) = HTTPS, into a private work
  folder (`$WORK`, `<state>/tmp/deps.*`), sha256 checked before use. Never `curl | sh`, never a script fetched at
  install time (`tests/test_deps.py::test_no_download_is_piped_into_a_shell_anywhere`). Children get `TMPDIR` in the
  work / state folder.
- Updates are side by side: Node.js and Scrapling in `<component>/<version>` + `current` link, Remotion in
  `remotion.new` swapped with `os.replace`, uv / binaries replaced atomically; the old copy stays until the new one
  answers its check. `deps.json` records the sha256 of the installed binaries for `verify`.
- Adding a component: a table in deps.toml, an `_up_<name>` updater in `deps.py` (`_UPDATERS`, `UPDATE_ORDER`),
  `installed()` / `owned_paths()` cases, a test; bump with `scripts/bump-pins.sh` (it rewrites deps.toml in place
  and re-resolves `templates/scrapling/requirements.txt` with `uv pip compile --universal --generate-hashes`).
- One Chromium: Playwright's build in `<state>/tools/browsers` (revision of the drivers of the Scrapling lock) serves
  Scrapling, Remotion (`templates/remotion/remotion.config.js`) and `maxxing pdf` (`cmd_video.browser()`).

## Turn units (sessions/spawn.py)
`_start_unit(sid)` runs `systemd-run --collect --unit maxxing-<sid8>` (the name users pass to `journalctl -u`).
Turn and cron units get `memory_properties()`: `OOMPolicy=continue` (an OOM kill takes one process, not the
unit and its Claude) and `MemoryMax=<unit_memory_max>` (config, default 75 % of RAM).
Turn and job units also get `hardening_properties()` (see "Unit hardening" below).
When the previous runner unit of the session is still stopping ("already loaded / exists"), it polls
`systemctl show` every 50 ms (`UNIT_POLL_S`) until the unit is unloaded or inactive, at most 3 s
(`UNIT_GONE_WAIT_S`), and starts again; a unit still there after that gets `maxxing-<sid8>-<n>`.

## Unit hardening (sessions/spawn.py `UNIT_HARDENING`)
Sessions and jobs run as root with full rights on purpose (Claude administers the server: apt, systemctl, caddy,
crontab, sudo, docker/lxc CLIs, mounts); running them as another user is a separate project. Turn units and job
units get only the systemd options measured harmless for that work (transient units on systemd 259, probe of
sudo, setuid helpers, apt simulation, dpkg setuid files, modprobe, dmesg, block devices, loop/fuse/tun, sysctl
writes, mounts seen by the host, nested systemd-run, snap/lxc, Node, Chromium, ffmpeg, Python multiprocessing,
git, `claude --version`). Config `unit_hardening` (default true; false = none).

| Option | Kept? | Why |
|---|---|---|
| `ProtectClock=yes` | kept | blocks setting the clock (`date -s`, `hwclock -w`, adjtimex); `timedatectl` goes through timedated (another unit) and still works; the implied `DeviceAllow=char-rtc r` leaves the other devices open (block devices, loop, fuse, tun checked); no mount namespace |
| `LockPersonality=yes` | kept | only `personality()` changes (`setarch linux32`) fail; 32-bit binaries still run (the kernel sets their personality at exec) |
| `RestrictRealtime=yes` | kept | only realtime scheduling (`chrt -f`) fails; nothing a session runs needs it |
| `MemoryMax`, `OOMPolicy=continue` | kept | `memory_properties()` (already there) |
| `NoNewPrivileges=yes` | rejected | breaks sudo, setuid helpers (ping, fusermount, ssh-keysign) and snap (`snap-confine` is setuid). Not implied by the kept options: the units keep CAP_SYS_ADMIN (checked `NoNewPrivs: 0`) |
| `ProtectKernelTunables=yes` | rejected | /proc/sys and /sys read-only: `sysctl -w`, `sysctl --system`, ufw reloads (it writes /proc/sys/net) fail |
| `ProtectKernelModules=yes` | rejected | makes /lib/modules inaccessible: `modprobe` fails and an `apt upgrade` installing a kernel cannot write its modules |
| `ProtectKernelLogs=yes` | rejected | `dmesg` fails (the usual look for OOM kills) |
| `ProtectControlGroups=yes` | rejected | gives the unit its own mount namespace: a disk, sshfs or loop image mounted by a session is invisible to the host and gone with the turn |
| `RestrictSUIDSGID=yes` | rejected | `chmod u+s` / `g+s` fail: dpkg cannot install packages shipping setuid files (sudo, passwd, fuse3...), no setgid shared folders |
| `SystemCallArchitectures=native` | rejected | 32-bit programs (steamcmd, wine) stop working |
| `ProtectSystem`, `ProtectHome`, `PrivateTmp`, `PrivateDevices`, `ProtectProc`, `RestrictNamespaces`, `MemoryDenyWriteExecute` | rejected | writes everywhere, /tmp shared with the server, devices, `ps`, Claude Code's own sandbox (namespaces), Node JIT |

The server service keeps its own drop-in (`HARDENING`, `maxxing harden`), stricter because the server itself never
administers the host; units started with systemd-run are created by PID 1 and do not inherit it.

## Claude tuning variables (production)

`engines/claude_code.TUNING_ENV` (forwarded to the runner's unit with `FORWARDED_ENV`) - `CLAUDE_CODE_EFFORT_LEVEL`, `MAX_THINKING_TOKENS`,
`CLAUDE_CODE_PROMPT_CACHE_TTL`, `CLAUDE_CODE_SUBAGENT_PROMPT_CACHE_TTL`, `CLAUDE_CODE_SUBAGENT_EFFORT`,
`FORCE_PROMPT_CACHING_5M`,
`ENABLE_PROMPT_CACHING_1H`, `DISABLE_PROMPT_CACHING`, `ENABLE_TOOL_SEARCH`,
`CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS` (names checked in the Claude Code binary) - set on the
`claude-maxxing` service, reach every turn runner in direct and systemd modes (as `--setenv`, so
visible in `ps`: never add a secret to this list; credentials go through `claude_code.claude_env()` inside the
runner). Simplest for users: the `env` block of `~/.claude/settings.json`, read by Claude Code itself.
To set them on the service: `systemctl edit claude-maxxing` -> `[Service]` `Environment=NAME=value`.

## Environment overrides (tests / development - never needed in production)
- `MAXXING_WEB_DIST` serve the UI from another build folder (dev)
- `MAXXING_STATE` state dir · `MAXXING_CLAUDE_BIN` claude executable (tests: server/tests/fake_claude.py)
- `MAXXING_LINK_BIN_DIR` folder of Harness Link builds (tests, trials: `harness-link-linux-amd64`, …, `harness-link.apk`) instead of the release
- `MAXXING_SPAWN=direct` run turns as detached subprocesses instead of systemd-run units
- `MAXXING_CRONTAB_FILE` write the managed crontab block into this file instead of `crontab -`
- `MAXXING_SYSTEM_TZ=0` never switch the system time zone when the time zone setting changes (also skipped when `MAXXING_CRONTAB_FILE` is set)
- `MAXXING_TELEGRAM_API` Telegram API base URL (tests: local mock) · `MAXXING_GITHUB_API` GitHub API base URL
- `MAXXING_LICENSE_API` license server (default `https://api.harness-maxxing.com`) · `MAXXING_GIT_URL` repository an install still on archives moves to (tests) · `MAXXING_LICENSE_PING=0` no hourly loop: no registration heartbeat, no call to the cloud (tests)
- `MAXXING_AUTH_CHECK=0` no background Claude sign-in verification (tests) · `MAXXING_AUTH_CHECK_DELAY` seconds
  before the first one (default 5)
- `MAXXING_SEARCH_LOOP=0` no background search index refresh (tests: a query brings the sessions up to date itself)
- `MAXXING_CLAUDE_UPDATE=0` no background Claude Code update (tests), `=1` also on a non-default state dir · `MAXXING_CLAUDE_UPDATE_DELAY` seconds before
  the first pass (default 600)
- `MAXXING_GROQ_API` / `MAXXING_OPENAI_API` base URLs of the speech-to-text APIs (default the providers' `/v1`)
- `MAXXING_TELEGRAM_POLL` long-polling timeout in seconds (default 50) · `MAXXING_GITHUB_GIT` git base URL of the
  backup remote (default https://github.com; tests: `file:///tmp/...` with bare repos `<owner>/<name>.git`)

## Trash, import, tools (2.0.0a5)
- `maxxing/trash.py`: `list_items()`, `restore(id)`, `delete(id)`, `empty()`, `purge_old(days=30)`,
  `trash_session(sid)` (used by `sessions.service.delete_session`). Items = entries of
  `state_dir("trash")` with a `.json` sidecar `{original, at, kind?, title?, path?}` (+ `.sessions/`
  for a project / topic); `workspace.move_to_trash` writes them. API `/api/trash`. `list_items` reuses the
  last listing while the (name, inode, mtime, size) of every trash entry is unchanged (one `scandir`), keeps
  each item's size keyed by the same stat of the item and its `.sessions/` (walked again only when one
  changed), hides expired items and runs `purge_old` at most once per `PURGE_EVERY_S` (1 h);
  `invalidate_sizes()` after writing deep inside an existing item (backup restore's previous versions).
- `maxxing/importer.py`: `prompt(agent)`, `inspect(zip)` (preview, writes nothing), `apply(zip)`,
  `finish_prompt(result)`; uploads in `state_dir("import")` (24 h). Never overwrites; secret scan =
  `backup.scan_bytes`. API `/api/import`, CLI `maxxing import` (prints `finish_prompt` after an import). `HINTS` =
  where each agent keeps things (Hermes: `~/.hermes/` with `memories/`, `cron/jobs.json`; OpenClaw: its workspace,
  jobs in its own store). `_entries` strips every single folder above the export; `_plan`: a skill = the first
  folder that holds `SKILL.md` (`skills/<category>/<name>/`), `memories/MEMORY.md|USER.md` = root memory;
  `_apply` keeps the generated `# ` heading of a new level when the imported CLAUDE.md has none (description).
- `maxxing/videos.py`: lighter copies for the player. `probe(p)` (ffprobe, cached by `sha1(path, mtime_ns,
  size)`), `status(p)`, `prepare(p, q)` -> `_encode` on a 1-worker pool (`nice -n 10 ffmpeg ... -progress pipe:1`,
  writes `<key>.part.mp4` then renames; `_jobs[key]` = state/progress/error in memory, lost on restart: a
  half-made copy is simply made again), `_trim_cache()` (atime LRU, `VIDEO_CACHE_MAX` 4 GB; also removes
  `*.part.mp4` older than `PART_STALE_S` whose job is not running). API in `api/files.py`.
- `maxxing/cmd_video.py`: Remotion prepared once in `<state>/tools/remotion` by `install.sh`
  (`install_tools`, `--tools`); `new_project(dir)` copies `templates/remotion` and links
  `node_modules`; `pdf(src, out)` runs `maxxing/assets/print_pdf.mjs` (DevTools `Page.printToPDF`
  through Remotion's headless shell, which has no `--print-to-pdf`). Doctor: `check_tools` (warn).

## Settings files and git credentials
- `config._atomic_write`: `mkstemp` in the same folder, permissions set before writing (`mode`, else the
  existing file's, else `0666 & ~umask`), `os.replace`. `config.json` / `secrets.json` that do not
  parse are read as `{}` (defaults) and copied to `<name>.damaged-<stamp>` before any save
  (`_keep_damaged`, `damaged_copy_of`; doctor `state_files`). A damaged `signins.json` is logged
  (`maxxing.security`) and kept the same way (`config.keep_damaged`) before the next sign-in rewrites it.
- Sealed secrets (`maxxing keys encrypt` / `decrypt` = `config.seal_secrets` / `unseal_secrets`): when
  `<state>/secrets.json.cred` exists it is the store. `load_secrets` pipes it through `systemd-creds decrypt
  --name=maxxing-secrets - -` once per (inode, mtime, size) of the file (per process), every write
  (`set_secrets`, `write_json(secrets_path())`) goes through `_write_sealed`: `systemd-creds encrypt --with-key=auto`,
  decrypt back and compare, temp file + `os.replace`, under `config._lock`. A failed decrypt raises
  `SecretsUnreadable` (never `{}`), so a write is refused too; doctor `secrets_store`. Never open secrets.json by
  path: `config.load_secrets()`.
- `cmd_core.git_auth_env(token)`: the update token reaches git through `GIT_CONFIG_COUNT/KEY_0/VALUE_0`
  (`http.extraHeader`), never through `-c` arguments; used by `cmd_core._git` and `api/system._git`.

