import { useQuery } from '@tanstack/react-query'
import { api, seg } from '../api'
import type { InfraView } from '../types'
import { useMut } from './util'

// Infra page (server/maxxing/infra): one snapshot refreshed in the background; the bus topic `infra` says when.
const infraKeys = { all: ['infra'] as const }

export function useInfra(enabled = true) {
  return useQuery({
    queryKey: infraKeys.all,
    queryFn: () => api.get<InfraView>('/api/infra'),
    enabled,
    staleTime: 30_000,
    refetchInterval: (q) => (q.state.data?.refreshing ? 2000 : false),
  })
}
export function useInfraRefresh() {
  return useMut(() => api.post<{ started: boolean }>('/api/infra/refresh', {}), { invalidate: [infraKeys.all] })
}
export function useInfraAnnotate() {
  return useMut((b: { id: string; project?: string; note?: string; hidden?: boolean }) => api.post('/api/infra/annotate', b), {
    invalidate: [infraKeys.all],
  })
}
type InfraConnectIn = { id?: string; host?: string; user?: string; port?: number; label?: string }
export type InfraConnectOut = { connected: boolean; name?: string; label?: string; via?: string; message?: string; public_key?: string; command?: string }
export function useInfraConnect() {
  return useMut((b: InfraConnectIn) => api.post<InfraConnectOut>('/api/infra/servers/connect', b), {
    invalidate: [infraKeys.all],
  })
}
export function useInfraServerRename() {
  return useMut((b: { name: string; label: string }) => api.post('/api/infra/servers/rename', b), { invalidate: [infraKeys.all] })
}
export function useInfraServerRemove() {
  return useMut((b: { name: string }) => api.post('/api/infra/servers/remove', b), { invalidate: [infraKeys.all] })
}
export function useInfraDomainAdd() {
  return useMut((b: { name: string }) => api.post<{ name: string }>('/api/infra/domains', b), { invalidate: [infraKeys.all] })
}
export function useInfraDomainRemove() {
  return useMut((b: { name: string }) => api.post('/api/infra/domains/remove', b), { invalidate: [infraKeys.all] })
}

// Docker apps made by `maxxing infra app add`: live state (not the snapshot) and the buttons of the detail panel.
export type InfraAppContainer = { service: string | null; name: string | null; image: string | null; state: string | null; status: string | null; health: string | null }
export type InfraApp = { name: string; dir: string; url?: string | null; port?: number | null; page?: string | null; project?: string | null; containers: InfraAppContainer[]; error: string | null }
export function useInfraApp(name: string | null) {
  return useQuery({
    queryKey: ['infra', 'app', name],
    queryFn: () => api.get<InfraApp>(`/api/infra/apps/${seg(name || '')}`),
    enabled: !!name,
    refetchInterval: 10_000,
  })
}
export function useInfraAppLogs(name: string, on: boolean) {
  return useQuery({
    queryKey: ['infra', 'app', name, 'logs'],
    queryFn: () => api.get<{ logs: string }>(`/api/infra/apps/${seg(name)}/logs`, { tail: 300 }),
    enabled: on,
    refetchInterval: on ? 5000 : false,
  })
}
export function useInfraAppAction() {
  return useMut(
    ({ name, verb }: { name: string; verb: 'start' | 'stop' | 'restart' | 'page' | 'unpage' }) =>
      api.post<{ route?: string; notes?: string[] }>(`/api/infra/apps/${seg(name)}/${verb}`, {}),
    { invalidate: [infraKeys.all, ['extensions']] },
  )
}
