import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import type { MessagingApp, MessagingLink, MessagingSettingsBody, MessagingSetupResult, Ok } from '../types'
import { qk } from './keys'
import { useMut } from './util'

/** States of an app's setup screen that move on their own (a QR code waiting for a scan, an install, a login). */
const MOVING = new Set(['starting', 'installing', 'connecting', 'login', 'reconnecting', 'waiting_qr', 'waiting_scan', 'scanned', 'need_code', 'waiting_code'])

/** The app waits for something outside the page (a scan, a link code sent to the bot): poll it. Not on a QR code
 *  alone: LINE's is its add-friend link, always there. */
export function messagingWaits(a: MessagingApp): boolean {
  const s = a.setup || {}
  if (a.enabled && typeof s.state === 'string' && MOVING.has(s.state)) return true
  return !!a.link && !a.linked && a.link.expires * 1000 > Date.now()
}

type List = { apps: MessagingApp[] }

export const messagingQuery = () => ({ queryKey: qk.messaging.list, queryFn: () => api.get<List>('/api/messaging') })
/** Every app but Telegram. The bus ("messaging") keeps it fresh; polls every 2 s while one of them waits. */
export function useMessaging() {
  return useQuery({
    ...messagingQuery(),
    refetchInterval: (q) => (q.state.data?.apps.some(messagingWaits) ? 2000 : false),
  })
}

/** Puts one app's new view in the list at once (the bus refetch follows). */
function usePutApp() {
  const qc = useQueryClient()
  return (app: MessagingApp) => qc.setQueryData(qk.messaging.list, (l: List | undefined) => (l ? { apps: l.apps.map((a) => (a.id === app.id ? app : a)) } : l))
}

const inv = [qk.messaging.all, qk.onboarding] as const

export function useMessagingSetup(id: string) {
  const put = usePutApp()
  return useMut((values: Record<string, string | boolean>) => api.put<MessagingSetupResult>(`/api/messaging/${id}/setup`, { values }), {
    errorToast: false,
    onSuccess: (r) => put(r.app),
    invalidate: inv,
  })
}
export function useMessagingSettings(id: string) {
  const put = usePutApp()
  return useMut((b: MessagingSettingsBody) => api.put<MessagingApp>(`/api/messaging/${id}/settings`, b), {
    optimistic: (b) => [
      {
        key: qk.messaging.list,
        update: (l: List) => ({
          apps: l.apps.map((a) => (a.id === id ? { ...a, ...b, notify: { ...a.notify, ...b.notify }, options: { ...a.options, ...b.options } } : a)),
        }),
      },
    ],
    onSuccess: (a) => put(a),
    invalidate: inv,
  })
}
export function useMessagingLink(id: string) {
  const qc = useQueryClient()
  return useMut(() => api.post<MessagingLink>(`/api/messaging/${id}/link`), {
    onSuccess: (link) => qc.setQueryData(qk.messaging.list, (l: List | undefined) => (l ? { apps: l.apps.map((a) => (a.id === id ? { ...a, link } : a)) } : l)),
    invalidate: [qk.messaging.all],
  })
}
export function useMessagingTest(id: string) {
  return useMut(() => api.post<Ok>(`/api/messaging/${id}/test`))
}
export function useMessagingRestart(id: string) {
  return useMut(() => api.post<Ok>(`/api/messaging/${id}/restart`), { invalidate: [qk.messaging.all] })
}
export function useMessagingRemove(id: string) {
  return useMut(() => api.del<Ok>(`/api/messaging/${id}`), { invalidate: inv })
}
