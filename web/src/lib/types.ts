// TypeScript mirror of docs/dev/API.md. Keep in sync with the contract (change API.md first).
// Timestamps are Unix seconds (float).
import type { Look } from '@/stores/ui'

export type Ok = { ok: boolean }
/** The interface languages: one dictionary each in src/i18n/<id>.ts (en and fr by hand, the others by scripts/translate_ui.py). */
export const LANGUAGE_IDS = ['en', 'fr', 'es', 'de', 'it', 'pt', 'zh', 'ja'] as const
export type Language = (typeof LANGUAGE_IDS)[number]
export type Tone = 'ok' | 'warn' | 'error'

/* ---------------------------------------------------------------- Auth & setup */
export type AuthState = {
  setup_required: boolean
  authenticated: boolean
  version: string
  onboarding_completed: boolean
  language: Language
  /** Look last chosen in a signed-in browser (null: never): the sign-in page shows it. */
  look: Look | null
  /** An organization's product name and logo (Accounts: on its Hub and in its accounts), null without one. */
  brand?: Brand | null
}
/** `logo` / `logo_dark`: there is one at /api/brand/logo (?dark=1); `rev` changes with the files. */
export type Brand = { name: string; logo: boolean; logo_dark: boolean; rev: string }
export type SetupBody = { token: string; password: string }
export type LoginBody = { password: string }
/** A sign-in (or turning two-step sign-in on) waiting for an approval in Telegram. */
export type TwoFactorChallenge = { challenge: string; expires_in: number; methods?: ('telegram' | 'totp')[] }
export type SecondFactor = { telegram: boolean; totp: boolean; recovery_left: number }
export type TotpEnrol = { secret: string; uri: string }
export type RecoveryCodes = { recovery_codes: string[] }
export type SignedInBrowser = { id: string; label: string; ip: string; created: number; seen: number; current: boolean }
export type SignedInBrowsers = { devices: SignedInBrowser[]; legacy: boolean; legacy_current: boolean }
export type LoginResult = { ok: boolean; two_factor?: TwoFactorChallenge }
export type TwoFactorPoll = { ok: boolean; status: 'pending' | 'approved'; expires_in?: number }
export type ChangePasswordBody = { current: string; new: string }

/* ---------------------------------------------------------------- Onboarding */
type OnboardingStepKey = 'password' | 'claude' | 'workspace' | 'telegram' | 'backup' | 'profile'
export type OnboardingState = { completed: boolean; steps: Record<OnboardingStepKey, boolean> }

/* ---------------------------------------------------------------- Claude */
export type ClaudeAuthMethod = 'oauth_token' | 'credentials' | 'api_key' | null
/** `ask`: what is not pre-allowed waits for the user's Allow / Deny (topics, global setting, jobs; not agents). */
export type PermissionMode = 'bypass' | 'sandbox' | 'acceptEdits' | 'default' | 'ask'
export type ClaudeModel = { id: string; label: string; /** Last context window Claude Code reported for this model here. */ context_window?: number | null }
export type ClaudeStatus = {
  installed: boolean
  version: string | null
  /** `ok` reflects the last REAL call (turn / test / background check); `checked_at` null = not verified yet. */
  auth: { ok: boolean; method: ClaudeAuthMethod; detail: string | null; checked_at?: number | null; error?: string | null }
  default_model: string
  subagent_model: string
  permission_mode: PermissionMode
  /** A turn ending above this context (tokens) is followed by an automatic compaction; 0 = off. */
  auto_compact_tokens: number
  /** A message that comes back to a session idle for more than `idle_compact_after_s` with at least this context
   *  is preceded by a summary turn (the prompt cache expired anyway); 0 = off. */
  idle_compact_tokens: number
  idle_compact_after_s: number
  /** A user message after a pause of 5 min+ to a session with at least this context (cache expired, or 100k+) is
   *  sorted by a small model call: new subject -> summary first, follow-up -> the thread goes on; 0 = off. */
  smart_resume_tokens: number
  protect_secrets?: boolean
  /** New sessions get a short title (2-5 words) naming their subject. */
  short_titles?: boolean
  short_titles_model?: boolean
  /** Claude Code updated by the server while nothing runs (`claude_auto_update`, default on). */
  auto_update?: ClaudeAutoUpdate
  models: ClaudeModel[]
}
type ClaudeAutoUpdate = {
  enabled: boolean
  checked_at: number | null
  latest: string | null
  last: { from: string; to: string; at: number; ok: boolean; error: string | null } | null
}
export type ClaudeAuthBody = { kind: 'oauth_token' | 'api_key'; value: string }
export type ClaudeAuthResult = { ok: boolean; error?: string }
export type ClaudeTestResult = { ok: boolean; model: string; ms: number; error?: string }
export type ClaudeSettingsBody = { default_model?: string; subagent_model?: string; permission_mode?: PermissionMode; auto_compact_tokens?: number; idle_compact_tokens?: number; idle_compact_after_s?: number; smart_resume_tokens?: number; protect_secrets?: boolean; short_titles?: boolean; short_titles_model?: boolean; claude_auto_update?: boolean }

/* ---------------------------------------------------------------- Workspace */
export type Topic = {
  name: string
  project: string
  path: string
  description: string
  session_count: number
  /** Archived sessions of the topic (not in session_count): the tree's archived fold, before its list is loaded. */
  archived_count?: number
  running: number
  unread: number
  /** Unread sessions whose last turn failed (among `unread`): the counter turns red. */
  errors?: number
  telegram_thread: number | null
  /** The topic's "Always allow" rules (Claude Code rules added from an approval card). */
  allowed_tools?: string[]
  /** Sessions in the order chosen by drag and drop (ids); the others (new ones) come first, by activity. */
  session_order?: string[]
  /** The topic's own permission mode for Claude turns; '' = the global setting. */
  permission_mode?: '' | PermissionMode
  /** Agents of the topic (Settings -> Features -> agents_page), without their status fields. */
  agents?: Agent[]
}
export type Project = { name: string; path: string; description: string; /** "" when none. */ emoji: string; /** Sidebar color, "hue/chroma" in OKLCH ("" when none). */ color: string; topics: Topic[]; session_count: number }
export type WorkspaceTree = { root: string; projects: Project[] }

/* ---------------------------------------------------------------- Agents (Settings -> Features -> agents_page) */
/** The pixel character of an agent: `color` = outfit (one of the accent colours, tells projects apart). */
/** `special` = a character that replaces the whole head: 'none', a built-in one (frog...) or the id of one made on
 *  this server (<workspace>/avatars, GET /api/agents/specials). Optional: older servers do not send it. */
export type AgentAvatar = { color: string; skin: string; hair: string; hair_color: string; face: string; accessory: string; special?: string }
/** A pixel layer of a special character: rows of 16 (or 8, mirrored) letters from `y`. */
export type SpecialLayer = { y: number; rows: string[] }
/** A special character made on this server (avatars.py). */
export type CustomSpecial = { id: string; name: string; colors: Record<string, string>; body: SpecialLayer; bust?: SpecialLayer; eyes: SpecialLayer; blink?: SpecialLayer; asleep?: SpecialLayer }
type AgentAvatarOptions = Partial<Record<keyof AgentAvatar, string[]>>
export type AgentLimits = { usd_per_day: number; runs_per_hour: number; timeout_s: number; debounce_s: number; /** `chat`: hours of silence after which a new conversation starts (0 = never) */ chat_idle_h?: number }
/** kind feed: events of a feed source; kind agent: the end of an automatic run of another agent (`agent` = its path). */
export type AgentTrigger = { id: string; kind: 'feed' | 'agent'; enabled: boolean; source: string; levels: FeedLevel[]; match: string; prompt: string; hook_id?: string; agent?: string; on?: AgentChainOn }
export type AgentChainOn = 'ok' | 'error' | 'any'
export type AgentTriggerInput = Partial<AgentTrigger>
type AgentThreadKind = 'note' | 'run' | 'result' | 'skip' | 'approval' | 'review'
export type AgentMessage = { id: string; at: number; kind: AgentThreadKind; text: string; trigger?: string; source?: string; session?: string; ok?: boolean; cost?: number; reason?: string; /** run: the thread message it answers (its session went on) */ reply_to?: string; /** approval / its note: the request id */ approval?: string; /** note of an approval: allow, deny, timeout, expired */ status?: string; /** run: the files sent with it (absolute paths) */ attachments?: string[]; /** run: typed by the owner (page, Telegram) */ owner?: boolean; /** run: it started a new conversation */ chat?: 'new'; /** result: the tools its turn used (the last 40), how many in all, its model and duration */ tools?: AgentStep[]; tools_total?: number; model?: string; duration_ms?: number; /** note of a change: the files changed, and what changed (a role proposal applied...) */ files?: string[]; detail?: string; /** its text was cut: its whole length */ cut?: number; /** run of the owner: waits for the run that holds the budget */ waiting?: boolean; /** run of the owner: a voice message sent directly (its recording; `text` = its transcript once heard) */ voice?: string[]; /** its voice message could not be transcribed */ voice_error?: string; /** review: the request id (`maxxing agents ask`), its answer buttons, text excerpts of its files, the owner's answer */ review?: string; options?: string[]; excerpts?: Record<string, string>; choice?: string; comment?: string; expires?: number }
/** A review request of an agent (GET /api/agents/{p}/{t}/{a}/reviews). */
export type AgentReview = { id: string; at: number; expires: number; question: string; files: string[]; excerpts: Record<string, string>; options: string[]; status: 'pending' | 'answered' | 'cancelled' | 'expired'; choice?: string | null; comment?: string | null; done_at?: number | null; by?: string | null }
/** A tool a turn of an agent used, as kept in its thread. */
type AgentStep = { name: string; summary: string; error?: boolean; /** What the tool does (ToolKind), and its MCP server: absent on runs stored before engines. */ kind?: ToolKind; server?: string }
export type AgentRuleTool = 'shell' | 'write' | 'edit' | 'fetch' | '*' | 'Bash' | 'Write' | 'Edit' | 'WebFetch' // the old names are still read (and saved as the kind)
/** "Refuse <tool> when it contains <match>", `reason` shown to Claude. */
export type AgentRule = { tool: AgentRuleTool; match: string; reason: string }
/** GET /api/agents/sandbox: what the sandbox needs on this server (missing among bwrap, socat, apparmor, linux). */
export type AgentSandboxStatus = { ok: boolean; missing: string[] }
/** POST /api/agents/import: the agent made from a Claude Code agent file; `ignored` = its fields with no equivalent. */
export type AgentImportResult = Agent & { ignored: string[] }
/** An agent = a folder projects/<p>/topics/<t>/agents/<name>/ (CLAUDE.md = its role, memory.md, agent.json). */
export type Agent = {
  /** answer of a save only: its first outside source (webhook, feed, mailbox) turned its sandbox on */
  sandbox_auto?: boolean
  /** projects/<p>/topics/<t>/agents/<name>: also a session path */
  path: string
  project: string
  topic: string
  /** folder slug */
  name: string
  display_name: string
  /** the role (first paragraph of its CLAUDE.md) */
  description: string
  avatar: AgentAvatar
  enabled: boolean
  model: string
  permission_mode: '' | PermissionMode
  allowed_tools: string[]
  disallowed_tools: string[]
  telegram: boolean
  /** works without notifying the user (no Telegram, alerts already read, nothing unread) */
  silent: boolean
  approvals: boolean
  /** runs started by outside text (webhooks, feed, other agents) act per its mode instead of always asking first */
  trust_outside: boolean
  /** the Keys vault entries its turns see (none by default) */
  keys: string[]
  /** its commands write only in its folder (+ `writable`), cannot read the server's secrets, reach only `domains`;
   *  its runs never use bypass (bypass becomes acceptEdits). New agents: on. */
  sandbox: boolean
  /** agent.json cannot be read: switched off and sandboxed until the file is fixed (saves refused) */
  broken?: boolean
  /** hosts its shell commands may reach (sandbox), e.g. api.github.com, *.example.com */
  domains: string[]
  /** folders of the topic it may write in besides its own (`.` = the whole topic) */
  writable: string[]
  /** tool calls refused when they contain a text (max 20) */
  rules: AgentRule[]
  /** callable by Claude as a subagent from the normal sessions of its topic */
  subagent: boolean
  /** the model of the owner's conversation ('' = `model`) */
  chat_model?: string
  subagent_model?: string
  limits: AgentLimits
  triggers: AgentTrigger[]
  /** mailboxes of the E-mail page it may use (none by default) */
  mail?: MailGrant[]
  /** May it use the Harness Browser (maxxing/browser): off unless turned on. */
  browser?: BrowserSwitch
  /** The person's devices it may use (ids; none unless turned on). */
  devices?: string[]
  /** MCP servers of Claude Code loaded in each of its turns (pinned). */
  mcp?: string[]
  created: number
  session_count: number
  archived_count: number
  running: number
  unread: number
  /** Status fields: GET /api/agents and GET /api/agents/{path} only (not in the workspace tree). */
  cost_today?: number
  runs_last_hour?: number
  last_run?: AgentMessage | null
  /** its last run failed and the user marked that as read (menu, Mark all as read): no longer shown as failed */
  failed_seen?: boolean
  running_now?: number
  running_sessions?: { id: string; title: string; started?: number }[]
  /** the conversation the owner's next message goes on in (`chat`), null = a new one */
  chat_session?: string | null
  /** the owner's last conversation (to read it again once a new one is due) */
  last_chat_session?: string | null
  /** results posted after the user last opened the agent */
  thread_unread?: number
  /** approval requests of its running sessions */
  waiting?: number
  /** its other open, unread alerts in the Notifications (failed run, budget, runs per hour, broken trigger) */
  alerts?: number
}
/** A ready-made agent of the gallery (GET /api/agents/templates): fills the creation form. */
export type AgentTemplate = {
  id: string
  name: string
  summary: string
  /** its role (CLAUDE.md) */
  role: string
  /** what the user still has to connect */
  needs: string
  /** the message an idea of a new agent's conversation puts in the box (My job / When / Results / Never without me) */
  brief: string
  /** shown first among the ideas (the others behind "More ideas") */
  first: boolean
  avatar: AgentAvatar
  permission_mode: PermissionMode
  approvals: boolean
  allowed_tools: string[]
  /** keys worth giving it; keys_present = the ones the vault holds */
  keys: string[]
  keys_present: string[]
  limits: Partial<AgentLimits>
  cron?: { schedule: string; prompt: string }
  webhook?: { kind: AgentWebhookKind; prompt: string }
  /** made for a mailbox of the E-mail page: the user picks which one when creating it */
  mail?: Omit<MailGrantInput, 'account'>
}
type AgentHook = { id: string; name: string; kind: AgentWebhookKind; url: string; has_secret: boolean }
/** One pending run of the agent later (`maxxing agents later`): `by` "agent" (its run or conversation) or "owner". */
export type AgentFollowup = { id: string; at: number; prompt: string; by: 'agent' | 'owner'; made: number }
export type AgentDetail = Agent & {
  crons: Cron[]
  webhooks?: AgentHook[]
  trigger_stats?: Record<string, { events: number; last_event_at: number | null }>
  followups?: AgentFollowup[]
}
export type AgentsPayload = { agents: Agent[]; avatar: AgentAvatarOptions }
/** A member of an agent group (an agent of the group's project). `handle` = its @name in the group: its folder name,
 *  or made from its display name when two members share a folder name (`slug` = the same, older name). */
export type AgentGroupMember = {
  path: string
  handle: string
  slug: string
  /** one line: what it does in this group */
  role: string
  /** false: the agent was deleted (it no longer speaks) */
  exists: boolean
  display_name: string
  avatar: AgentAvatar
  enabled: boolean
  /** "stop @slug" or the pause button: it does not speak until named again */
  paused: boolean
  /** its turn is in progress */
  speaking: boolean
}
export type AgentGroupLimits = { waves: number; replies: number; per_hour: number }
/** An agent group = a folder projects/<p>/groups/<g>/ (CLAUDE.md = its goal, group.json, files/ = the shared folder).
 *  Only the owner writes; the members answer in turn and hand over with @slug. */
export type AgentGroup = {
  /** projects/<p>/groups/<g> */
  path: string
  project: string
  /** folder slug */
  name: string
  display_name: string
  /** "" when none */
  emoji: string
  goal: string
  members: AgentGroupMember[]
  /** member path ("" = none: the last one who spoke, else the first member) */
  lead: string
  shared_files: boolean
  trust_members: boolean
  limits: AgentGroupLimits
  created: number
  /** projects/<p>/groups/<g>/files, "" when the shared folder is off */
  files_path: string
  /** a turn in progress or members waiting their turn */
  busy: boolean
  /** the member path speaking now, "" */
  speaking: string
  /** the session of the turn in progress, "" */
  speaking_session: string
  last_at: number
  /** 1: a member spoke since the owner last opened the group */
  unread: number
}
/** One line of a group's conversation. kind: message (author "me" or a member path), pass (it had nothing to add),
 *  skip (a member could not speak: `reason`), note / stop (system lines, author ""). */
export type AgentGroupMessage = {
  id: string
  at: number
  kind: 'message' | 'pass' | 'skip' | 'note' | 'stop'
  author: string
  text: string
  session?: string
  cost?: number | null
  reason?: string
  /** note: the limit reached (waves, replies, per_hour) */
  limit?: string
  /** note: "New topic" (the members start fresh sessions) */
  reset?: boolean
  /** the owner's message: the files sent with it (absolute paths) */
  attachments?: string[]
}
export type AgentGroupInput = {
  /** create only */
  project?: string
  /** create only: the folder slug */
  name?: string
  display_name?: string
  emoji?: string
  goal?: string
  members?: { path: string; role: string }[]
  lead?: string
  shared_files?: boolean
  trust_members?: boolean
  limits?: Partial<AgentGroupLimits>
}
/** The order and colours picked by hand on the Agents page (GET/PUT /api/agents/layout), the same on every device. */
export type AgentsLayout = { projects: string[]; colors: Record<string, string>; agents: Record<string, string[]> }
export type AgentInput = {
  topic_path?: string
  name?: string
  /** Create only: the ready-made agent it starts from; the server applies its settings (domains, writable...) under the form's. */
  template?: string
  display_name?: string
  description?: string
  avatar?: Partial<AgentAvatar>
  enabled?: boolean
  model?: string
  permission_mode?: '' | PermissionMode
  allowed_tools?: string[]
  disallowed_tools?: string[]
  telegram?: boolean
  silent?: boolean
  approvals?: boolean
  trust_outside?: boolean
  keys?: string[]
  sandbox?: boolean
  domains?: string[]
  writable?: string[]
  rules?: AgentRule[]
  subagent?: boolean
  chat_model?: string
  subagent_model?: string
  limits?: Partial<AgentLimits>
  triggers?: AgentTriggerInput[]
  mail?: MailGrantInput[]
  browser?: BrowserSwitch
  devices?: string[]
  mcp?: string[]
}
/** GET /api/agents/<p>/<t>/<a>/check: what would stop its runs (agent_check.py). The last item (info) sums up its runs. */
export type AgentCheckItem = { level: 'error' | 'warning' | 'info'; code: string; text: string; fix: string }
export type AgentCheck = {
  path: string
  display_name: string
  ready: boolean
  problems: number
  errors: number
  items: AgentCheckItem[]
  runs: { runs: number; ok: number; failed: number; timed_out: number; pending_changes: number; autonomy: number | null; text: string }
}
export type AgentRunResult = { started: boolean; /** the new session (its id in older answers) */ session?: Session | string; reason?: string; /** a reply: the session of that message went on */ continued?: boolean }
export type AgentWebhookKind = 'generic' | 'stripe' | 'shopify' | 'github'
export type AgentWebhookResult = { agent: AgentDetail; hook: { id: string; name: string; kind: AgentWebhookKind; url: string; has_secret: boolean; /** Generic: the signing secret made for it, shown once. */ new_secret?: string } }
export type NameBody = { name: string; description?: string }
export type PatchNameBody = { name?: string; description?: string; /** Projects only; "" removes it. */ emoji?: string; /** Projects only: "hue/chroma" in OKLCH, "" removes it. */ color?: string; /** Topics only; "" = the global setting. */ permission_mode?: '' | PermissionMode; /** Topics only: the whole list of "Always allow" rules. */ allowed_tools?: string[] }

/* ---------------------------------------------------------------- Sessions */
type SessionState = 'idle' | 'running' | 'error'
type SessionSource = 'web' | 'telegram' | 'cron' | 'agent' | 'session' | 'cli' | 'github' | 'system' | 'browser'
export type QueueItem = { text: string; attachments: number; /** its first files (paths), opened in the viewer */ files?: string[]; source: 'web' | 'telegram' | 'cron' | 'system' | string; kind: string; /** A voice message sent directly (transcribed before its turn). */ voice?: boolean; client_ids?: string[] }
/** A message sent but not in the log yet (held at the head while a summary runs first, or its turn starting). */
export type SentItem = { text: string; attachments: string[]; source: string; voice?: string[]; client_ids?: string[] }
export type Session = {
  id: string
  title: string
  path: string
  state: SessionState
  queue: number
  /** The waiting messages, in order (text cut at 280 chars), whoever queued them. */
  queue_items?: QueueItem[]
  /** Messages already sent that the log does not have yet: the thread shows them as sent (text cut at 4000 chars). */
  sent_items?: SentItem[]
  created: number
  updated: number
  turns: number
  cost_usd: number
  model: string
  /** `claude --effort` of the next turns: low | medium | high | xhigh | max, "" = Claude Code's default. */
  effort?: Effort | ''
  real_model: string | null
  context_tokens: number | null
  /** Context window of the last turn's model (e.g. 1 000 000); null when unknown. */
  context_window: number | null
  archived: boolean
  /** Pinned in the Favorites block of the sessions list (stored on the server: same on every device). */
  favorite: boolean
  notify: boolean
  /** Mobile notifications of this session (false = muted on the phones). */
  push?: boolean
  source: SessionSource
  unread: boolean
  last_text: string
  error: string | null
  /** Plan mode: read-only turns ending with a plan the user validates before anything changes. */
  plan_mode: boolean
  /** A plan-mode turn finished: its plan waits for the user's validation. */
  plan_ready: boolean
  /** Tool calls waiting for the user's Allow / Deny (an agent with approvals; GET /api/approvals?session=). */
  approvals?: number
  /** Git repositories its turns changed (Changes view, terminal tabs). */
  code_repos?: string[]
  /** Its separate copy (Code mode): its own folder and branch of the topic's repository. */
  worktree?: SessionCopy | null
  /** `ask_human` requests of its browser waiting for the user (GET /api/browser/asks?session=). */
  browser_asks?: number
  /** its browser's exit went down during a turn (the card "go on when it is back") */
  browser_exit?: BrowserWaiter | null
  /** `ask_human` requests on the person's devices waiting for them (GET /api/devices/session/<id>). */
  device_asks?: number
  /** Its own compaction threshold (Jarvis's conversation), else null: the server's auto_compact_tokens. */
  compact_tokens?: number | null
  /** The engine that answered it last. */
  engine?: string
  /** Its own engine for the next turns (the model picker); "" = the engine of the whole of Harness (Settings -> Engine). */
  engine_choice?: string
  /** The engines its turns ran on: several = its total mixes their ways of counting. */
  engines_used?: string[]
}
/** A session's separate copy (server: maxxing/worktrees.py). */
type SessionCopy = {
  path: string
  repo: string
  branch: string
  base: string
  pr?: { number: number; url?: string; fork?: boolean; full?: string } | null
  kept_branch?: string | null
  removed: boolean
  preparing: boolean
}
/** A kept version of an agent's role (GET /api/agents/{p}/{t}/{a}/role/history): `why` = the change that replaced it. */
export type AgentRoleVersion = { version: number; at: number; by: string; why: string; chars: number }
/** A tool call an agent waits on (agents with `approvals`): Allow / Deny in the session. */
export type Approval = {
  id: string
  session: string
  agent_path: string
  tool: string
  /** agent_change: an agent's conversation asks to change its safety settings (input.description = the change) */
  kind?: string
  /** agent_role: a new role proposed by the agent (or the compaction job): why, the line diff, lines added / removed */
  role?: { why: string; diff: string; plus: number; minus: number; cut: boolean }
  /** What kind of tool it is (shell, edit, fetch, mcp...), whatever the engine calls it. Missing in old servers: the name tells. */
  tool_kind?: ToolKind
  /** The tool's input, long strings clipped, secrets redacted. */
  input: Record<string, unknown>
  /** One line: "Bash: git push". */
  summary: string
  at: number
  expires: number | null
  status: 'pending' | 'allow' | 'deny' | 'timeout' | 'expired'
  message: string
  decided_at: number | null
  /** The input was too long to keep whole: only Deny (the server refuses Allow). */
  clipped?: boolean
  /** The rule "Always allow" would add to the session's topic ("" = not offered: agents, multi-line commands...). */
  always_rule?: string
  /** the session runs in its topic's sandbox: the request offers "Full access for this topic" */
  full_access?: boolean
}
export const EFFORTS = ['low', 'medium', 'high', 'xhigh', 'max'] as const
export type Effort = (typeof EFFORTS)[number]
export type CreateSessionBody = { path: string; message?: string; title?: string; model?: string; /** Its own engine (none: the engine of the whole of Harness). */ engine?: string; effort?: Effort | ''; attachments?: string[]; plan_mode?: boolean; /** false: never rings the phones. */ push?: boolean; /** Absolute path of a voice message sent directly. */ voice?: string; /** This page's id for the first message (see SendMessageBody). */ client_id?: string; /** Work on a separate copy (Code mode). */ worktree?: { repo: string; base?: string; prepare?: string; copy_env?: boolean; remember?: boolean }; }
export type PatchSessionBody = { title?: string; model?: string; /** Its own engine for the next turns; "" = back to the engine of the whole of Harness. */ engine?: string; effort?: Effort | ''; archived?: boolean; notify?: boolean; push?: boolean; plan_mode?: boolean; favorite?: boolean; /** Move to another topic (idle sessions only). */ path?: string }
export type SendMessageBody = { text: string; attachments?: string[]; /** Sent during a voice call, in that language: Claude answers short and easy to say. */ call?: string; /** Absolute path of a voice message sent directly: the server transcribes it, then sends it. */ voice?: string; /** This page's id for the message, found again in `client_ids` of its queue item and its log event (a reload mid-send checks it). */ client_id?: string; /** The @ of the composer: the server tells Claude how to write to each. */ mentions?: Mention[] }
export type SendMessageResult = { queued: boolean; session: Session }
/** Who the composer's @ can name (GET /api/sessions/{id}/mentions). */
type MentionKind = 'jarvis' | 'session' | 'agent' | 'team'
type Mention = { kind: MentionKind; ref: string }
/** A name of a sent message (log line `mentions`). */
export type SentMention = Mention & { label: string; group?: boolean; avatar?: Partial<AgentAvatar> | null }
export type MentionTarget = Mention & { label: string; hint: string; state?: string; avatar?: Partial<AgentAvatar> | null; group?: boolean }
type SearchKind = 'session' | 'file' | 'memory' | 'task' | 'group'
/** Full-text hit: `snippet` marks the matched words with \u0002 … \u0003. */
export type SearchHit = { kind: SearchKind; id: string; path: string; title: string; snippet: string; at: number | null; score: number }
export type SearchResult = { results: SearchHit[]; took_ms: number }
type Upload = { path: string; name: string; size: number; mime: string }
export type UploadResult = { files: Upload[] }

/** What a tool does, whatever its engine calls it (server/maxxing/engines/contract.py TOOL_KINDS). */
export type ToolKind = 'shell' | 'read' | 'write' | 'edit' | 'search' | 'fetch' | 'web_search' | 'mcp' | 'subagent' | 'todo' | 'skill' | 'plan' | 'ask_user' | 'other'
type StopReason = 'done' | 'error' | 'interrupted' | 'budget' | 'auth' | 'rate_limit' | 'resume_lost'

type Usage = { input: number; output: number; cache_read: number; cache_write: number }
export type SessionEvent =
  | { type: 'user'; text: string; attachments: string[]; at: number; source: SessionSource; /** Audio of a voice message sent directly. */ voice?: string[]; /** The web pages' ids of the message(s) it carries (SendMessageBody.client_id). */ client_ids?: string[]; /** Added to a running turn (Add to task): read at Claude's next step. */ injected?: boolean; /** A summary turn of Harness (compaction, handoff, the summary a handed-off session starts with): its answer folds into it. */ kind?: 'compact' | 'handoff' | 'seed'; /** Not typed by the owner (another session, an agent, a job, Harness): shown as a folded card (MessageCard). */ from?: MessageFrom; /** The part of the text for the owner when the rest is instructions for Claude. */ shown?: string; /** The @ it names (composer menu): drawn as chips. */ mentions?: SentMention[] }
  /** Transcript of the voice message just above (or why it failed). */
  | { type: 'voice_text'; text: string; error: string | null; stopped?: boolean; at: number }
  | { type: 'assistant'; text: string; at: number; /** Written by Claude Code in place of an answer, the API refused the call: why (rate_limit, server_error…). */ error?: string }
  | { type: 'thinking'; text: string; at: number }
  | { type: 'tool_use'; id: string; name: string; input: unknown; input_lines?: Record<string, number>; summary: string; at: number; /** What the tool does; `name` is the engine's own label. */ kind: ToolKind; /** kind mcp: the MCP server. */ server?: string; /** kind write / edit: the files written. */ paths?: string[] }
  | { type: 'tool_result'; tool_use_id: string; text: string; is_error: boolean; at: number }
  | { type: 'init'; model: string; cwd: string; at: number; /** A turn of a Claude process that already ran one: its background tasks run on. */ same?: boolean; /** The id of the engine that runs the turn. */ engine?: string }
  | { type: 'result'; ok: boolean; cost_usd: number; duration_ms: number; model: string; usage: Usage; at: number; stop_reason?: StopReason; /** Dollars said by the engine, computed from its tokens, or unknown. */ cost_kind?: 'reported' | 'estimated' | 'none'; /** The engine that answered (absent before 2.2). */ engine?: string; context_tokens?: number; context_window?: number; errors?: string[] }
  | { type: 'note'; text: string; level: 'info' | 'warn' | 'error'; at: number; /** The turn's process ended on a failure (its last lines). */ failed?: boolean; /** Claude Code started compacting its context (the next note says it ended). */ compacting?: boolean; /** The turn was stopped (Stop, timeout, a restart): its result line, if any, is not a clean end. */ stopped?: boolean }
  /** What turn `n` changed in git repositories (Changes view, features/code). */
  | ChangesEvent
  /** `ref` = `at` of a user event: hidden from the thread (or shown again). */
  | { type: 'hide'; ref: number; hidden: boolean; at: number }
  /** Background work of Claude Code (a sub-agent, a command): a partial update merged on `id`. */
  | TaskEvent
export type ChangesEvent = {
  type: 'changes'
  n: number
  repos: { root: string; name: string; branch: string | null; approx?: boolean; add: number; del: number; more?: number; files: { path: string; old: string | null; status: string; add: number; del: number; binary: boolean }[] }[]
  at: number
}
type TaskState = 'running' | 'completed' | 'failed' | 'stopped'
export type TaskEvent = {
  type: 'task'
  id: string
  /** The Agent / Bash call that started it. */
  tool_use_id?: string
  at: number
  state?: TaskState
  kind?: 'agent' | 'shell' | 'other'
  background?: boolean
  description?: string
  agent_type?: string
  /** What it is doing now ("Running npm test…") and with which tool. */
  activity?: string
  last_tool?: string
  tokens?: number
  tools?: number
  duration_ms?: number
  /** The agent's final report (or the command's description). */
  summary?: string
}
/** `?tail=N` / `?before=<offset>&limit=N`: backward pages (`start` = offset of the first line read). */
export type SessionEventsBackPage = {
  events: SessionEvent[]
  start: number
  next: number
  more_before: boolean
  state: SessionState
  reset?: boolean
}
/** SSE payloads of /api/sessions/{id}/stream */
export type SessionStreamEvents = { events: SessionEvent[]; next: number }

/* ---------------------------------------------------------------- Global bus */
export type BusTopic = 'agents' | 'agents_layout' | 'agent-groups' | 'sessions' | 'workspace' | 'tasks' | 'crons' | 'telegram' | 'backup' | 'health' | 'extensions' | 'trash' | 'feed' | 'profile' | 'register' | 'infra' | 'mcp' | 'team' | 'team_live' | 'approvals' | 'open_sessions' | 'browser' | 'devices' | 'jarvis' | 'webhooks' | 'engines' | 'messaging'

/* ---------------------------------------------------------------- MCP servers (Settings -> MCP) */
export type McpState = 'connected' | 'needs_auth' | 'failed' | 'pending' | 'unknown'
export type McpServer = {
  id: string
  name: string
  scope: 'user' | 'local' | 'project'
  where: { rel: string | null; project: string | null; topic: string | null; exists: boolean; path: string | null }
  type: 'http' | 'sse' | 'stdio' | string
  url?: string
  command?: string
  args?: string[]
  headers?: Record<string, string>
  env?: Record<string, string>
  /** A token written in clear in the config (shown as •••): better in the Keys vault. */
  literal_secret: boolean
  /** Vault keys referenced as ${KEY}. */
  keys: string[]
  state: McpState
  detail: string | null
  approved?: boolean
  /** engines (labels) for which its Claude Code sign-in had expired: Connect again */
  engine_auth?: string[]
}
export type McpView = { servers: McpServer[]; checking: boolean; checked_at: number | null; config_file: string; /** config `mcp_auto`: each turn loads only the servers its session needs */ auto?: boolean }
export type McpAddBody = { name: string; where: string; type: 'http' | 'sse' | 'stdio'; url?: string; command?: string; headers?: Record<string, string>; env?: Record<string, string> }

/* ---------------------------------------------------------------- Notifications feed */
export type FeedLevel = 'info' | 'success' | 'warning' | 'error'
/** A button of an event: `open` follows its link, the others go to POST /api/feed/{id}/act/{id} (`seen`, `allow`, `deny`). */
export type FeedAction = { id: string; label: string; style: 'primary' | 'danger' | 'default' | 'link' }
export type FeedEvent = {
  id: number
  at: number
  source: string
  level: FeedLevel
  title: string
  body: string
  url: string
  count: number
  read: boolean
  /** Alerts (an agent's request, a server problem...): buttons, what it follows, the agent it is about, how it ended. */
  actions?: FeedAction[]
  ref?: string | null
  agent?: string | null
  resolved?: number | null
  resolution?: string
}
export type FeedList = { events: FeedEvent[]; more: boolean; unread: number; unread_errors?: number; pending?: number; sources: { source: string; total: number; unread: number; unread_errors?: number }[] }
export type FeedRule = 'auto' | 'off' | 'silent' | 'loud'
export type FeedHookKind = 'stripe' | 'shopify' | 'github' | 'generic'
export type FeedHook = { id: string; name: string; kind: FeedHookKind; created: number; url: string; has_secret: boolean; open?: boolean; unsigned?: boolean }
export type FeedSource = { source: string; label: string; builtin: boolean; rule: FeedRule; own_thread: boolean }
export type FeedSettings = { telegram: boolean; push: 'all' | 'asks' | 'off'; health: boolean; sources: FeedSource[]; hooks: FeedHook[]; kinds: FeedHookKind[]; rules: FeedRule[] }

/* ---------------------------------------------------------------- Webhooks & events (Settings -> Automate) */
export type WebhookSource = 'stripe' | 'shopify' | 'github' | 'generic' | 'phone'
export type WebhookTrigger =
  | { kind: 'in'; source: WebhookSource; methods: ('GET' | 'POST')[]; max_mb: number; reply: 'now' | 'wait'; filter?: { events?: string[]; branch?: string }; /** Generic: chosen without a signing secret (the caller cannot sign). */ unsigned?: boolean }
  | { kind: 'event'; on: 'feed'; source?: string; levels?: string[]; contains?: string }
  | { kind: 'event'; on: 'agent' | 'cron'; agent?: string; cron?: string; when: 'any' | 'ok' | 'fail' }
export type WebhookAction =
  | { kind: 'shell'; command: string; cwd?: string; timeout_s: number }
  | { kind: 'call'; url: string; method: string; headers: Record<string, string>; body: string; sign: boolean; retries: number; timeout_s: number }
  | { kind: 'store'; fields: Record<string, string>; keep: number }
  | { kind: 'notify'; level?: string; title?: string; body?: string; url?: string }
export type WebhookCallStatus = 'queued' | 'running' | 'ok' | 'failed' | 'ignored'
export type WebhookCall = {
  id: string
  at: number
  trigger: 'in' | 'event' | 'test' | 'replay'
  event: string
  summary: string
  status: WebhookCallStatus
  http?: number
  exit?: number
  duration_s?: number
  output?: string
  error?: string
  attempts?: number
  of?: string
}
export type WebhookCallDetail = WebhookCall & {
  request: { method?: string; content_type?: string; headers?: Record<string, string>; query?: Record<string, unknown>; event?: string; files?: { field: string; name: string; path: string; size: number }[]; size?: number }
  body?: string
  body_truncated?: boolean
}
export type WebhookDataStats = { rows: number; today: number; days: number[]; last_id: number }
export type Webhook = {
  id: string
  name: string
  description: string
  enabled: boolean
  created: number
  updated?: number
  owner: string | null
  trigger: WebhookTrigger
  action: WebhookAction
  queue: { parallel: number; max_waiting: number }
  report: 'never' | 'fail' | 'always'
  url: string
  has_secret: boolean
  has_sign: boolean
  needs_secret: boolean
  /** Generic without a secret: anyone holding its URL can call it. */
  open?: boolean
  /** Only in the answer of a creation: the signing secret made for it, never shown again. */
  new_secret?: string
  last_call: WebhookCall | null
  calls_24h: number
  waiting: number
  data?: WebhookDataStats
}
export type FeedHookRef = { id: string; name: string; kind: FeedHookKind; url: string; has_secret: boolean; created: number; agent: string | null; open?: boolean; unsigned?: boolean }
export type WebhooksPayload = { hooks: Webhook[]; feed_hooks: FeedHookRef[]; https: boolean }
export type WebhookRow = { id: number; at: number; call: string; data: unknown; fields?: Record<string, unknown> }
export type WebhookData = { rows: WebhookRow[]; stats: WebhookDataStats }

/* ---------------------------------------------------------------- Import */
export type ImportAgent = 'hermes' | 'claude-code' | 'openclaw' | 'other'
type ImportTopic = { name: string; source: string; files: number; exists: boolean }
type ImportProject = { name: string; exists: boolean; topics: ImportTopic[] }
export type ImportPlan = {
  id: string
  name: string
  projects: ImportProject[]
  skills: string[]
  aside: string[]
  root_memory: boolean
  files: number
  size: number
  skipped: { file: string; reason: string }[]
  secrets: { file: string; kinds: string[] }[]
  renamed: { from: string; to: string }[]
}
export type ImportResult = {
  ok: boolean
  projects: string[]
  topics: string[]
  files: number
  merged: string[]
  renamed: { from: string; to: string }[]
  skills: string[]
  aside: string[]
  secrets: { file: string; kinds: string[] }[]
  folder: string
  report: string
  finish_prompt: string
}

/* ---------------------------------------------------------------- Trash */
export type TrashKind = 'file' | 'folder' | 'topic' | 'project' | 'session' | 'previous_versions'
export type TrashItem = { id: string; kind: TrashKind; name: string; original: string; at: number; size: number; sessions: number; restorable: boolean }
export type TrashList = { items: TrashItem[]; keep_days: number }
export type TrashRestoreResult = { ok: boolean; kind: TrashKind; restored_to: string; sessions: number }
export type InvalidatePayload = { topics: BusTopic[] }

/* ---------------------------------------------------------------- Files */
export type FileEntry = { name: string; path: string; type: 'file' | 'dir'; size: number; mtime: number; mime: string }
/** shared: the folder shared between the accounts of an organization, when it is on (a shortcut in the header). */
export type FileList = { path: string; parent: string | null; root: string; entries: FileEntry[]; shared?: string | null }
export type FileContent = { path: string; content: string; mtime: number; size: number; mime: string; editable: boolean }
/** An office document read by the server: text and slides as Markdown, a spreadsheet as the rows of its sheets. */
export type FileSheet = { name: string; rows: string[][]; truncated: boolean }
export type FileDoc = { path: string; mtime: number; size: number; truncated: boolean } & (
  | { type: 'text' | 'slides'; markdown: string }
  | { type: 'sheets'; sheets: FileSheet[] }
)
export type FileWriteBody = { path: string; content: string; expected_mtime?: number }
export type FileWriteResult = { ok: boolean; mtime: number }
export type FileSearchHit = { path: string; name: string; type: 'file' | 'dir' }

/* ---------------------------------------------------------------- Tasks */
export type TaskStatus = 'todo' | 'doing' | 'done'
export type TaskPriority = 0 | 1 | 2 | 3
export type Task = {
  id: string
  title: string
  notes: string
  status: TaskStatus
  priority: TaskPriority
  due: string | null
  project_id: string | null
  topic_path: string | null
  labels: string[]
  created: number
  updated: number
  done_at: number | null
  order: number
  /** The session started for the task, and where its code is (branch, pull request, checks): followed by the server. */
  session?: string | null
  work?: TaskWork | null
  /** The tasks it waits for (ids of the board). */
  after?: string[]
  /** Its chain was started: its session starts by itself once every task it waits for is done. */
  chain?: boolean
  /** Split: the smaller tasks a session proposed (nothing created before Accept). */
  split?: { session: string; state: 'running' | 'ready' | 'failed' | 'accepted'; items?: { title: string; notes: string; after: number[] }[]; why?: string; tasks?: string[] } | null
  /** Made by the split of this task. */
  parent?: string
}
export type TaskWork = {
  branch: string | null
  github: string | null
  pr: { number: number; url: string; draft: boolean } | null
  checks: { total: number; ok: number; failed: number; pending: number } | null
  merged: { number?: number; url?: string; local?: boolean } | null
}
/** `workspace` = the workspace project it follows (created, renamed with it); `hidden` = left out of the sidebar. */
export type TaskProject = { id: string; name: string; color: string; workspace?: string | null; hidden?: boolean }
export type TasksPayload = { projects: TaskProject[]; tasks: Task[] }
export type TaskInput = Partial<Omit<Task, 'id' | 'created' | 'updated'>> & { title?: string }
/** PATCH extras: the cards a task was dropped between (the server places it there, renumbering when needed). */
export type TaskPlace = { prev_id?: string; next_id?: string }
export type TaskProjectInput = { name: string; color: string; hidden?: boolean }
export type TaskBulkBody = {
  ids: string[]
  patch?: Partial<Pick<Task, 'status' | 'priority' | 'project_id' | 'due' | 'topic_path' | 'labels'>>
  labels_add?: string[]
  labels_remove?: string[]
  delete?: boolean
}
export type TaskBulkResult = { ok: boolean; updated: number; deleted: number }

/* ---------------------------------------------------------------- Crons */
export type CronKind = 'shell' | 'claude'
export type CronNotify = 'never' | 'failure' | 'always'
/** Who started a run: by hand, the schedule, a catch-up of a missed run, an automatic retry. */
type CronTrigger = 'manual' | 'schedule' | 'catch-up' | 'retry'
export type CronLastRun = { at: number; ok: boolean; code: number; duration_s: number; trigger?: CronTrigger | ''; attempt?: number; silent?: boolean; nothing?: boolean }
export type CronPermissionMode = '' | PermissionMode
export type Cron = {
  id: string
  name: string
  schedule: string
  kind: CronKind
  command: string
  topic_path: string
  prompt: string
  model: string
  reuse_session: boolean
  /** '' = the topic's mode, else the global one. */
  permission_mode?: CronPermissionMode
  /** Claude job: most it may spend per run in dollars (0 = no cap). */
  budget_usd?: number
  /** Claude job: shell command run first (exit 1 = skipped, nothing to do). */
  check?: string
  /** Claude job: engines that carry on when its engine stops (usage limit, API error); [] = the server's chain. */
  fallback?: string[]
  enabled: boolean
  notify: CronNotify
  timeout_s: number
  /** One-time job: its date and time ("YYYY-MM-DDTHH:MM" in the configured zone); `schedule` is then "". */
  once_at?: string
  /** Unix time of `once_at` (null for a schedule). */
  once_ts?: number | null
  /** One-time job: removed once it ran (else disabled and marked done). */
  delete_after?: boolean
  /** One-time job that ran (or was missed for good): when. */
  done_at?: number | null
  missed?: boolean
  /** Make up for a run missed while the server was down (default true). */
  catch_up?: boolean
  /** Shell job: automatic retries after a failure (0-5). */
  retries?: number
  /** An automatic retry waits until then. */
  retry_at?: number | null
  last_run: CronLastRun | null
  next_run: number | null
  human: string
  /** A run is in progress (overlapping runs are skipped). */
  running: boolean
}
export type CronInput = Partial<Omit<Cron, 'id' | 'last_run' | 'next_run' | 'human' | 'once_ts' | 'done_at' | 'missed' | 'retry_at'>>
export type CronRun = {
  id: string
  cron_id: string
  name: string
  at: number
  ok: boolean
  code: number
  duration_s: number
  output_tail: string
  session_id: string | null
  trigger?: CronTrigger
  /** Attempt number (absent = 1). */
  attempt?: number
  /** Catch-up: the missed time it made up for. */
  slot?: number
  /** The answer was [SILENT]: nothing reported. */
  silent?: boolean
  /** Skipped by the job's check: nothing to do, no session. */
  nothing?: boolean
  /** It failed and will be tried again then. */
  retry_at?: number
}
type ExternalCron = { schedule: string; command: string; human: string }
export type CronsPayload = { jobs: Cron[]; external: ExternalCron[] }
export type CronPreview = { valid: boolean; human: string; next: number[]; error?: string; once?: boolean }

/* ---------------------------------------------------------------- Telegram */
type TelegramBot = { id: number; username: string; name: string }
type TelegramChat = { id: number; title: string; type: string }
/** Special threads have a path ('#crons', '#alerts'); session threads a session_id. */
type TelegramThread = { path: string; thread_id: number; name: string; session_id?: string }
/** simple = one chat (alerts + sessions as replies); threads = one thread per open session; mirror = threads + web turns copied. */
export type TelegramMode = 'simple' | 'threads' | 'mirror'
export type TelegramSettings = { mode: TelegramMode; notify_crons: boolean; notify_system: boolean; login_alerts: boolean; two_factor?: boolean; reply_mode: 'final' | 'progress'; thread_days: number; mirror_web: boolean }
/** what Claude may do there: look; + the computer's models, renders, connection; + clicks, typing, terminal */
export type DeviceMode = 'view' | 'power' | 'control'
export type DeviceOs = 'linux' | 'darwin' | 'windows' | 'android'
/** A device running Harness Link (api/devices.py): its record + what its connection says now. */
export type Device = {
  id: string
  name: string
  os: DeviceOs
  os_name: string
  kind: 'desktop' | 'android'
  arch: string
  version: string
  created: number
  last_seen: number
  /** false: it paired with a code and waits for the user's Accept / Refuse */
  confirmed: boolean
  /** view: Claude looks and guides; control: it clicks and types */
  mode: DeviceMode
  /** ["*"] every project and agent, else "project:<name>" / "agent:<path>" */
  scope: string[]
  caps: string[]
  screen: { w: number; h: number; scale?: number } | null
  note: string
  ip: string
  online: boolean
  paused: boolean
  /** the person has it (live view) */
  human: boolean
  /** Claude acted on it in the last seconds */
  claude: boolean
  used_by: { session: string; owner: string; at: number } | null
  watched: boolean
  /** connections of the Harness Browser going out through it now, and the last one (a browser exit) */
  relay?: { open: number; at: number | null } | null
  hello: { v: string; os: string; arch: string; caps: string[]; screen: { w: number; h: number; scale?: number } | null; note: string; screens?: DeviceScreen[]; display?: number | null; allow?: DeviceFunction[] | null; models?: { name: string; port: number }[] } | null
  /** each function with both keys: on, off in Harness, off on the device, or too old an app */
  function_states?: Record<DeviceFunction, DeviceFunctionState>
  /** the screen chosen (index in hello.screens), -1 / absent = the main one */
  display?: number
  /** the screens as the app last described them (kept while it is offline) */
  screens?: DeviceScreen[]
}
export type DeviceFunction = 'screen' | 'browser' | 'models' | 'compute' | 'terminal'
export type DeviceFunctionState = 'on' | 'harness_off' | 'device_off' | 'unsupported'
type DeviceScreen = { i: number; name: string; w: number; h: number; main: boolean }
export type DeviceAsk = { id: string; session: string; owner: string; device: string; device_name: string; message: string; at: number; expires: number; status: string; note?: string; /** a secret request: the value typed goes to the Keys vault under this name */ key?: string; key_exists?: boolean; saved?: boolean }
export type DeviceAction = { at: number; device: string; tool: string; args: Record<string, string>; ok: boolean; ms: number; session: string; owner: string; error?: string }
export type DevicesStatus = {
  feature: boolean
  /** download targets this server can hand out (linux-amd64, …, android) */
  available: string[]
  latest: string
  devices: Device[]
  invites: { os: string; expires_at: number }[]
  asks: DeviceAsk[]
  actions: DeviceAction[]
}
export type DeviceInvite = {
  code: string
  os: string
  expires_at: number
  expires_in: number
  server: string
  commands: { sh: string; ps1: string }
  /** the phone's page (QR code) */
  link: string
  deeplink: string
  downloads: Record<string, string>
}
export type SessionDevices = { using: { id: string; name: string; os: DeviceOs; online: boolean; human: boolean; at: number }[]; asks: DeviceAsk[] }

/* ---------------------------------------------------------------- Messaging (apps besides Telegram) */
export type MessagingId = 'whatsapp' | 'discord' | 'slack' | 'signal' | 'teams' | 'matrix' | 'line' | 'wechat' | (string & {})
export type MessagingNotifyKind = 'alerts' | 'crons' | 'system' | 'agents'
/** One field of an app's setup form (server: maxxing/messaging/base.py Field). `set`: a value is stored (secrets
 *  are never sent back: an empty field keeps it). */
export type MessagingField = { key: string; label: string; secret: boolean; required: boolean; placeholder: string; help: string; kind: 'text' | 'password' | 'select' | 'textarea' | 'bool' | string; options: string[]; set: boolean }
export type MessagingLink = { code: string; expires: number }
export type MessagingApp = {
  id: MessagingId
  name: string
  enabled: boolean
  linked: boolean
  home_name: string
  /** simple = one conversation; threads = a place (channel, room, group or thread) per session, kept in sync with the
   *  web UI; mirror = threads + the turns made elsewhere copied there (apps without places: into the conversation). */
  mode: MessagingMode
  notify: Partial<Record<MessagingNotifyKind, boolean>>
  two_factor: boolean
  options: Record<string, unknown>
  link: MessagingLink | null
  fields: MessagingField[]
  configured: boolean
  running?: boolean
  health?: { ok: boolean; error: string; seen: number } | null
  webhook?: boolean
  docs?: string
  /** What the setup screen shows (keys vary per app: webhook_url, steps, qr, state, manifest...). */
  setup?: Record<string, unknown>
  /** rooms: a place is a channel / room / group of its own, else a thread of the home conversation. */
  caps: Partial<{ threads: boolean; rooms: boolean; buttons: boolean; edit: boolean; voice_out: boolean }>
  /** The last pass of the session sync failed (missing permission, server not found...): empty when it went well. */
  sync_error?: string
  error?: string
}
export type MessagingMode = 'simple' | 'threads' | 'mirror'
export type MessagingSettingsBody = { mode?: MessagingMode; notify?: Partial<Record<MessagingNotifyKind, boolean>>; options?: Record<string, unknown>; two_factor?: boolean; enabled?: boolean }
export type MessagingSetupResult = { ok: boolean; info: Record<string, unknown>; app: MessagingApp }

export type TelegramStatus = {
  configured: boolean
  running: boolean
  bot: TelegramBot | null
  chat: TelegramChat | null
  topics_enabled: boolean
  mode: TelegramMode
  threads: TelegramThread[]
  /** Agents with the Telegram option: their own thread, in every mode. */
  agent_threads?: { path: string; thread_id: number; name: string }[]
  settings: TelegramSettings
  /** A link code is pending (/start <code>). */
  linking: boolean
  /** The last link code (pending or expired), kept by the server: the page can be left and opened again. */
  link?: TelegramLink | null
  /** Error of the poller (getUpdates), cleared by its next success. `token_rejected` = 401, the poller stopped. */
  poll_error?: string | null
  poll_error_code?: 'token_rejected' | 'conflict' | 'unreachable' | null
  /** Error of the last thread sync. */
  sync_error?: string | null
  /** Threads are off for this bot (BotFather "Threaded Mode"): everything goes to the main chat. Not an error. */
  topics_notice?: string | null
  /** Last successful getUpdates (Unix seconds) and its age in seconds. */
  last_poll_ok?: number | null
  last_poll_age?: number | null
  /** Older field: poll_error or sync_error. */
  last_error: string | null
}
export type TelegramLink = { code: string; deep_link: string; expires_at: number; expires_in: number; expired: boolean }
export type TelegramTokenResult = { ok: boolean; bot?: TelegramBot; error?: string }
export type TelegramLinkStart = { code: string; deep_link: string; expires_at: number; expires_in: number }
export type TelegramLinkState = { linked: boolean; chat: TelegramChat | null; pending?: TelegramLink | null }
export type TelegramSyncResult = { created: number; deleted?: number; topics_enabled: boolean; error: string | null; notice?: string | null }
export type TelegramTestResult = {
  ok: boolean
  sent: boolean
  poller: { running: boolean; last_poll_ok: number | null; last_poll_age: number | null; error: string | null; error_code: string | null }
  webhook: { url: string; pending_updates: number; last_error: string | null } | null
  problems: string[]
}

/* ---------------------------------------------------------------- Backup */
export type BackupRun = { at: number; ok: boolean; commit: string | null; files: number; changed?: number; error: string | null; code?: string; duration_s?: number }
export type BackupStatus = {
  configured: boolean
  repo: string | null
  private: boolean | null
  schedule: string
  include: string[]
  /** CLAUDE.md / memory.md globs, always included. */
  always: string[]
  last: BackupRun | null
}
export type BackupConfigBody = { repo: string; token: string; create?: boolean }
export type BackupConfigResult = { ok: boolean; private: boolean; created?: boolean; warning?: string; error?: string }
export type BackupSettingsBody = { schedule?: string; include?: string[] }
export type BackupRunResult = {
  ok: boolean
  commit: string | null
  files: number
  changed?: number
  error?: string
  code?: string
  leaks?: { file: string; kinds: string[] }[]
}
export type BackupRestoreResult = { ok: boolean; files: number; restored: string[]; unchanged: number; crons: boolean; trash: string }

/* ---------------------------------------------------------------- Profile (pseudo) */
export type ProfileColor = 'clay' | 'blue' | 'violet' | 'green' | 'amber' | 'rose' | 'teal' | 'zinc'
/** `photo`: version of the profile photo ("" = none); `photo_url`: where to show it (wins over emoji and initials). */
export type Profile = { name: string; color: ProfileColor | ''; emoji: string; photo?: string; photo_url?: string }
/** Saying hello to the authors (all optional): anonymous counter, email (+ product news). */
export type RegisterState = { count: boolean; /** MAXXING_NO_TELEMETRY / DO_NOT_TRACK set on the server: counter off whatever `count`. */ count_blocked: boolean; email: string; news: boolean; asked: boolean; registered: boolean; error: string; synced_at: number }

/* ---------------------------------------------------------------- Settings & secrets */
export type Settings = {
  timezone: string
  language: Language
  public_url: string
  files_root: string
  presentation_default?: boolean
  /** Settings -> Usage: $ per day for the whole server (0 = no budget); once reached, scheduled jobs and agents wait for the next day */
  daily_budget_usd?: number
  /** ...and once reached, your own messages and "Run now" stop too (default off) */
  daily_budget_hard?: boolean
  limit_retry?: boolean
  /** Settings -> Providers: a usage limit switches to another subscription account of the engine (default off) */
  account_auto_switch?: boolean
  limit_retry_delay_s?: number
  session_limit_retry?: boolean
  /** Settings -> Usage -> Alerts: today costs this many times a usual day (0 = off); one turn costs at least this (0 = off); most tools of a turn failed */
  alert_spend_factor?: number
  alert_turn_usd?: number
  alert_tool_errors?: boolean
  /** ...a window of the Claude plan (5 hours, 7 days) is this % used (0 = off, default 80) */
  plan_alert_pct?: number
  usage_widget: boolean
  /** Settings -> Features: the Tasks page (/tasks), its sidebar entry and dashboard widget (off when new) */
  tasks_page?: boolean
  /** Settings -> Features: the Git & GitHub page (/git) and its sidebar entry */
  git_page: boolean
  /** Settings -> Features -> Sessions -> Code mode: the terminal (read-only here: POST /api/term/enable with the password, /disable). */
  code_mode?: boolean
  /** Settings -> Features: the Infra page (/infra) and its sidebar entry */
  infra_page: boolean
  /** Settings -> Features: the Team page (/team, chats between people) and its sidebar entry */
  team_page?: boolean
  /** Settings -> Features: the Agents page (/agents, lasting roles of a topic with triggers) and the agent rows of the tree */
  agents_page?: boolean
  /** Settings -> Features (beta): Maxxing mode on the Sessions page (its switch, meter and Alt+M) */
  maxxing_mode?: boolean
  /** Settings -> Features: the E-mail page (/mail) and its sidebar entry */
  mail_page?: boolean
  /** Settings -> System: CPU priorities (the UI first, then turns, then jobs and `maxxing heavy`), default on */
  cpu_priorities?: boolean
  /** Sidebar pages in the order the user dragged them (routes, e.g. "/sessions"); empty = the default order. */
  sidebar_order?: string[]
  /** Apps panel: pages taken off the sidebar (routes), still opened from the panel. */
  sidebar_hidden?: string[]
  sidebar_added?: string[]
  /** Apps panel: its groups (a title, apps in order: /files, /x/<id>); [] = the default layout. */
  apps_layout?: AppGroup[]
  /** Apps panel: the icon the user gave an app (route -> NamedIcon name or emoji), shown everywhere. */
  app_icons?: Record<string, string>
  nav_badges_hidden?: string[]   // Settings -> Features -> Badges: sidebar pages whose counter badge is off
  /** Settings -> Features: the Harness Browser (each topic / agent may then be let use it) */
  browser_feature?: boolean
  /** Settings -> Features: Devices (Claude uses the person's computers and phones running Harness Link) */
  devices_feature?: boolean
  local_models_feature?: boolean
  /** Settings -> Features: Accounts (the Hub: one container and one Harness per account, /accounts) */
  accounts_feature?: boolean
  /** This Harness is an account of a Hub: what its organization decides (read-only, null on an installation of its own) */
  managed?: Managed | null
  /** Settings -> Features: Jarvis (one assistant who runs Harness: /jarvis) */
  jarvis_feature?: boolean
  /** Settings -> Features: the sidebar Screenshot button (a PNG of a part of the page, downloaded) */
  screenshot_button?: boolean
  /** memory-compaction line limit per memory.md (0 = none). */
  memory_max_lines: number
  /** Archived sessions untouched for this many days go to the trash on the nightly pass (0 = never, default 90). */
  archive_keep_days: number
  /** Parts of the line under each answer that are hidden (every browser of the installation). */
  result_line_hidden?: ResultField[]
  /** Settings -> About: hide the donation links of What's new and Feedback (every browser). */
  donation_hidden?: boolean
}
export type ResultField = 'model' | 'duration' | 'cost' | 'tokens' | 'cache'

/* ---------------------------------------------------------------- Memory, stats, changelog */
type MemoryFile = { path: string; level: 'global' | 'project' | 'topic' | 'agent'; lines: number; bytes: number; over: boolean; heavy?: boolean; modified?: number }
export type MemoryReviewAction = 'accept' | 'refuse' | 'undo'
/** One thing the memory review wrote (`applied`) or proposes (`new`): a bullet of a memory.md, or a skill. */
export type MemoryReviewItem = {
  id: string
  state: 'new' | 'applied'
  level: 'global' | 'project' | 'topic' | 'agent' | 'skill'
  action: 'add' | 'replace' | 'remove'
  at: number
  text: string
  old: string
  why: string
  file: string
  auto: boolean
  session: { id: string; title: string; path: string } | null
  can: MemoryReviewAction[]
}
export type MemoryReview = { mode: 'auto' | 'ask' | 'off'; items: MemoryReviewItem[] }
export type MemoryInfo = { max_lines: number; max_bytes?: number; files: MemoryFile[] }
export type TokenCounts = { input: number; output: number; cache_read: number; cache_write: number; total: number; cost_usd: number; turns: number; sessions: number }
export type TokenStats = {
  totals: TokenCounts
  projects: (TokenCounts & { name: string })[]
  topics: (TokenCounts & { path: string })[]
  /** One row per agent folder (what `topics` counts for it), with its own last 30 days. */
  agents?: (TokenCounts & { path: string; name: string; label: string; days: { date: string; tokens: number; cost_usd: number }[] })[]
  sessions: (Omit<TokenCounts, 'sessions'> & { id: string; title: string; path: string; archived: boolean; updated: number })[]
  /** What each engine used (Claude Code, OpenCode...): tokens, cost, sessions that used it. */
  engines?: { engine: string; label: string; total: number; cost_usd: number; sessions: number }[]
  /** Who paid: a subscription (`kind` subscription: the value at the API price, paid by the plan) or a key provider
   *  (`kind` key: the real cost of its key, `key` = the vault entry used); `kind` "" = not known. */
  billing?: { id: string; label: string; kind: 'subscription' | 'key' | ''; plan?: boolean; key: string; total: number; cost_usd: number; sessions: number }[]
  days: { date: string; tokens: number; cost_usd: number }[]
  /** Recent turns: median seconds until Claude Code's first event (start) and its first answer. */
  latency?: { start_s: number | null; first_answer_s: number | null; turns: number }
  /** The server's day (YYYY-MM-DD, Harness time zone) and the period asked (`from` / `to`), null = every day. */
  today?: string
  period?: { from: string; to: string } | null
  at: number
}
export type ChangelogEntry = { version: string; label: string; current: boolean; body: string }
export type Changelog = { version: string; entries: ChangelogEntry[] }
/** A key's health check (keychecks.py): a command run with the key as $NAME, once a day by the server. */
export type SecretCheck = { command: string; at: number | null; ok: boolean | null; out: string }
export type Secret = { name: string; note: string; expose: boolean; /** projects / topics the key is given to; [] = every topic */ topics?: string[]; updated: number; preview: string; check?: SecretCheck | null }
/** A file of the Keys vault: only its description, the content never reaches the browser. */
export type SecretFile = { name: string; filename: string; size: number; sha256: string; note: string; expose: boolean; topics?: string[]; updated: number }
export type SecretFilePutBody = { file?: File; note?: string; expose?: boolean; topics?: string[]; create?: boolean }
export type SecretPutBody = { value?: string; note?: string; expose?: boolean; topics?: string[]; create?: boolean }

/* ---------------------------------------------------------------- System */
/** `seen`: marked as seen - it does not count in the sidebar until it changes or for 24 h. */
/** `text`: one short sentence; `detail`: the rest (a raw error, what to do), folded under it. */
export type HealthIssue = { level: 'info' | 'warn' | 'error'; code: string; text: string; detail?: string; id?: string; seen?: boolean }
export type Health = {
  ok: boolean
  issues: HealthIssue[]
  /** null when the server could not read /proc/stat */
  cpu_pct: number | null
  /** `some` line of /proc/pressure/cpu: share of time programs waited for the processor (null without PSI) */
  cpu_pressure?: CpuPressure | null
  /** pressure avg10 >= 20 %: the CPU meter says "waiting" */
  cpu_waiting?: boolean
  load: number[]
  mem: { total: number; avail: number }
  disk: { total: number; free: number; pct: number }
  uptime_s: number
  claude_auth: boolean
  claude_auth_error?: string | null
  claude_checked_at?: number | null
  backup_age_h: number | null
  failed_logins_1h: number
  at: number
}
type CpuPressure = { avg10: number; avg60: number; avg300: number }
type CpuLevel = 'live' | 'normal' | 'background' | 'other'
type CpuKind = 'harness' | 'session' | 'agent' | 'heavy' | 'job' | 'browser' | 'docker' | 'other'
/** GET /api/system/cpu: CPU priorities and the units that use the processor most (`maxxing/cpu.py`). */
export type CpuSnapshot = {
  enabled: boolean
  pressure: CpuPressure | null
  waiting: boolean
  top: { unit: string; kind: CpuKind; name: string; label: string; level: CpuLevel; pct: number }[]
  at: number
}
export type Service = { name: string; label: string; active: boolean; enabled: boolean; since: number | null; state: string }
export type ServiceAction = 'start' | 'stop' | 'restart'
export type LogsPayload = { lines: string[]; /** a search only: lines that match, journal lines read, and whether the journal held more than was read */ matched?: number; scanned?: number; truncated?: boolean }
export type LogFilters = { since: string; level: string; q: string }
/** GET /metrics (Prometheus): its switch; `token` only in the answer that created it. */
export type MetricsStatus = { enabled: boolean; has_token: boolean; url: string; token?: string | null }
/** What a turn did (GET /api/sessions/{id}/turns): see docs/dev/API.md. */
export type TurnInfo = {
  n: number; at: number | null; prompt: string; state: 'done' | 'failed' | 'stopped' | 'timed_out' | 'running'; duration_s: number | null
  cost_usd: number | null; model: string; tokens: { input: number; output: number; cache_read: number; cache_write: number }; total_tokens: number
  model_calls: number; tool_calls: number; errors: number
}
export type TurnStep =
  | { kind: 'model'; at: number | null; model: string; context: number; cache_read: number; cache_write: number; text_chars: number; thinking: boolean; sub: boolean }
  | { kind: 'tool'; at: number | null; name: string; summary: string; duration_s: number | null; error: boolean; done: boolean; sub: boolean }
  | { kind: 'note'; at: number | null; level: string; text: string }
export type TurnDetail = TurnInfo & { steps: TurnStep[]; steps_dropped: number }
export type VersionInfo = {
  /** An account of a Hub: its organization updates it (no Update button). */
  managed?: boolean
  version: string
  commit: string
  latest_commit: string | null
  behind: number | null
  checking?: boolean
  checked_at?: number | null
  /** Changes made to the product code on this server (kept as local commits, carried over by updates). */
  custom?: { count: number; titles: string[]; dirty: number; rebase: boolean }
  /** Last update stopped: customizations conflict, or the new version did not start (rolled back). */
  pending?: { at: number; reason: 'conflict' | 'health' | 'dependencies' | string; target_version?: string; conflicts?: string[] } | null
  /** Installs from before 2.0.0a87 (code of a signed archive): `enabled` until they move to the git repository. */
  license?: { enabled: boolean; moved_to_git?: number | null; move_error?: string | null }
  /** Last verification (after an update, or on demand): extensions load, customization checks pass. */
  report?: { at: number; version: string; ok: boolean; problems: number } | null
  /** Last update seen by the restarted server; notes_session = the Harness session applying its upgrade notes. */
  after?: { to: string; at: number; notes_session?: string | null; notes_path?: string | null; done?: boolean } | null
  /** Automatic update while nobody is on the interface (`auto_update`, default off). */
  auto_update?: {
    enabled: boolean
    tried?: { target: string; version?: string; at: number } | null
    last_check?: { at: number; verdict: string } | null
    /** What its last pass decided (`result`: started, busy, up_to_date, needs_review...; `why`: what a busy server waits for). */
    last?: { at: number; result: string; why?: string } | null
  }
}
export type PreflightCustom = {
  id: string
  title: string
  why: string
  files: string[]
  /** ok = carries over · review = carries over on code that changed · included = now in the product · conflict */
  status: 'ok' | 'review' | 'included' | 'conflict' | 'unknown'
  conflicts: string[]
  overlap: string[]
}
/** GET /api/system/update/preflight: the next update simulated on a throw-away copy of the code. */
export type Preflight = {
  ok: boolean
  verdict: 'up_to_date' | 'simple' | 'adapt' | 'unavailable'
  current: string
  latest: string
  behind: number
  customs: PreflightCustom[]
  unsaved: string[]
  unsaved_overlap?: string[]
  web_changes: string[]
  /** the customized web UI built on the new version (only when a customization changes it) */
  ui_build?: { status: 'ok' | 'failed' | 'unchecked' | 'pending'; reason?: 'never_built' | 'tools_changed'; error: string; seconds?: number }
  extensions: { id: string; name: string; api: number; reason: string }[]
  notes: { version: string }[]
}
export type UpdateReport = {
  at: number
  version: string
  ok: boolean
  problems: number
  extensions: { id: string; name: string; type: string; ok: boolean; error: string; skipped?: boolean }[]
  checks: { id: string; title: string; check: string; ok: boolean; output: string }[]
}
export type UsageWindow = { pct: number | null; resets_at: number | null }
export type UsagePayload = {
  available: boolean
  five_hour: UsageWindow | null
  seven_day: UsageWindow | null
  /** "Pro", "Max", "Ultra"... (Max 20x is "Ultra" since 2026-10-31); null when the sign-in does not tell. A verified
   *  Ultra account has no 5-hour window: five_hour is then null. */
  plan?: string | null
  /** disabled | no_oauth_credentials | api_key | rate_limited | http_<status> | <exception name> */
  reason?: string
  /** "turn": read in the last turn's rate_limit_event (no call), at `seen_at` (Unix seconds). */
  source?: 'turn'
  seen_at?: number
  stale?: string | boolean
  /** Rate limited: no new reading before this time (Unix seconds). */
  retry_at?: number
  /** The active engine and what pays its default model: provider "claude" = the plan above; "openrouter" = the credits
   *  of its key (`quota`, dollars). */
  engine?: { id: string; label: string; model: string; provider: string; provider_label: string; plan_usage?: { windows: (UsageWindow & { minutes: number | null })[]; plan: string; seen_at: number } | null; quota: { used: number; limit: number | null; remaining: number | null } | null }
}

/* ---------------------------------------------------------------- Docs */
export type DocMeta = { slug: string; title: string; section: string; order: number }
export type DocPage = { slug: string; title: string; markdown: string }

/* ---------------------------------------------------------------- Dashboard & extensions */
export type StatBlock = {
  type: 'stat'
  label: string
  value: string | number
  hint?: string
  delta?: string | number
  tone?: Tone
  /** lucide name: a `stats` row where one stat has an icon is drawn as tiles */
  icon?: string
  /** a pulsing dot before the label */
  live?: boolean
  /** the last values, oldest first: a small curve (or bars) */
  spark?: number[]
  spark_kind?: 'line' | 'bar'
}
/** A round chip: emoji, else up to 2 letters of text, tinted with color ("hue/chroma", a task colour name or #rrggbb). */
export type ListAvatar = { emoji?: string; text?: string; color?: string | null }
export type ListItem = {
  title: string
  subtitle?: string
  /** a short path drawn "a › b" instead of subtitle */
  crumbs?: string[] | null
  value?: string | number
  href?: string
  status?: Tone | null
  /** lucide name (NamedIcon), preferred */
  icon?: string
  emoji?: string
  avatar?: ListAvatar | null
  /** a pill on the right instead of value; live = animated (running) */
  badge?: { text: string; tone?: Tone | null; live?: boolean } | null
  /** 1-3 small bars (a priority) */
  level?: number
}
export type RingItem = { label: string; value: number; max: number; hint?: string | null; unit?: string; format?: 'percent' | 'fraction'; tone?: Tone | null; spark?: number[] }
export type Block =
  | StatBlock
  | { type: 'stats'; items: Omit<StatBlock, 'type'>[] }
  | {
      type: 'list'
      items: ListItem[]
      empty?: string
      /** tiles side by side (2-3 per row) instead of rows: shortcuts, examples */
      grid?: boolean
    }
  | { type: 'chart'; kind: 'bar' | 'line'; series: { name: string; points: [number | string, number][] }[]; unit?: string }
  | { type: 'table'; columns: string[]; rows: (string | number | null)[][] }
  /** format "percent" shows value/max as "4.5 %"; otherwise "value / max unit" ("2.3 / 16.4 GB"). */
  | { type: 'progress'; label: string; value: number; max: number; hint?: string; unit?: string; format?: 'percent' | 'fraction' }
  | { type: 'markdown'; text: string }
  | { type: 'rings'; items: RingItem[]; /** a heading over the gauges (lucide icon beside it) */ title?: string; icon?: string }
  | TimelineBlock
/** Events on a time axis, one lane per row (Unix seconds). `dense` lanes draw a band instead of dots. */
type TimelineEvent = { at: number; state?: 'ok' | 'error' | 'running' | 'planned'; label?: string }
export type TimelineBlock = {
  type: 'timeline'
  start: number
  end: number
  now?: number
  lanes: { name: string; sub?: string; color?: string; dense?: boolean; href?: string; events: TimelineEvent[] }[]
  more?: string | null
}
type Card = {
  title?: string
  status?: Tone
  link?: string
  blocks: Block[]
  updated?: number
  /** HTML widget: URL of its widget.html (drawn in a sandboxed frame) and its height in px. */
  html?: string
  height?: number
}
export type Widget = {
  id: string
  title: string
  icon: string
  span: 1 | 2 | 3
  source: 'builtin' | 'extension'
  card: Card | null
  error: string | null
  /** Hidden by the layout (card is null). Listed so the edit mode can show it again. */
  hidden?: boolean
  /** Still computing when the dashboard answered: fetch it alone (GET /api/dashboard/widgets/{id}). */
  pending?: boolean
  /** With pending: `card` is the last one computed (past its TTL), shown until the new one arrives. */
  stale?: boolean
}
/** A widget placed on the desktop of the Windows layout (features/desktop): its box in pixels. */
export type DeskWidget = { id: string; x: number; y: number; w: number; h: number }
export type DashboardPayload = { widgets: Widget[] }
/** `spans`: the widths chosen by the user (columns, by widget id); absent = keep the saved ones. */
export type DashboardLayout = { order: string[]; hidden: string[]; spans?: Record<string, number> }

/** A group of the Apps panel. */
export type AppGroup = { id: string; title: string; kind: 'features' | 'extensions'; items: string[] }

export type Extension = {
  id: string
  name: string
  /** view = an extension that only brings views (agents_view) */
  type: 'widget' | 'page' | 'view'
  icon: string
  version: string
  enabled: boolean
  error: string | null
  has_api: boolean
  /** An Office view of the Agents page (manifest "agents_view" + agents-view.html), in the UI language; null without. */
  agents_view?: { name: string; icon: string } | null
  /** Page extensions: own entry in the sidebar (otherwise listed under "Extensions"). */
  pinned?: boolean
  /** place among the pinned pages of the sidebar (null when not pinned) */
  pin_order?: number | null
  /** page.js mtime (ms): version of the module URL (the browser reuses it until the file changes). */
  page_v?: number | null
}

/** A starter pack (GET /api/packs). */
export type Pack = {
  id: string
  project: string
  /** given to the project when it has none */
  emoji: string
  /** lucide name shown for the pack (NamedIcon) */
  icon: string
  title: string
  description: string
  topics: string[]
  crons: string[]
  installed: boolean
  partial: boolean
  project_exists: boolean
  /** the default projects (general, system): installing puts back what was deleted */
  basics: boolean
}
/** `project` = the project created ("ecommerce-2" when "ecommerce" exists), "" for the basics */
export type PackInstallResult = { ok: true; pack: Pack; project: string; created_files: number; jobs: string[] }

/* ---------------------------------------------------------------- Git (GET /api/git/*) */
export type GitRef = { name: string; kind: 'head' | 'branch' | 'remote' | 'tag'; current?: boolean }
export type GitCommit = { sha: string; parents: string[]; refs: GitRef[]; author: string; date: number; subject: string }
/** A clone on the server (local_repos) or the summary of a graph's repository. */
export type GitLocalRepo = {
  path: string
  name: string
  branch: string | null
  upstream: string | null
  ahead: number
  behind: number
  changed: number
  untracked: number
  last_commit: number | null
  last_subject: string
  remote: string | null
  /** "owner/name" when origin is on GitHub */
  github: string | null
  error: string | null
  /** other worktree folders of this clone (one per branch), not listed on their own */
  worktrees?: number
}
export type GitPermission = 'admin' | 'maintain' | 'push' | 'triage' | 'pull' | 'none'
export type GitHubRepo = {
  full_name: string
  owner: string
  name: string
  description: string
  private: boolean
  fork: boolean
  archived: boolean
  permission: GitPermission
  default_branch: string | null
  pushed_at: string | null
  url: string
  language: string | null
  stars: number
  open_issues: number
  /** clones of it on this server */
  local_paths: string[]
  /** vault keys that see it (names only) and the accounts behind them */
  keys: string[]
  accounts: string[]
}
type GitHubAccount = { login: string; name: string | null; avatar: string | null; keys: string[]; repos: number }
export type GitOverview = {
  root: string
  local: GitLocalRepo[]
  /** every account behind the server's GitHub tokens (any vault key holding one), merged */
  github: { connected: boolean; login: string | null; accounts: GitHubAccount[]; errors: { key: string; error: string }[]; error: string | null; repos: GitHubRepo[] }
}
type GitGraphRepo = Partial<GitLocalRepo> & {
  kind: 'local' | 'github'
  /** what to pass back as `repo`: a path or github:owner/name */
  id: string
  name: string
  branch: string | null
  github: string | null
  url?: string
  private?: boolean
  permission?: GitPermission
  description?: string
  branches?: number
  branches_shown?: number
}
export type GitGraph = { repo: GitGraphRepo; commits: GitCommit[]; truncated: boolean }
export type GitCommitDetail = {
  sha: string
  parents: string[]
  author: string
  email: string
  date: number
  message: string
  files: { path: string; additions: number | null; deletions: number | null }[]
  files_total: number
  url?: string
}
export type GitPull = { number: number; title: string; author: string | null; head: string | null; base: string | null; draft: boolean; url: string; updated: number; state?: 'open' | 'closed' | 'merged'; /** By someone who is not owner, member or collaborator. */ outside?: boolean; /** A review is asked from one of the server's GitHub accounts. */ review_me?: boolean }

/* ---------------------------------------------------------------- Infra (server/maxxing/infra) */
export type InfraKind = 'server' | 'site' | 'worker' | 'pages' | 'database' | 'bucket' | 'domain' | 'app'
export type InfraStatus = 'ok' | 'warn' | 'down' | 'unknown'
export type InfraResource = {
  id: string
  kind: InfraKind
  name: string
  /** "local" (this server), a registered server name, "cloudflare", "hostinger", a platform (vercel, netlify, supabase, github), "other" */
  location: string
  provider: string
  urls: string[]
  status: InfraStatus
  status_detail: string
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  details: Record<string, any>
  links: string[]
  project: string | null
  note: string
  hidden: boolean
  declared: boolean
  missing: boolean
}
export type InfraSource = {
  connected: boolean
  key: string | null
  error?: string | null
  sections?: Record<string, string | null>
  /** hosting platforms (server/maxxing/infra/platforms.py) */
  label?: string
  beta?: boolean
  token_url?: string
  keys?: string[]
}
export type InfraView = {
  enabled: boolean
  refreshing: boolean
  error: string | null
  generated_at: number | null
  took_ms: number | null
  harness_host: string | null
  sources: { servers?: Record<string, { ok: boolean; error: string | null; took_ms: number | null }>; cloudflare?: InfraSource; hostinger?: InfraSource } & Partial<
    Record<'vercel' | 'netlify' | 'supabase' | 'github', InfraSource>
  >
  resources: InfraResource[]
  servers: { name: string; label?: string; host: string; user: string; port: number; note: string }[]
  refresh_min?: number
}

// ---- E-mail page (server/maxxing/mail, docs/dev/API.md#mail)
export type MailTls = 'ssl' | 'starttls' | 'none'
export type MailAccount = {
  id: string
  label: string
  address: string
  name: string
  username: string
  imap_host: string
  imap_port: number
  imap_tls: MailTls
  smtp_host: string
  smtp_port: number
  smtp_tls: MailTls
  signature: string
  password_key: string
  has_password: boolean
  created?: number
  smtp_checked?: number
  /** recipients sent to today, and the daily cap (`mail_send_per_day`) */
  sent_today?: number
  send_per_day?: number
  /** minutes between two checks for new mail (5, 10, 30 or 60) */
  poll_min?: MailPollMin
  last_check?: MailCheck | null
  /** the agents that may use this mailbox (their grant) */
  agents?: MailAgentGrant[]
  /** messages written by agents waiting for the owner's OK */
  waiting?: number
  /** servers whose Authentication-Results are trusted (empty = automatic) */
  auth_servers?: string[]
  /** who checks the senders: the owner's servers, a known provider, one found but not confirmed, nobody */
  sender_check?: MailSenderCheck
}
export type MailSenderCheck = { state: 'owner' | 'auto' | 'detected' | 'none'; server: string }
export type MailPollMin = 5 | 10 | 30 | 60
type MailCheck = { at: number; ok: boolean; error: string }
export type MailRight = 'read' | 'draft' | 'move' | 'mark' | 'send'
export type MailApproveSend = 'always' | 'new' | 'never'
export type MailTrigger = { enabled: boolean; folder: string; subject: string; senders: string[]; prompt: string }
/** An agent's access to one mailbox (agent.json `mail`): nothing by default. `senders` empty = all mail; else only
 *  mail whose sender the provider checked, and the agent writes only to them. */
export type MailGrant = { account: string; rights: MailRight[]; senders: string[]; approve_send: MailApproveSend; trigger: MailTrigger | null }
/** A grant as sent (POST / PATCH /api/agents): the server fills the trigger's missing fields. */
type MailGrantInput = Omit<MailGrant, 'trigger'> & { trigger: Partial<MailTrigger> | null }
type MailAgentGrant = Omit<MailGrant, 'account'> & { agent: string; name: string; avatar: AgentAvatar | null; enabled: boolean }
/** What an agent did with a message (mail.db, never written to the mailbox), oldest first. */
export type MailSeenBy = { agent: string; at: number; what: string; detail: string; name: string; avatar: AgentAvatar | null; exists: boolean }
export type MailRefreshResult = { account: string; ok: boolean; error?: string; new: number; started: number }
/** GET /api/mail/all: the newest mails of every mailbox, as the last checks saw them. */
export type MailAllRow = {
  account: string
  address: string
  folder: string
  uid: number
  message_id: string
  from: MailAddress
  from_verified: boolean
  subject: string
  date: number | null
  snippet: string
  seen: boolean
  attachments: boolean
  seen_by: MailSeenBy[]
}
export type MailAll = { messages: MailAllRow[]; checks: Record<string, MailCheck | null> }
/** A message written by an agent, waiting for the owner's OK (GET /api/mail/outbox). */
export type MailOutboxItem = {
  id: string
  account: string
  agent: string
  agent_name: string
  avatar: AgentAvatar | null
  at: number
  to: string[]
  cc: string[]
  /** hidden copies: shown to the owner before the send like the others */
  bcc?: string[]
  subject: string
  text: string
  /** longer than what the page gets: never sent from the outbox (open the draft) */
  text_cut?: boolean
  files: { name: string; type: string; size: number }[]
  draft: { folder: string; uid: number } | null
  why: string
  event_id: string | null
  note: string
}
type MailServerSettings = Pick<MailAccount, 'imap_host' | 'imap_port' | 'imap_tls' | 'smtp_host' | 'smtp_port' | 'smtp_tls'>
export type MailDetect = MailServerSettings & { source: 'known' | 'mx' | 'autoconfig' | 'guess'; mx: string[] }
export type MailTest = { imap: 'ok' | 'skipped'; smtp: 'ok' | 'error' | 'skipped'; smtp_port?: number; smtp_tls?: MailTls; smtp_changed?: boolean; smtp_error?: string; smtp_code?: string }
export type MailRole = 'inbox' | 'drafts' | 'sent' | 'archive' | 'junk' | 'trash' | 'all' | 'flagged'
export type MailFolder = { name: string; role: MailRole | null; delim: string | null; unread: number | null; total: number | null }
export type MailAddress = { name: string; email: string }
export type MailSummary = {
  uid: number
  from: MailAddress
  to: MailAddress[]
  subject: string
  date: number | null
  seen: boolean
  flagged: boolean
  answered: boolean
  size: number | null
  attachments: boolean
  message_id?: string
  /** the provider checked the sender's domain (DKIM / SPF / DMARC) */
  from_verified?: boolean
  seen_by?: MailSeenBy[]
}
export type MailList = { folder: string; total: number; exists: number; page: number; size: number; messages: MailSummary[] }
export type MailAttachment = { index: number; filename: string; content_type: string; size: number }
export type MailMessage = {
  uid: number
  folder: string
  from: MailAddress
  to: MailAddress[]
  cc: MailAddress[]
  reply_to: MailAddress[]
  bcc?: MailAddress[]
  subject: string
  date: number | null
  message_id: string
  in_reply_to?: string
  references: string
  text: string | null
  html: string | null
  remote_images: boolean
  attachments: MailAttachment[]
  /** Parts past the server's limit: not listed, not downloadable. */
  attachments_more?: number
  seen: boolean
  flagged: boolean
  answered: boolean
  from_verified?: boolean
  seen_by?: MailSeenBy[]
}
export type MailComposeMode = 'reply' | 'replyall' | 'forward' | 'draft'
/** Prefilled fields of a reply / forward / draft opened again (GET /api/mail/{acc}/compose). */
export type MailCompose = {
  to: string[]
  cc: string[]
  bcc?: string[]
  subject: string
  text: string
  in_reply_to: string
  references: string
  attachments: MailAttachment[]
}
/** The JSON part of POST /api/mail/{acc}/send and /draft. */
export type MailDraft = {
  to: string[]
  cc: string[]
  bcc: string[]
  subject: string
  text: string
  in_reply_to?: string
  references?: string
  reply?: { folder: string; uid: number }
  forward?: { folder: string; uid: number; indexes: number[] }
  draft?: { folder: string; uid: number }
}
export type MailSent = { ok: boolean; message_id: string; recipients: number; refused: string[]; sent_folder: string | null }
export type MailAction = 'seen' | 'unseen' | 'flag' | 'unflag' | 'move' | 'archive' | 'trash' | 'junk' | 'inbox' | 'delete'

// ---- the Harness Browser (api/browser.py) ---------------------------------------------------------------------------
/** A project's / topic's (.maxxing.json) or an agent's (agent.json) own `browser` block: `enabled` is inherited
 *  topic -> project (an agent's never is); `profile` is an agent's choice only (else its project's). */
type BrowserSwitch = { enabled?: boolean; profile?: string }
/** Global settings (config.json -> browser; profiles and exits apart). */
export type BrowserSettings = {
  /** ask_human: Claude may ask the user to take over (captcha, sign-in); waits `wait_min` minutes */
  ask: boolean
  wait_min: number
  downloads: boolean
  /** minutes without use before a profile sleeps / a tab sleeps; tabs awake at most per profile */
  idle_min: number
  tab_sleep_min: number
  max_tabs: number
  /** profiles running at once (the oldest unused one sleeps) */
  max_active_profiles: number
  /** seconds a tool waits for a down exit before saying so */
  exit_wait_s: number
  /** the address bar's search engine */
  search: 'google' | 'duckduckgo' | 'bing'
}
/** stream = Chromium without a window + the Harness live view; vnc = a real window on a virtual screen + noVNC */
export type BrowserDisplay = 'stream' | 'vnc'
/** A profile: its own Chromium (sign-ins) and its exit. `main` always exists (name "" = "Personal");
 *  one per project (made at its first use, or when the project has agents). */
export type BrowserProfile = {
  id: string
  name: string
  /** an exit id, or "direct" (the server's address) */
  exit: string
  /** exit down: wait (default) or go out by the server's address */
  on_exit_down: 'wait' | 'vps'
  /** the project this profile is for (`projects/<name>`), "" for the others */
  project: string
}
type BrowserProfileRow = BrowserProfile & {
  state: 'starting' | 'running' | 'stopped'
  /** how it runs now (running), else how its next start runs: "vnc" = its real window (noVNC), "stream" = headless
   *  with the live view, only while this server lacks the browser's screen (no setting) */
  shown: BrowserDisplay
  tabs: number
  awake: number
  mem: number
  turns: number
  control: boolean
  asks: boolean
  /** its Chromium folder exists (sign-ins may be saved) */
  has_data: boolean
  /** a project's profile whose project was deleted */
  gone: boolean
  /** agents whose browser is on and runs on it */
  agents: number
}
export type BrowserExitKind = 'proxy' | 'tailscale' | 'wireguard' | 'device'
/** What the sites see through an exit (ip-api.com through it), its delay and speed. */
export type BrowserExitTest = {
  ok: boolean
  error?: string
  at: number
  ip?: string
  country?: string
  country_code?: string
  city?: string
  operator?: string
  asn?: string
  /** isp: a home / office provider; mobile: a phone network; hosting: a datacenter (often blocked) */
  kind?: 'isp' | 'mobile' | 'hosting'
  latency_ms?: number
  mbps?: number
}
export type BrowserExit = {
  id: string
  name: string
  type: BrowserExitKind
  url?: string
  user?: string
  node?: string
  login_server?: string
  /** device exit: the id of the device (Settings -> Devices) */
  device?: string
  state: 'up' | 'down' | 'unknown'
  since: number | null
  error: string
  latency_ms: number | null
  test: BrowserExitTest | null
  /** being checked in the background right now (someone is looking at it) */
  checking?: boolean
  /** its password / config / auth key is in the vault */
  secret: boolean
}
type TailscaleNode = { id: string; name: string; dns: string; os: string; online: boolean; active: boolean }
export type TailscaleStatus = {
  state: 'needs_setup' | 'needs_login' | 'starting' | 'no_node' | 'node_offline' | 'up'
  auth_url?: string
  account?: string
  nodes?: TailscaleNode[]
  node?: TailscaleNode | null
  /** online in the account but not offered as an exit (not approved in the Tailscale console yet) */
  unapproved?: { name: string; os: string }[]
  error?: string
}
export type BrowserTab = {
  key: string
  url: string
  title: string
  /** who opened it */
  by: { kind: 'you' | 'session' | 'agent'; sid?: string; name?: string; path?: string }
  asleep: boolean
  /** shown in the live view */
  front: boolean
  used: number
  /** the navigator it belongs to (me, agent:<path>, session:<sid>) */
  nav: string
}
/** One profile's browser (running or not), or one navigator of it (`nav`: then only its tabs, its page...). */
export type BrowserState = {
  profile: string
  nav: string | null
  state: 'starting' | 'running' | 'stopped'
  started: number | null
  last_use: number | null
  /** when it sleeps if nothing uses it (Unix seconds) */
  stops_at: number | null
  tabs: BrowserTab[]
  /** the key of the tab shown */
  front: string | null
  page: { url: string; title: string } | null
  /** the person has the tab shown */
  control: boolean
  control_by: string | null
  /** Claude acted on the tab shown a moment ago */
  busy: boolean
  /** turns using it now */
  turns: { session: string; path: string; kind: 'session' | 'agent'; nav: string }[]
  /** bytes of memory of its Chromium */
  mem: number
  /** its CPU priority now: live (watched / Claude acts) or background */
  level: '' | 'live' | 'background'
  bytes: number
  /** hosts the proxy refused lately */
  blocked: string[]
  /** an alert / confirm / prompt open on the page shown: the person answers it */
  dialog: { type: 'alert' | 'confirm' | 'prompt' | 'beforeunload'; message: string; default: string } | null
  /** the page asked for files (a file input was clicked) */
  chooser: { multiple: boolean } | null
}
export type BrowserAsk = {
  id: string
  session: string
  owner: string
  profile?: string
  reason: string
  what: 'captcha' | 'sign_in' | 'code' | 'payment' | 'consent' | 'other'
  at: number
  expires: number
  status: 'pending' | 'done' | 'skip' | 'timeout' | 'expired'
}
type BrowserAction = {
  at: number
  session: string
  tool: string
  args: Record<string, unknown>
  ok: boolean
  ms?: number
  page?: string
  refused?: string
}
/** A turn stopped because its profile's exit went down (the session's card). */
type BrowserWaiter = { session: string; owner: string; exit: string; profile: string; at: number; resume: boolean }
/** A navigator = a window of tabs in a profile's Chromium: the person's ("me"), an agent's (lasting), a session's
 *  (temporary). Several may share a profile (its sign-ins); each sees only its own tabs. */
export type BrowserNavigator = {
  id: string
  kind: 'person' | 'agent' | 'session'
  /** the person's name for it, the agent's name, the session's title */
  name: string
  path?: string
  session?: string
  /** the profile it uses (null: an agent whose profile is gone) */
  profile: string | null
  running: boolean
  tabs: number
  awake: number
  page: { url: string; title: string } | null
  /** the person has its tab shown */
  control: boolean
  /** a live view shows it now */
  watched: boolean
  turns: number
  used: number
}
export type BrowserStatus = {
  feature: boolean
  navigators: BrowserNavigator[]
  settings: BrowserSettings
  available: { ok: boolean; missing: string[] }
  /** the browser's screen on this server (Xvfb, x11vnc, noVNC): missing = headless with the live view, Install offered */
  vnc: { ok: boolean; missing: string[] }
  /** the exits' tools are on this server */
  tools: { tailscale: boolean; wireguard: boolean }
  setup: { running: boolean; log: string[]; error: string | null; screen_error?: string | null }
  profiles: BrowserProfileRow[]
  exits: BrowserExit[]
  direct: { test: BrowserExitTest | null; checking?: boolean }
  /** turns: session id -> the profile it uses now */
  summary: { running: string[]; mem: number; turns: Record<string, string>; /** When each session's current use of the browser began (absent before this version). */ since?: Record<string, number>; tabs: Record<string, number>; cap: number; server_used: number; server_total: number; level: 'ok' | 'warn' | 'critical' }
  asks: BrowserAsk[]
  waiting: BrowserWaiter[]
}
/** A line of a profile's journal of temporary navigators (a session's): its sites, when, how much. */
export type BrowserSessionLine = {
  session: string
  title: string
  path: string
  first: number
  last: number
  actions: number
  sites: string[]
  /** its tabs are still open */
  open: boolean
  turns: number
}
export type BrowserProfileView = {
  profile: BrowserProfile
  browser: BrowserState
  gone: boolean
  /** the agents' navigators on it (lasting) */
  agents: BrowserNavigator[]
  /** the person's navigator, when it is on it */
  person: BrowserNavigator[]
  /** the sessions' navigators (temporary): a journal */
  temporary: BrowserSessionLine[]
  actions: BrowserAction[]
  asks: BrowserAsk[]
}
/** A project / topic / agent and the browser: what it sets itself, what it gets and where from. */
export type BrowserOwner = {
  owner: string
  path: string
  kind: 'project' | 'topic' | 'agent'
  own: BrowserSwitch
  enabled: boolean
  profile: string
  /** the owner that set it ("" = the default) */
  from: { enabled: string; profile: string }
  feature: boolean
  /** what it would get without its own block (its parent's) */
  inherited: { enabled: boolean; profile: string; from: { enabled: string; profile: string } } | null
  chain: string[]
  exit: BrowserExit | null
  /** its project (`projects/<name>`) and that project's profile ("" while never made) */
  project: string
  project_profile: string
  /** a sandboxed agent's domains (the only sites its browser opens); null = any public site */
  sites: string[] | null
  asks: BrowserAsk[]
}

/** Settings -> System -> Disk space (GET /api/system/cleanup): what Harness can free by itself, measured only. */
export type CleanupPartId = 'leftovers' | 'caches' | 'journal' | 'apt' | 'previews' | 'trash'
interface CleanupPart {
  id: CleanupPartId
  bytes: number
  /** ticked when the dialog opens (the trash never is: what is in it can still be restored) */
  default: boolean
  items: { path: string; why: string; bytes: number }[]
}
export interface CleanupScan {
  parts: CleanupPart[]
  disk: { total: number; free: number; pct: number }
}
export interface CleanupResult {
  freed: number
  parts: { id: CleanupPartId; freed: number; error?: string }[]
  disk: { total: number; free: number; pct: number }
}

/* ---------------------------------------------------------------- Jarvis (Settings -> Features -> jarvis_feature) */
type JarvisWorkState = 'running' | 'replied' | 'failed' | 'closed'
/** One piece of work Jarvis handed to a session (server jarvis.py work board). */
/** Who sent a message from another session's turn (log line `from`). */
/** Who sent a message the owner did not type (runner._sender): drawn as a folded card (MessageCard). */
export type MessageFromKind = 'session' | 'agent' | 'cron' | 'feed' | 'mail' | 'group' | 'manual' | 'cli' | 'github' | 'system'
export interface MessageFrom {
  kind: MessageFromKind
  /** the session that sent it (kind session / agent) */
  session?: string
  /** its name: session title, agent, job, group, or what asked for a run */
  title?: string
  /** the sender's path (topic, agent, group) */
  path?: string
  /** reports of Jarvis's work board read in this message */
  reports?: { id: number; outcome: 'done' | 'asks' | 'failed' }[]
}
export interface JarvisWork {
  id: number
  session: string
  path: string
  title: string
  brief: string
  state: JarvisWorkState
  created: number
  updated: number
  result: string
  cost: number
  /** its last answer ends on a question: it waits for the owner */
  question: boolean
  turns: number
  /** closed and its session archived by Harness (one Jarvis started, where the owner never wrote) */
  archived?: boolean
  /** why Jarvis started a new session although the topic had ones that could take the work */
  fresh?: string
}
export interface JarvisSettings {
  model: string
  dream_model: string
  root: boolean
  ask_first: boolean
  internals: boolean
  daily: boolean
  brief: string
  dream: string
  /** its conversation is summarized past this context; 0 = as every session */
  compact_tokens: number
  /** its answers on Telegram: the brief, questions and failures (important), every answer (all), none (off) */
  telegram: 'off' | 'important' | 'all'
  /** new work on the same subject continues a recent session of the topic */
  reuse: boolean
  /** closed work: its session is archived when Jarvis started it and the owner never wrote in it */
  archive_done: boolean
}
export interface JarvisStatus {
  on: boolean
  path: string
  session: Session | null
  settings: JarvisSettings
  last_brief: string
  last_dream: string
  work: JarvisWork[]
  open: number
  asks: number
  conversations: { id: string; title: string; updated: number; state: string; current: boolean }[]
}

/** Engines (GET /api/engines): the capability matrix and each engine's state. */
/** `beta`: a secondary engine (what differs from Claude Code is declared); `preview` is its old name. */
export type EngineStatus = 'ready' | 'beta' | 'preview' | 'planned'
export type Engine = {
  id: string
  label: string
  vendor: string
  status: EngineStatus
  auth: ('subscription' | 'api_key')[]
  resume: boolean
  steer: boolean
  inject: boolean
  aside: boolean
  plan_mode: boolean
  approvals: boolean
  modes: string[]
  sandbox: 'native' | 'none'
  /** Deny rules and "Protect the secrets": `native` = applied by the engine itself, `sandbox` = only in Sandbox mode (Harness's sandbox). */
  rules: 'native' | 'sandbox'
  memory: 'native' | 'injected'
  skills: boolean
  mcp: boolean
  cost: 'reported' | 'tokens' | 'estimated' | 'none'
  quotas: boolean
  effort: string[]
  models: 'default' | 'provider'
  images: boolean
  thinking: boolean
  agents: boolean
  oneshot: boolean
  /** The agents of a topic marked "callable from its sessions" are offered to the model. */
  subagents: boolean
  /** The model can ask the user a question with choices in the middle of a turn. */
  ask_user: boolean
  /** The voice mode can talk through it. */
  voice: boolean
  /** Providers other than its own a model may go through (`openrouter/vendor/model`). */
  via: string[]
  installed: string | boolean | null
  pinned: string | null
  settings: { model: string; small_model: string; favorites: string[] }
  /** The providers it accepts (Settings -> Providers); `connected` null = a subscription its engine signs in to. */
  providers: { id: string; label: string; kind: 'subscription' | 'key'; connected: boolean | null }[]
  key?: { provider: string; names: string[]; ok: boolean }
  needs: ('install' | 'key' | 'signin' | 'planned')[]
  /** Nothing missing: Harness can be switched to it. */
  ready: boolean
  installing: boolean
  /** signed in to its own account (Claude plan, ChatGPT plan): its subscription provider shows connected */
  signed_in?: boolean
  /** 'device': it signs in to its own subscription by device code (/api/engines/<id>/login); '' = no sign-in of its own. */
  login?: 'device' | ''
  /** It can hold several subscription accounts (/api/engines/<id>/accounts), and how many are stored. */
  accounts?: boolean
  account_count?: number
  /** What its module says of its limits (English), shown as they are after the generated lines of the box. */
  note?: string | string[]
}
/** ONE active engine for the whole of Harness; `default`: the engine of an installation that never chose. */
export type EnginesState = { active: string; default: string; engines: Engine[]; problems?: Record<string, string>; fallback?: string[] }
/** GET /api/engines/{id}/impact: what a switch to it would refuse. */
export type EngineImpact = { engine: string; plan_sessions: number; agents: number; agents_boxed: number; modes: string[]; aside: boolean }
/** GET /api/engines/models: the chat's list for the active engine (its own models, then the favourites). */
export type ChatModel = { id: string; label?: string; provider: string; base: boolean; missing: string; free: boolean; context_window?: number | null }
export type ChatModels = { engine: string; label: string; default: string; models: ChatModel[] }
/** GET /api/engines/{id}/catalog: every model it could run, by provider (favourites). */
export type EngineCatalog = { engine: string; groups: { provider: string; label: string; connected: boolean | null; models: { id: string; name: string; free: boolean }[] }[] }
/** GET /api/providers (Settings -> Providers). */
export type Provider = {
  id: string
  label: string
  kind: 'subscription' | 'key'
  /** A key provider that is a monthly plan used with its key or token (listed with the subscriptions). */
  plan?: boolean
  engines: string[]
  env?: string
  url?: string
  /** The vault entry selected for it ("" = none: never taken without being chosen). */
  key?: string
  connected?: boolean
  /** The entry named like its usual variable, offered (not selected). */
  suggested?: string
  usage?: { used: number; limit: number | null; remaining: number | null; free_tier: boolean } | null
}
export type ProvidersState = { providers: Provider[]; keys: string[] }

/** GET /api/engines/<id>/accounts (never a credential). */
export interface EngineAccounts {
  accounts: { id: string; label: string; active: boolean; limited_until: number; added: number }[]
  auto: boolean
  can_add: boolean
  pending: boolean
}

export interface EngineLogin {
  state: 'idle' | 'waiting' | 'done' | 'failed'
  url: string
  code: string
  error: string
}

// ---- Local models (api/local_models.py) ----
export interface LocalModel {
  id: string
  server: 'ollama' | 'openai' | 'harness'
  source: string
  kind: LocalKind
  size: number
  family: string
  params: string
  quant: string
  loaded: boolean | null
  /** Harness itself uses it (the dictation model chosen in Settings -> Voice, Piper for reading aloud). */
  used: boolean
  /** A text model made for code (from its name). */
  code: boolean
  /** Piper: the voices installed. */
  voices?: string[]
}
export interface LocalKey { id: string; name: string; hint: string; default: boolean; created: number; last_used: number | null }
export interface LocalServer { source: string; base: string; ok: boolean; count: number; added: boolean }
export type LocalKind = 'text' | 'vision' | 'embeddings' | 'image' | 'transcript' | 'tts' | 'video'
/** A model the Suggestions card offers (installed by a session). */
export interface LocalSuggestion { name: string; kind: LocalKind; gb: number; use: string; engine: string; fits: boolean; installed: boolean }
/** Counters of the Usage tab (api/local_models.py /usage): `in`/`out` tokens, `ms` total time, `tps` output tokens per
 * second, `audio_s` seconds heard (dictation) or spoken (voice), `chars` characters read aloud. */
export interface LocalUsageCounts { req: number; err: number; in: number; out: number; ms: number; gen_ms: number; audio_s: number; chars: number; avg_ms: number; tps: number | null }
export interface LocalUsage {
  days: number
  total: LocalUsageCounts
  per_day: (LocalUsageCounts & { date: string })[]
  models: (LocalUsageCounts & { model: string; last_day: string; callers: string[] })[]
  /** `via`: `key:<id>` (an API key: its `name`, `default`, `revoked`) or `harness` (Harness itself). */
  callers: (LocalUsageCounts & { via: string; name: string; default: boolean; revoked: boolean; models: string[] })[]
}
export interface LocalModelsStatus {
  on: boolean
  url: string
  local_url: string
  vault_key: string
  models?: LocalModel[]
  servers?: LocalServer[]
  backends?: string[]
  keys?: LocalKey[]
  machine?: { ram_gb: number; gpu: boolean; os: string; cpus: number }
  suggestions?: LocalSuggestion[]
}

// ---- Accounts (api/hub.py: the Hub; maxxing/managed.py: an account) ----
/** Features a Hub may decide for its accounts (server: managed.FEATURES). */
export type HubFeature = 'agents_page' | 'tasks_page' | 'git_page' | 'infra_page' | 'team_page' | 'mail_page' | 'browser_feature' | 'devices_feature' | 'local_models_feature' | 'jarvis_feature' | 'code_mode'
/** all: the same for every account; account: the administrator, account by account; free: each account decides. */
export type HubRuleMode = 'all' | 'account' | 'free'
export type HubRule = { mode: HubRuleMode; value: boolean }
export type HubLimits = { cpu: number; memory_gb: number; disk_gb: number }
export type Managed = { org: string; account: string; display: string; locked: Partial<Record<HubFeature, boolean>>; keys: string[]; claude: 'api_key' | 'token' | null; updates: 'hub'; brand: Brand }
export interface HubOrg {
  name: string
  domain: string
  image: string
  limits: HubLimits
  features: Record<HubFeature, HubRule>
  keys: string[]
  claude: 'api_key' | 'token' | null
  brand: { name: string; logo: boolean; logo_dark: boolean }
  share: boolean
}
export type HubProblem = 'no_incus' | 'no_pool' | 'no_network' | 'no_disk_quota' | 'no_domain' | 'no_caddy' | 'managed'
export interface HubAccount {
  id: string
  name: string
  created: number
  status: 'creating' | 'running' | 'stopped' | 'error'
  step: string
  error: string
  port: number
  limits: HubLimits
  features: Partial<Record<HubFeature, boolean>>
  claude: 'own' | 'org'
  version: string
  url: string
  container: string
  rules: Partial<Record<HubFeature, { value: boolean; locked: boolean }>>
  live?: { state: string; memory: number; disk: number; cpu_pct: number | null; processes: number } | null
}
export interface HubStatus {
  on: boolean
  managed?: boolean
  version?: string
  org?: HubOrg
  check?: { ready: boolean; incus: boolean; version: string; pool: { name: string; driver: string } | null; network: boolean; domain: string; problems: HubProblem[] }
  host?: { cpus: number; memory: number; disk_total: number; disk_free: number }
  accounts?: HubAccount[]
  features?: HubFeature[]
  /** The folder every account and the host read and write: `size` in bytes, null when not measured. */
  share?: { on: boolean; path: string; size: number | null; warn: boolean }
}
/** GET /api/hub/dns: `ok` null when it cannot be told (no domain, or this server's own name does not resolve). */
export type HubDns = { domain: string; record: string; ok: boolean | null; found: string[]; expected: string[] }
export type HubEvent = { at: number; action: string; account: string; detail: string }
export type HubOrgBody = { name?: string; domain?: string; brand_name?: string; limits?: Partial<HubLimits>; features?: Partial<Record<HubFeature, HubRule>>; keys?: string[]; share?: boolean }
export type HubAccountBody = { id: string; name?: string; password: string; limits?: Partial<HubLimits>; features?: Partial<Record<HubFeature, boolean>>; claude?: 'own' | 'org' }
export type HubAccountEdit = { name?: string; limits?: Partial<HubLimits>; features?: Partial<Record<HubFeature, boolean>>; claude?: 'own' | 'org' }
