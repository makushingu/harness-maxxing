import { useQuery } from '@tanstack/react-query'
import { api, seg } from '../api'
import type { LocalKey, LocalModelsStatus, LocalUsage, Ok } from '../types'
import { useMut } from './util'

// Local models (api/local_models.py): the AI models of this server behind one address and API keys.
const keys = { all: ['local-models'] as const }

/** `every`: refetch every N ms (an install or a download in progress). */
export function useLocalModels(enabled = true, every?: number | false) {
  return useQuery({ queryKey: keys.all, queryFn: () => api.get<LocalModelsStatus>('/api/local-models'), enabled, refetchInterval: every })
}

/** The Usage tab: what each model did over the last `days` days, and who asked. */
export function useLocalUsage(days: number, enabled = true) {
  return useQuery({ queryKey: [...keys.all, 'usage', days], queryFn: () => api.get<LocalUsage>(`/api/local-models/usage?days=${days}`), enabled, refetchInterval: 60000 })
}

/** The default key's value (from the Keys vault): fetched only when the user shows or copies it. */
export function fetchLocalKey() {
  return api.get<{ value: string }>('/api/local-models/key')
}

export function useNewLocalKey() {
  return useMut((v: { name: string }) => api.post<{ key: LocalKey; value: string }>('/api/local-models/keys', v), { invalidate: [keys.all] })
}

export function useNewDefaultLocalKey() {
  return useMut(() => api.post<{ key: LocalKey; value: string }>('/api/local-models/keys/default', {}), { invalidate: [keys.all] })
}

export function useRevokeLocalKey() {
  return useMut((id: string) => api.del<Ok>(`/api/local-models/keys/${seg(id)}`), { invalidate: [keys.all] })
}

export function useLocalBackends() {
  return useMut((urls: string[]) => api.put<{ backends: string[] }>('/api/local-models/backends', { urls }), { invalidate: [keys.all] })
}

