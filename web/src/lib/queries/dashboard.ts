import * as React from 'react'
import { useQuery, useQueryClient, type QueryClient } from '@tanstack/react-query'
import { api, errorMessage, seg } from '../api'
import type { DashboardLayout, DashboardPayload, DeskWidget, Ok, Widget } from '../types'
import { qk } from './keys'
import { useMut } from './util'

export const dashboardQuery = () => ({ queryKey: qk.dashboard.all, queryFn: () => api.get<DashboardPayload>('/api/dashboard'), staleTime: 30_000 })
export function useDashboard(enabled = true) {
  return useQuery({ ...dashboardQuery(), enabled })
}

const patchWidget = (qc: QueryClient, w: Widget) =>
  qc.setQueryData<DashboardPayload>(qk.dashboard.all, (old) => (old ? { ...old, widgets: old.widgets.map((x) => (x.id === w.id ? w : x)) } : old))

/** Force-refresh one widget and patch it into the dashboard cache (no full reload, no layout jump). */
export function useRefreshWidget() {
  const qc = useQueryClient()
  return useMut((id: string) => api.get<Widget>(`/api/dashboard/widgets/${seg(id)}`, { force: 1 }), {
    onSuccess: (w) => patchWidget(qc, w),
  })
}

/** The widgets the dashboard answered without (`pending`, still computing): fetched one by one, patched in. Each
 *  is asked once while its request runs: one arriving (the list changes) neither drops nor asks again the others. */
export function useFillPendingWidgets(widgets: Widget[] | undefined) {
  const qc = useQueryClient()
  const asked = React.useRef(new Set<string>())
  const live = React.useRef(true)
  React.useEffect(() => {
    live.current = true
    return () => {
      live.current = false
    }
  }, [])
  const ids = (widgets || []).filter((w) => w.pending).map((w) => w.id).join('\n')
  React.useEffect(() => {
    if (!ids) return
    for (const id of ids.split('\n')) {
      if (asked.current.has(id)) continue
      asked.current.add(id)
      api
        .get<Widget>(`/api/dashboard/widgets/${seg(id)}`)
        .then(
          (w) => live.current && patchWidget(qc, w),
          (err) => {
            // A failed request: the error card and its Retry button, never a skeleton forever.
            if (!live.current) return
            const w = qc.getQueryData<DashboardPayload>(qk.dashboard.all)?.widgets.find((x) => x.id === id)
            if (w) patchWidget(qc, { ...w, pending: false, error: errorMessage(err) })
          },
        )
        .finally(() => asked.current.delete(id))
    }
  }, [ids, qc])
}

/** Save the home page's layout (order, hidden, widths). Shown at once: the cache takes it before the answer. */
export function useSaveLayout() {
  return useMut((b: DashboardLayout) => api.put<Ok>('/api/dashboard/layout', b), {
    invalidate: [qk.dashboard.all],
    optimistic: (b) => [
      {
        key: qk.dashboard.all,
        update: (old: DashboardPayload) => {
          if (!Array.isArray(old?.widgets)) return old // a single widget's query shares the key prefix
          const rank = new Map(b.order.map((id, i) => [id, i]))
          const hidden = new Set(b.hidden)
          const widgets = old.widgets
            .map((w) => ({ ...w, hidden: hidden.has(w.id), span: ((b.spans && b.spans[w.id]) || w.span) as Widget['span'], pending: w.pending || (!hidden.has(w.id) && !w.card && !w.error) || undefined }))
            .sort((x, y) => (rank.get(x.id) ?? 1e6) - (rank.get(y.id) ?? 1e6))
          return { ...old, widgets }
        },
      },
    ],
  })
}

/** The widgets placed on the desktop of the Windows layout (their boxes only: no card is computed for this). */
export function useDesk(enabled = true) {
  return useQuery({ queryKey: qk.dashboard.desk, queryFn: () => api.get<{ items: DeskWidget[] }>('/api/dashboard/desk'), staleTime: 60_000, enabled })
}

export function useSaveDesk() {
  return useMut((items: DeskWidget[]) => api.put<Ok>('/api/dashboard/desk', { items }), {
    invalidate: [qk.dashboard.all],
    optimistic: (items) => [{ key: qk.dashboard.desk, update: () => ({ items }) }],
  })
}
