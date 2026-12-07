import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api, seg } from '../api'
import type { Changelog, CleanupPartId, CleanupResult, CleanupScan, CpuSnapshot, Health, LogFilters, LogsPayload, MemoryInfo, MemoryReview, MemoryReviewAction, MetricsStatus, Ok, Preflight, Service, ServiceAction, Session, TokenDayStats, TokenStats, UpdateReport, UsagePayload, VersionInfo } from '../types'
import { qk } from './keys'
import { useMut } from './util'

/** Health is pushed by the bus ("health" topic) and also refreshed every 60 s as a safety net. */
export const healthQuery = () => ({ queryKey: qk.health, queryFn: () => api.get<Health>('/api/system/health') })
export function useHealth(enabled = true) {
  return useQuery({
    ...healthQuery(),
    refetchInterval: 60_000,
    enabled,
  })
}
/** Mark a health issue as seen (or not): the answer is the fresh health. */
export function useMarkHealthSeen() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, seen }: { id: string; seen: boolean }) => api.post<Health>('/api/system/health/seen', { id, seen }),
    onMutate: ({ id, seen }) => {
      qc.setQueryData<Health>(qk.health, (h) => (h ? { ...h, issues: h.issues.map((i) => (i.id === id ? { ...i, seen } : i)) } : h))
    },
    onSuccess: (h) => qc.setQueryData(qk.health, h),
    onError: () => void qc.invalidateQueries({ queryKey: qk.health }),
  })
}
/** Who uses the processor (the CPU meter's window): every 3 s while it is open. */
export function useCpu(enabled = true) {
  return useQuery({
    queryKey: qk.system.cpu,
    queryFn: () => api.get<CpuSnapshot>('/api/system/cpu'),
    refetchInterval: enabled ? 3_000 : false,
    enabled,
  })
}
export const servicesQuery = () => ({ queryKey: qk.system.services, queryFn: () => api.get<Service[]>('/api/system/services') })
export function useServices() {
  return useQuery(servicesQuery())
}
export function useLogs(unit: string, lines = 200, f?: LogFilters) {
  const since = f?.since || '', level = f?.level || '', q = f?.q || ''
  return useQuery({
    queryKey: qk.system.logs(unit, lines, since, level, q),
    queryFn: () => api.get<LogsPayload>('/api/system/logs', { unit, lines, ...(since && { since }), ...(level && { level }), ...(q && { q }) }),
    enabled: !!unit,
    placeholderData: (prev) => prev,     // typing in the search box keeps the lines on screen until the answer
  })
}
/** GET /metrics (Prometheus format): off by default; the token is shown once, in the answer that made it. */
export function useMetrics() {
  return useQuery({ queryKey: qk.system.metrics, queryFn: () => api.get<MetricsStatus>('/api/system/metrics') })
}
export function useSetMetrics() {
  return useMut((enabled: boolean) => api.put<MetricsStatus>('/api/system/metrics', { enabled }), { invalidate: [qk.system.metrics] })
}
export function useNewMetricsToken() {
  return useMut(() => api.post<MetricsStatus>('/api/system/metrics/token'), { invalidate: [qk.system.metrics] })
}
export const versionQuery = () => ({ queryKey: qk.system.version, queryFn: () => api.get<VersionInfo>('/api/system/version'), staleTime: 5 * 60_000 })
export function useVersion() {
  return useQuery({
    ...versionQuery(),
    refetchInterval: (q) => (q.state.data?.checking ? 2_000 : false),   // the server is asking GitHub
  })
}
/** Check GitHub now (the server waits for the answer) and store the result. */
export function useCheckVersion() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.get<VersionInfo>('/api/system/version', { refresh: 1 }),
    onSuccess: (v) => qc.setQueryData(qk.system.version, v),
  })
}
export function useChangelog(enabled = true) {
  return useQuery({ queryKey: qk.system.changelog, queryFn: () => api.get<Changelog>('/api/system/changelog'), enabled, staleTime: 10 * 60_000 })
}
/** Every version (Settings -> Updates). */
export function useAllUpdates() {
  return useQuery({ queryKey: [...qk.system.changelog, 'all'], queryFn: () => api.get<Changelog>('/api/system/changelog', { limit: 500 }), staleTime: 10 * 60_000 })
}
export const tokenStatsQuery = () => ({ queryKey: qk.stats.tokens, queryFn: () => api.get<TokenStats>('/api/stats/tokens'), staleTime: 30_000 })
export function useTokenStats(enabled = true) {
  return useQuery({ ...tokenStatsQuery(), enabled })
}
/** Who used the tokens of one day (Settings -> Usage, a bar of "Tokens per day"); `null`: nothing asked. */
export function useTokenDay(date: string | null) {
  return useQuery({ queryKey: qk.stats.day(date || ''), queryFn: () => api.get<TokenDayStats>('/api/stats/day', { date: date! }), enabled: !!date, staleTime: 30_000 })
}
/** The server's daily budget and what today cost so far (Settings -> Usage). */
export function useBudget() {
  return useQuery({ queryKey: qk.stats.budget, queryFn: () => api.get<{ usd_per_day: number; spent_today: number; reached: boolean }>('/api/stats/budget'), staleTime: 30_000 })
}
export function useMemory(enabled = true) {
  return useQuery({ queryKey: qk.memory, queryFn: () => api.get<MemoryInfo>('/api/memory'), enabled })
}
export function useMemoryReview() {
  return useQuery({ queryKey: qk.memoryReview, queryFn: () => api.get<MemoryReview>('/api/memory/review') })
}
export function useMemoryReviewAction() {
  return useMut(({ id, action }: { id: string; action: MemoryReviewAction }) => api.post<{ result: string }>(`/api/memory/review/${seg(id)}/${action}`), { invalidate: [qk.memory] })
}
export function useCompactMemory() {
  return useMut(() => api.post<{ session: Session }>('/api/memory/compact'), { invalidate: [qk.sessions.all, qk.workspace] })
}
export function useUsage(enabled = true, poll = false) {
  return useQuery({ queryKey: qk.system.usage, queryFn: () => api.get<UsagePayload>('/api/usage'), enabled, staleTime: 60_000, refetchInterval: poll ? 60_000 : false })
}
export function useServiceAction() {
  return useMut(({ name, action }: { name: string; action: ServiceAction }) => api.post<Ok>(`/api/system/services/${seg(name)}/${action}`), {
    invalidate: [qk.system.services, qk.health],
  })
}
/** Settings -> System -> Disk space: measured when its dialog opens (nothing is deleted before "Free up"). */
export function useCleanupScan(enabled: boolean) {
  return useQuery({
    queryKey: qk.system.cleanup,
    queryFn: () => api.get<CleanupScan>('/api/system/cleanup'),
    enabled,
    staleTime: 0,
  })
}
export function useCleanup() {
  return useMut((parts: CleanupPartId[]) => api.post<CleanupResult>('/api/system/cleanup', { parts }), {
    invalidate: [qk.system.cleanup, qk.health],
  })
}
export function useUpdate() {
  return useMut(() => api.post<Ok>('/api/system/update'), { invalidate: [qk.system.version] })
}

/** Settings -> Updates: Harness updates itself while nobody is on the interface and nothing runs. */
export function useAutoUpdate() {
  return useMut((enabled: boolean) => api.put<Ok>('/api/system/auto-update', { enabled }), { invalidate: [qk.system.version] })
}

/** What the next update does to this server (simulated server-side on a throw-away copy; cached there). */
export function usePreflight(enabled: boolean, target?: string | null) {
  return useQuery({
    queryKey: [...qk.system.preflight, target ?? ''],
    queryFn: () => api.get<Preflight>('/api/system/update/preflight'),
    enabled,
    staleTime: 60_000,
    // the build of a customized interface is checked in the background: asked again until it is done
    refetchInterval: (q) => (q.state.data?.ui_build?.status === 'pending' ? 5_000 : false),
    retry: false,
  })
}
/** Open the Harness session that adapts this server's changes, then updates. */
export function useUpdateAssist() {
  return useMut(() => api.post<{ session: Session }>('/api/system/update/assist'))
}
/** Open a Harness session that fixes what the last verification found broken. */
export function useUpdateFix() {
  return useMut(() => api.post<{ session: Session }>('/api/system/update/fix'))
}
/** Check now that extensions load and customization checks pass. */
export function useVerifyUpdate() {
  return useMut(() => api.post<{ report: UpdateReport }>('/api/system/update/verify'), { invalidate: [qk.system.version] })
}
