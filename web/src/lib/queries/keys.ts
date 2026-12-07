// Every React Query key used by the app. Keys start with a *domain* string so the global SSE
// bus (/api/stream) can invalidate a whole domain at once (see BUS_KEYS below).
import type { BusTopic } from '../types'

export const qk = {
  authState: ['auth', 'state'] as const,
  onboarding: ['onboarding'] as const,
  claude: ['claude', 'status'] as const,
  workspace: ['workspace', 'tree'] as const,
  /** the sessions open on screen, shared by the user's browsers (not under `sessions`: every turn invalidates those) */
  openSessions: ['open-sessions'] as const,
  sessions: {
    all: ['sessions'] as const,
    list: (path?: string | null, archived?: boolean) => ['sessions', 'list', path ?? null, archived ?? false] as const,
    one: (id: string) => ['sessions', 'one', id] as const,
    events: (id: string) => ['sessions', 'events', id] as const,
  },
  files: {
    all: ['files'] as const,
    list: (path: string) => ['files', 'list', path] as const,
    read: (path: string) => ['files', 'read', path] as const,
  },
  tasks: ['tasks'] as const,
  packs: ['workspace', 'packs'] as const,
  skills: ['workspace', 'skills'] as const,
  crons: {
    all: ['crons'] as const,
    list: ['crons', 'list'] as const,
    runs: (cronId?: string | null, limit?: number) => ['crons', 'runs', cronId ?? null, limit ?? 50] as const,
    preview: (schedule: string) => ['crons', 'preview', schedule] as const,
  },
  webhooks: {
    all: ['webhooks'] as const,
    list: ['webhooks', 'list'] as const,
    calls: (id: string) => ['webhooks', 'calls', id] as const,
    call: (id: string, call: string) => ['webhooks', 'call', id, call] as const,
    data: (id: string) => ['webhooks', 'data', id] as const,
  },
  telegram: {
    all: ['telegram'] as const,
    status: ['telegram', 'status'] as const,
    link: ['telegram', 'link'] as const,
  },
  messaging: {
    all: ['messaging'] as const,
    list: ['messaging', 'list'] as const,
  },
  backup: {
    all: ['backup'] as const,
    status: ['backup', 'status'] as const,
    history: ['backup', 'history'] as const,
  },
  settings: ['settings'] as const,
  profile: ['settings', 'profile'] as const,
  register: ['settings', 'register'] as const,
  feedback: ['settings', 'feedback'] as const,
  license: ['settings', 'license'] as const,
  secrets: ['secrets'] as const,
  secretFiles: ['secret-files'] as const,
  health: ['health'] as const,
  system: {
    services: ['system', 'services'] as const,
    cpu: ['system', 'cpu'] as const,
    logs: (unit: string, lines: number, since = '', level = '', q = '') => ['system', 'logs', unit, lines, since, level, q] as const,
    metrics: ['system', 'metrics'] as const,
    version: ['system', 'version'] as const,
    security: ['system', 'security'] as const,
    usage: ['system', 'usage'] as const,
    changelog: ['system', 'changelog'] as const,
    preflight: ['system', 'preflight'] as const,
    cleanup: ['system', 'cleanup'] as const,
  },
  memory: ['memory'] as const,
  memoryReview: ['memory', 'review'] as const,
  stats: { tokens: ['stats', 'tokens'] as const, budget: ['stats', 'budget'] as const, day: (date: string) => ['stats', 'day', date] as const },
  docs: {
    list: ['docs', 'list'] as const,
    full: ['docs', 'full'] as const,
    page: (slug: string) => ['docs', 'page', slug] as const,
  },
  dashboard: {
    all: ['dashboard'] as const,
    widget: (id: string) => ['dashboard', 'widget', id] as const,
    desk: ['dashboard', 'desk'] as const,
  },
  extensions: ['extensions'] as const,
  trash: ['trash'] as const,
  feed: {
    all: ['feed'] as const,
    list: (source: string | null, unread: boolean, limit: number) => ['feed', 'list', source, unread, limit] as const,
    pages: (source: string | null, unread: boolean, pending = false) => ['feed', 'pages', source, unread, pending] as const,
    settings: ['feed', 'settings'] as const,
  },
}

/** Global bus topic → query key prefixes to invalidate (minus what `busSkips` leaves to the streams). */
export const BUS_KEYS: Record<BusTopic, readonly (readonly unknown[])[]> = {
  // The tree's counters (running, unread, sessions) only change with events that also carry `workspace`.
  sessions: [qk.sessions.all],
  workspace: [qk.workspace, qk.onboarding, qk.memory],
  tasks: [qk.tasks],
  // an agent's page lists its cron jobs
  crons: [qk.crons.all, ['agents', 'one']],
  telegram: [qk.telegram.all, qk.onboarding],
  // an app other than Telegram was set up, linked, changed or removed (Settings -> Messaging, onboarding)
  messaging: [qk.messaging.all, qk.onboarding],
  backup: [qk.backup.all, qk.onboarding],
  health: [qk.health, qk.system.services],
  extensions: [qk.extensions, qk.dashboard.all],
  trash: [qk.trash, qk.files.all],
  feed: [qk.feed.all],
  // Team shows the user's own face too
  profile: [qk.profile, ['team']],
  register: [qk.register, qk.onboarding],
  license: [qk.license, ['system']],
  infra: [['infra']],
  team: [['team']],
  // an agent was created, changed or removed (templates and the sandbox check do not move with it); the groups show
  // the names, faces and switches of their members
  agents: [['agents', 'list'], ['agents', 'one'], ['agents', 'thread'], ['agents', 'layout'], ['agent-groups', 'list'], ['agent-groups', 'one']],
  agents_layout: [['agents', 'layout']],
  // a group was created, changed or removed, or one of them spoke (its own topic below carries its messages)
  'agent-groups': [['agent-groups', 'list'], ['agent-groups', 'one']],
  /** someone started / stopped writing, came online: the list and the faces only */
  team_live: [['team', 'state']],
  mcp: [['mcp']],
  approvals: [['approvals']],
  // the sessions open on screen, shared by the user's browsers (pages/sessions/openSync.ts)
  open_sessions: [qk.openSessions],
  // a browser started / stopped / moved to another page, an ask_human request came or was answered
  browser: [['browser']],
  // a device paired, came online / went away, was paused, used by Claude or taken over; an ask_human on a device
  devices: [['devices']],
  // Jarvis's conversation changed, its work board moved, its settings
  jarvis: [['jarvis']],
  // a webhook or an event was added, changed, removed, or one of them was called (Settings -> Webhooks / Events)
  webhooks: [['webhooks']],
  // the default engine, OpenCode's model or install changed (Settings -> Engine)
  engines: [['engines']],
}

/** Query keys of one bus topic: `agents:<path>` = that agent's thread or unread changed (a message, a feed event
 *  of the agent, "seen"): the list's counters, its page and its thread, not every agent's. */
export function busKeysOf(topic: string): readonly (readonly unknown[])[] {
  if (topic.startsWith('agents:')) {
    const path = topic.slice(7)
    return [['agents', 'list'], ['agents', 'one', path], ['agents', 'thread', path]]
  }
  /** `agent-groups:<group path>` = that group's conversation or state (who speaks, paused members) changed. */
  if (topic.startsWith('agent-groups:')) {
    const path = topic.slice(13)
    return [['agent-groups', 'list'], ['agent-groups', 'one', path], ['agent-groups', 'messages', path]]
  }
  return BUS_KEYS[topic as BusTopic] || []
}

/** Data the bus keeps fresh on its own (file watchers + every write path): no refetch when the tab is shown
 *  again (useGlobalBus refreshes them once after a long absence instead). The dashboard is not in it (its
 *  widgets read crons, health, external services...). */
export const LIVE_KEYS: readonly (readonly unknown[])[] = [qk.sessions.all, qk.openSessions, qk.workspace, qk.tasks, qk.crons.all, qk.trash, qk.extensions, qk.health, qk.telegram.all, qk.backup.all, ['webhooks']]
export const isLiveKey = (key: readonly unknown[]) => LIVE_KEYS.some((p) => p.every((x, i) => key[i] === x))

/** Extra keys when one batch carries both `sessions` and `workspace`: the server pairs them when a session starts
 *  or ends a turn (state/unread change), appears or goes away. A turn may reveal an expired Claude sign-in and
 *  moves the token stats; plain `sessions` events (metadata while a turn streams, queue edits) do not. An agent's
 *  turns (a run started by a schedule or `maxxing agents run` too) come with `agents:<path>` from the server's
 *  session watcher: only that agent's page refetches, not every open agent page on every session's turn. */
export const BUS_TURN_KEYS: readonly (readonly unknown[])[] = [qk.claude, qk.stats.tokens]

/** What the open streams keep fresh by themselves: `bus` = /api/stream is connected (useGlobalBus), `sessions` =
 *  ids whose own stream is connected (useSessionStream: its `state` frames carry the Session at every change). */
export const liveStreams = { bus: false, sessions: new Map<string, number>() }

/** Keys a bus batch leaves alone: the Session of a column whose stream is open (the stream already pushed it). */
export const busSkips = (key: readonly unknown[]): boolean =>
  key[0] === 'sessions' && key[1] === 'one' && liveStreams.sessions.has(key[2] as string)

/** For a write the server announces on the bus itself: nothing to invalidate while the bus is connected (it
 *  refetches the same keys a moment later; invalidating here too fetched everything twice), `keys` otherwise. */
export const unlessBus = (keys: readonly (readonly unknown[])[]) => () => (liveStreams.bus ? [] : keys)
