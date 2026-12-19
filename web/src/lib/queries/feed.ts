import { useInfiniteQuery, useQuery, type InfiniteData } from '@tanstack/react-query'
import { api, withQuery } from '../api'
import type { FeedEvent, FeedHook, FeedList, FeedRule, FeedSettings } from '../types'
import { qk } from './keys'
import { useMut } from './util'

const inv = [qk.feed.all] as const
const invHooks = [qk.feed.all, qk.webhooks.all] as const   // feed webhooks are listed on Settings -> Webhooks

export const feedQuery = (source: string | null = null, unread = false, limit = 30) => ({
  queryKey: qk.feed.list(source, unread, limit),
  queryFn: () => api.get<FeedList>(withQuery('/api/feed', { source: source || undefined, unread: unread || undefined, limit })),
})
/** Latest events (dashboard panel). Live: the bus topic "feed" refreshes it (new events are watched every 3 s);
 *  the slow interval only catches read marks made elsewhere (Telegram buttons). */
export function useFeed(source: string | null = null, unread = false, limit = 30) {
  return useQuery({ ...feedQuery(source, unread, limit), refetchInterval: 5 * 60_000 })
}

export const feedPagesQuery = (source: string | null = null, unread = false, pending = false) => ({
  queryKey: qk.feed.pages(source, unread, pending),
  initialPageParam: null as { id: number; at: number } | null,
  // the cursor is the last event shown with its date as shown: repeated since (newer date), it must not restart page 1
  queryFn: ({ pageParam }: { pageParam: { id: number; at: number } | null }) =>
    api.get<FeedList>(withQuery('/api/feed', { source: source || undefined, unread: unread || undefined, pending: pending || undefined, limit: 50, before: pageParam?.id, before_at: pageParam?.at })),
  getNextPageParam: (last: FeedList) => {
    const e = last.more ? last.events[last.events.length - 1] : undefined
    return e ? { id: e.id, at: e.at } : undefined
  },
})
/** Every event, page by page (the "See all" page). `pending`: only the alerts waiting for a click. */
export function useFeedPages(source: string | null = null, unread = false, pending = false) {
  return useInfiniteQuery(feedPagesQuery(source, unread, pending))
}

/** The newest id and the newest date shown (Mark all as read): what came after, or was repeated since, stays unread. */
export function feedReadUpto(events: FeedEvent[]): { upto?: number; upto_at?: number } {
  return events.length ? { upto: Math.max(...events.map((e) => e.id)), upto_at: Math.max(...events.map((e) => e.at)) } : {}
}

export function useMarkFeedRead() {
  // upto (with all / source): the newest event shown, so one that came after the click stays unread; upto_at: the
  // newest date shown, so a grouped alert repeated since (same id, newer date) stays unread too
  return useMut((b: { ids?: number[]; source?: string; all?: boolean; upto?: number; upto_at?: number }) => api.post<{ unread: number }>('/api/feed/read', b), {
    // Shown as read at once; the refetch (invalidate) brings the server's counts.
    optimistic: ({ ids, source, all, upto, upto_at }) => {
      const hit = (e: FeedEvent) =>
        (all || (source ? e.source === source : !!ids?.includes(e.id))) &&
        (!!ids?.length || ((upto == null || e.id <= upto) && (upto_at == null || e.at <= upto_at)))
      const mark = (l: FeedList): FeedList => {
        const n = l.events.filter((e) => !e.read && hit(e)).length
        const errs = l.events.filter((e) => !e.read && hit(e) && e.level === 'error').length
        return {
          ...l,
          events: l.events.map((e) => (hit(e) ? { ...e, read: true } : e)),
          unread: all ? 0 : Math.max(0, l.unread - n),
          unread_errors: all ? 0 : Math.max(0, (l.unread_errors ?? 0) - errs),
          sources: l.sources.map((x) => (all || x.source === source ? { ...x, unread: 0, unread_errors: 0 } : x)),
        }
      }
      return [
        { key: ['feed', 'list'], update: mark },
        { key: ['feed', 'pages'], update: (d: InfiniteData<FeedList>) => ({ ...d, pages: d.pages.map(mark) }) },
      ]
    },
    invalidate: inv,
    errorToast: false,
  })
}
/** A button of an alert (Allow / Deny of an agent's request, Seen...). Idempotent on the server: a late second click
 *  gets the decided event back. Refreshes what the answer changes too (the agent's thread, the waiting requests). */
export function useFeedAct() {
  return useMut(({ id, action }: { id: number; action: string }) => api.post<{ event: FeedEvent }>(`/api/feed/${id}/act/${encodeURIComponent(action)}`), {
    invalidate: [qk.feed.all, ['approvals'], ['agents'], ['mail', 'outbox'], ['mail', 'accounts'], ['mail', 'list']],   // mail: an agent's message sent or refused
  })
}
export function useDeleteFeedEvent() {
  return useMut((id: number) => api.del<{ ok: boolean }>(`/api/feed/${id}`), { invalidate: inv })
}
export function useFeedSettings() {
  return useQuery({ queryKey: qk.feed.settings, queryFn: () => api.get<FeedSettings>('/api/feed/settings') })
}
export function useSaveFeedSettings() {
  return useMut((b: { telegram?: boolean; push?: FeedSettings['push']; health?: boolean; rules?: Record<string, FeedRule> }) => api.put<FeedSettings>('/api/feed/settings', b), {
    optimistic: (b) => [
      {
        key: qk.feed.settings,
        update: (f: FeedSettings) => ({
          ...f,
          telegram: b.telegram ?? f.telegram,
          push: b.push ?? f.push,
          health: b.health ?? f.health,
          sources: f.sources.map((x) => (b.rules?.[x.source] ? { ...x, rule: b.rules[x.source] } : x)),
        }),
      },
    ],
    invalidate: inv,
  })
}
export function usePatchHook() {
  return useMut(({ id, ...b }: { id: string; secret?: string; regenerate?: boolean }) => api.patch<FeedHook>(`/api/feed/hooks/${encodeURIComponent(id)}`, b), { invalidate: invHooks })
}
export function useDeleteHook() {
  return useMut((id: string) => api.del<{ ok: boolean }>(`/api/feed/hooks/${encodeURIComponent(id)}`), { invalidate: invHooks })
}
export function useTestHook() {
  return useMut((id: string) => api.post<{ event: FeedEvent | null }>(`/api/feed/hooks/${encodeURIComponent(id)}/test`), { invalidate: invHooks })
}
