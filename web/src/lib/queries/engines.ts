import { useQuery } from '@tanstack/react-query'
import { api } from '../api'
import type { EnginesState } from '../types'
import { useMut } from './util'

// Engines (api/engines.py): the coding agent CLIs that run the sessions' turns. The bus topic `engines` refreshes
// every key below (BUS_KEYS).
const engineKeys = {
  all: ['engines'] as const,
  state: ['engines', 'state'] as const,
  models: ['engines', 'opencode-models'] as const,
}

export function useEngines(enabled = true) {
  return useQuery({ queryKey: engineKeys.state, queryFn: () => api.get<EnginesState>('/api/engines'), enabled, staleTime: 30_000 })
}

/** The default engine of new sessions, the default model of any engine (`models: {opencode: 'provider/model'}`). */
export function useSaveEngines() {
  return useMut((b: { engine?: string; models?: Record<string, string> }) => api.put<EnginesState>('/api/engines', b), { invalidate: [engineKeys.all] })
}

/** Install (or move to) the pinned version: a download of a few minutes. */
export function useInstallEngine() {
  return useMut((id: string) => api.post<EnginesState>(`/api/engines/${encodeURIComponent(id)}/install`, {}), { invalidate: [engineKeys.all] })
}

export function useOpencodeModels(enabled: boolean) {
  return useQuery({
    queryKey: engineKeys.models,
    queryFn: () => api.get<{ models: string[]; providers_with_key: string[] }>('/api/engines/opencode/models'),
    enabled,
    staleTime: 10 * 60_000,
  })
}
