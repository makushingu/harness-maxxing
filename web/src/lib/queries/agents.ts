import { useQuery } from '@tanstack/react-query'
import { api, seg } from '../api'
import type {
  Agent, AgentCheck, AgentDetail, AgentReview, AgentRoleVersion, AgentsLayout, AgentImportResult, AgentInput, AgentMessage, AgentRunResult, AgentSandboxStatus, AgentsPayload, AgentTemplate, AgentWebhookKind, CustomSpecial,
  AgentWebhookResult, Cron, FeedLevel, Ok, Session,
} from '../types'
import { qk } from './keys'
import { useMut } from './util'
import { agentDraftKey, forgetDraft, pruneAgentDrafts } from '../drafts'

// Agents (Settings -> Features -> agents_page): lasting roles living in a topic folder, with triggers.
// The bus topic `agents` refreshes every key below (BUS_KEYS); creating or deleting one also changes the workspace tree.
export const agentKeys = {
  all: ['agents'] as const,
  list: ['agents', 'list'] as const,
  one: (path: string) => ['agents', 'one', path] as const,
  thread: (path: string) => ['agents', 'thread', path] as const,
  check: (path: string) => ['agents', 'check', path] as const,
  templates: (lang: string) => ['agents', 'templates', lang] as const,
  sandbox: ['agents', 'sandbox'] as const,
  layout: ['agents', 'layout'] as const,
  specials: ['agents', 'specials'] as const,
}

/** "projects/acme/topics/blog/agents/writer" -> "/api/agents/acme/blog/writer" */
export function agentUrl(path: string, sub = ''): string {
  const m = AGENT_PATH_RE.exec(path)
  if (!m) throw new Error(`Not an agent path: ${path}`)
  return `/api/agents/${seg(m[1])}/${seg(m[2])}/${seg(m[3])}${sub}`
}
/** Route of an agent's page. */
export const agentRoute = (a: Pick<Agent, 'project' | 'topic' | 'name'>) => `/agents/${a.project}/${a.topic}/${a.name}`

/** An agent folder (projects/<p>/topics/<t>/agents/<name>): its sessions are the agent's runs. */
export const AGENT_PATH_RE = /^projects\/([^/]+)\/topics\/([^/]+)\/agents\/([^/]+)$/
/** A run of an agent: shown on the Agents page, never in Sessions. */
export const isAgentSession = (s: Pick<Session, 'path' | 'source'>) => s.source === 'agent' || AGENT_PATH_RE.test(s.path || '')
/** Route of one run of an agent (its session, opened in the Agents page). `path` = the agent path. */
export function agentRunRoute(path: string, sid: string): string {
  const m = AGENT_PATH_RE.exec(path)
  return m ? `/agents/${m[1]}/${m[2]}/${m[3]}/runs/${sid}` : `/agents`
}

export const agentsQuery = () => ({
  queryKey: agentKeys.list,
  queryFn: () => api.get<AgentsPayload>('/api/agents').then((r) => (pruneAgentDrafts('agent', r.agents.map((x) => x.path)), r)),
})
export function useAgents(enabled = true) {
  return useQuery({ ...agentsQuery(), enabled })
}
/** The gallery of ready-made agents (texts in `lang`; `keys_present` = its suggested keys found in the vault). */
export function useAgentTemplates(lang: string, enabled = true) {
  return useQuery({
    queryKey: agentKeys.templates(lang),
    queryFn: () => api.get<{ templates: AgentTemplate[] }>('/api/agents/templates', { lang }).then((r) => r.templates),
    enabled,
    staleTime: 60_000,
  })
}
/** Everything to look at on the Agents page: new results plus approvals waiting (the nav badge). */
export function useAgentsAttention(enabled = true): number {
  const { data } = useAgents(enabled)
  return (data?.agents || []).reduce((n, a) => n + (a.thread_unread || 0) + (a.waiting || 0), 0)
}
/** How many agents have something new (an unread result or a question waiting), each counted once. */
export function useAgentsWithNews(enabled = true): number {
  const { data } = useAgents(enabled)
  return (data?.agents || []).filter((a) => (a.thread_unread || 0) + (a.waiting || 0) > 0).length
}
/** What the sandbox of agents needs on this server (GET /api/agents/sandbox). */
export function useAgentSandbox(enabled = true) {
  return useQuery({ queryKey: agentKeys.sandbox, queryFn: () => api.get<AgentSandboxStatus>('/api/agents/sandbox'), enabled, staleTime: 60_000 })
}
export function useAgent(path: string | null) {
  return useQuery({ queryKey: agentKeys.one(path || ''), queryFn: () => api.get<AgentDetail>(agentUrl(path!)), enabled: !!path })
}
/** Its readiness: what would stop its runs (keys, MCP servers, paths of its role...), each with its fix. */
export function useAgentCheck(path: string | null) {
  return useQuery({ queryKey: agentKeys.check(path || ''), queryFn: () => api.get<AgentCheck>(agentUrl(path!, '/check')), enabled: !!path, staleTime: 30_000 })
}
/** Thread messages older than `before` (the flow loads them when scrolled to its top), oldest first. */
export function fetchAgentThreadBefore(path: string, before: number, limit = 100) {
  return api.get<{ messages: AgentMessage[] }>(agentUrl(path, '/thread'), { limit, before })
}
export function useAgentThread(path: string | null, limit = 200) {
  const queryFn = () => api.get<{ messages: AgentMessage[] }>(agentUrl(path!, '/thread'), { limit })
  return useQuery({ queryKey: agentKeys.thread(path || ''), queryFn, enabled: !!path })
}

const inv = [agentKeys.all, qk.workspace] as const

/** The kept versions of its role (newest first): each traced change keeps the role it replaced (agent_role.py). */
export function useAgentRoleHistory(path: string, enabled = true) {
  return useQuery({
    queryKey: [...agentKeys.one(path), 'role-history'] as const,
    queryFn: () => api.get<{ versions: AgentRoleVersion[] }>(agentUrl(path, '/role/history')),
    enabled,
  })
}
export function useRestoreAgentRole() {
  return useMut(({ path, version }: { path: string; version: number }) => api.post<{ version: number; restored: number }>(agentUrl(path, '/role/restore'), { version }), { invalidate: inv })
}

/** The order of projects and agents and the project colours of the Agents page (shared by every device). */
export function useAgentsLayoutData(enabled = true) {
  return useQuery({ queryKey: agentKeys.layout, queryFn: () => api.get<AgentsLayout>('/api/agents/layout'), enabled, staleTime: 30_000 })
}
/** The special characters made on this server (<workspace>/avatars): asked by a face wearing one, and the editor. */
export function useAgentSpecials(enabled = true) {
  return useQuery({ queryKey: agentKeys.specials, queryFn: () => api.get<{ specials: CustomSpecial[]; warnings: string[] }>('/api/agents/specials'), enabled, staleTime: 60_000 })
}
export function useDeleteSpecial() {
  return useMut((id: string) => api.del<Ok>(`/api/agents/specials/${seg(id)}`), { invalidate: [agentKeys.specials] })
}
/** Saves the whole layout; the screen follows at once (put back if refused). */
export function useSaveAgentsLayout() {
  return useMut((b: AgentsLayout) => api.put<AgentsLayout>('/api/agents/layout', b), {
    optimistic: (b) => [{ key: agentKeys.layout, update: () => b }],
    invalidate: [agentKeys.layout],
  })
}

export function useCreateAgent() {
  return useMut((b: AgentInput) => api.post<Agent>('/api/agents', b), { invalidate: inv, errorToast: false })
}
/** `errorToast: false` = the caller shows the refusal under its field (bad_domain, bad_path, bad_rule). */
export function usePatchAgent({ errorToast = true }: { errorToast?: boolean } = {}) {
  return useMut(({ path, ...b }: AgentInput & { path: string }) => api.patch<Agent>(agentUrl(path), b), {
    errorToast,
    // One at a time: some fields (triggers) are sent whole, so a later edit must not land before an earlier one.
    scope: { id: 'agent-patch' },
    // Switches and small edits show at once (list, detail); the bus / invalidation reconciles.
    optimistic: ({ path, ...b }) => {
      const patch = <T extends Agent>(a: T): T => {
        if (a.path !== path) return a
        const { display_name, avatar, limits, triggers, ...rest } = b
        // Triggers already known (switched, edited, removed) show at once, so a second quick switch builds its
        // list from this one; a new trigger waits for the server (its id).
        const byId = new Map(a.triggers.map((x) => [x.id, x]))
        const known = triggers?.every((x) => x.id && byId.has(x.id))
        return {
          ...a,
          ...(triggers && known && { triggers: triggers.map((x) => ({ ...byId.get(x.id!)!, ...x, kind: 'feed' as const })) }),
          ...Object.fromEntries(Object.entries(rest).filter(([k]) => k in a)),
          ...(display_name !== undefined && { display_name }),
          ...(avatar && { avatar: { ...a.avatar, ...avatar } }),
          ...(limits && { limits: { ...a.limits, ...limits } }),
        }
      }
      return [
        { key: agentKeys.list, update: (d: { agents: Agent[] }) => ({ ...d, agents: d.agents.map(patch) }) },
        { key: agentKeys.one(path), update: (a: AgentDetail) => patch(a) },
      ]
    },
    invalidate: inv,
  })
}
export function useDeleteAgent() {
  return useMut((path: string) => api.del<Ok>(agentUrl(path)), { onSuccess: (_r, path) => forgetDraft(agentDraftKey('agent', path)), invalidate: inv })
}
export function useRunAgent() {
  return useMut(
    ({ path, text, reply_to, attachments, model, effort, voice, call }: { path: string; text?: string; reply_to?: string; attachments?: string[]; model?: string; effort?: string; voice?: string; call?: string }) =>
      api.post<AgentRunResult>(agentUrl(path, '/run'), { text: text || undefined, reply_to: reply_to || undefined, attachments: attachments?.length ? attachments : undefined, model: model || undefined, effort: effort || undefined, voice: voice || undefined, call: call || undefined }),
    { invalidate: [agentKeys.all] },
  )
}
/** The agent's review requests (`maxxing agents ask`). */
export function useAgentReviews(path: string | null, enabled = true) {
  return useQuery({
    queryKey: ['agents', 'reviews', path || ''] as const,
    queryFn: () => api.get<{ reviews: AgentReview[] }>(agentUrl(path!, '/reviews')).then((r) => r.reviews),
    enabled: !!path && enabled,
  })
}
/** The owner answers a review request: a new run of the agent starts with the option and the comment. */
export function useAnswerReview() {
  return useMut(
    ({ path, id, option, comment }: { path: string; id: string; option: string; comment?: string }) =>
      api.post<{ review: AgentReview; run: AgentRunResult }>(agentUrl(path, `/reviews/${encodeURIComponent(id)}`), { option, comment: comment || '' }),
    { invalidate: [agentKeys.all, qk.feed.all] },
  )
}
/** `errors`: its errors read too (its page opened, its menu): its last failed run and its open alerts. */
export function useAgentSeen() {
  return useMut(({ path, errors }: { path: string; errors?: boolean }) => api.post<{ ok: boolean }>(agentUrl(path, '/seen'), errors ? { errors: true } : {}), {
    invalidate: [agentKeys.all],
    errorToast: false,
    optimistic: ({ path, errors }) => [
      { key: agentKeys.list, update: (d: AgentsPayload) => ({ ...d, agents: d.agents.map((a) => (a.path === path ? { ...a, thread_unread: 0, ...(errors ? { failed_seen: true, alerts: 0 } : {}) } : a)) }) },
    ],
  })
}
/** The owner's next message starts a new conversation. */
export function useNewAgentChat() {
  return useMut(({ path }: { path: string }) => api.post<{ ok: boolean }>(agentUrl(path, '/chat/new'), {}), { invalidate: [agentKeys.all] })
}
export function useTestAgentTrigger() {
  const go = ({ path, tid }: { path: string; tid: string }) => api.post<{ event: unknown }>(agentUrl(path, `/triggers/${tid}/test`), {})
  return useMut(go, { invalidate: [agentKeys.all, qk.feed.all] })
}
export function useCancelAgentLater() {
  const go = ({ path, id }: { path: string; id: string }) => api.del<Ok>(agentUrl(path, `/later/${seg(id)}`))
  return useMut(go, { invalidate: [agentKeys.all] })
}
export function useAddAgentWebhook() {
  return useMut(
    ({ path, ...b }: { path: string; kind: AgentWebhookKind; prompt?: string; levels?: FeedLevel[]; match?: string; unsigned?: boolean }) =>
      api.post<AgentWebhookResult>(agentUrl(path, '/webhook'), b),
    { invalidate: [agentKeys.all, qk.feed.all] },
  )
}
export function useAddAgentCron() {
  return useMut(
    ({ path, ...b }: { path: string; name?: string; schedule: string; prompt: string; enabled?: boolean }) => api.post<Cron>(agentUrl(path, '/crons'), b),
    { invalidate: [agentKeys.all, qk.crons.all], errorToast: false },
  )
}
/** "Continue in Sessions": a normal session of the topic with the run's history and Claude thread (409 while it runs). */
export function useContinueRun() {
  const go = ({ path, sid }: { path: string; sid: string }) => api.post<{ session: Session }>(agentUrl(path, `/runs/${seg(sid)}/continue`), {})
  return useMut(go, { invalidate: [qk.sessions.all, qk.workspace] })
}
/** Create an agent from a Claude Code agent file (.claude/agents/<name>.md). */
export function useImportAgent() {
  return useMut((b: { topic_path: string; markdown: string; name?: string }) => api.post<AgentImportResult>('/api/agents/import', b), { invalidate: inv, errorToast: false })
}
/** The agent as a Claude Code agent file (a download). */
export const agentExportUrl = (path: string) => agentUrl(path, '/export')
