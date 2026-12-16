import { useQuery } from '@tanstack/react-query'
import { api, seg } from '../api'
import type { HubAccount, HubAccountBody, HubAccountEdit, HubDns, HubEvent, HubOrg, HubOrgBody, HubStatus, Ok } from '../types'
import { useMut } from './util'
import { qk } from './keys'

// Accounts (api/hub.py): one container and one Harness per account, decided from this server.
const keys = { all: ['hub'] as const, account: (id: string) => ['hub', 'account', id] as const, journal: ['hub', 'journal'] as const, dns: ['hub', 'dns'] as const }
type Synced = { org: HubOrg; sync: Record<string, string> }

/** `every`: refetch every N ms (what the accounts use; a creation in progress). */
export function useHub(enabled = true, every?: number | false) {
  return useQuery({ queryKey: keys.all, queryFn: () => api.get<HubStatus>('/api/hub'), enabled, refetchInterval: every })
}

export function useHubAccount(id: string, every?: number | false) {
  return useQuery({ queryKey: keys.account(id), queryFn: () => api.get<{ account: HubAccount; log: string }>(`/api/hub/accounts/${seg(id)}`), enabled: !!id, refetchInterval: every })
}

/** Does the wildcard DNS record of the accounts reach this server (asked on demand: a look-up can take seconds). */
export function useHubDns(enabled = true) {
  return useQuery({ queryKey: keys.dns, queryFn: () => api.get<HubDns>('/api/hub/dns'), enabled, staleTime: 60_000 })
}

export function useHubJournal(enabled = true) {
  return useQuery({ queryKey: keys.journal, queryFn: () => api.get<{ events: HubEvent[] }>('/api/hub/journal'), enabled })
}

export function useSaveHubOrg() {
  return useMut((v: HubOrgBody) => api.put<Synced>('/api/hub/org', v), { invalidate: [keys.all] })
}

export function useSaveHubClaude() {
  return useMut((v: { kind: 'api_key' | 'token' | null; value?: string }) => api.put<Synced>('/api/hub/org/claude', v), { invalidate: [keys.all] })
}

/** The organization's logo (`file` null removes it). */
export function useHubLogo() {
  return useMut(
    (v: { file: File | null; dark?: boolean }) =>
      v.file
        ? api.put<Synced>('/api/hub/org/logo', v.file, { query: { dark: v.dark ? 1 : 0, type: v.file.type } })
        : api.del<Synced>('/api/hub/org/logo', { query: { dark: v.dark ? 1 : 0 } }),
    { invalidate: [keys.all, qk.authState] },
  )
}

export function useCreateHubAccount() {
  return useMut((v: HubAccountBody) => api.post<{ account: HubAccount }>('/api/hub/accounts', v), { invalidate: [keys.all] })
}

export function useEditHubAccount(id: string) {
  return useMut((v: HubAccountEdit) => api.put<{ account: HubAccount }>(`/api/hub/accounts/${seg(id)}`, v), { invalidate: [keys.all] })
}

export function useHubAccountAction(id: string) {
  return useMut((action: 'suspend' | 'resume' | 'retry') => api.post<Ok>(`/api/hub/accounts/${seg(id)}/${action}`, {}), { invalidate: [keys.all] })
}

export function useHubPassword(id: string) {
  return useMut((password: string) => api.post<Ok>(`/api/hub/accounts/${seg(id)}/password`, { password }))
}

/** A one-minute link that opens the account (its owner is told). */
export function enterHubAccount(id: string) {
  return api.post<{ url: string }>(`/api/hub/accounts/${seg(id)}/enter`, {})
}

export function useDeleteHubAccount() {
  return useMut((id: string) => api.del<Ok>(`/api/hub/accounts/${seg(id)}`, { query: { confirm: id } }), { invalidate: [keys.all] })
}

export function useUpdateHubAccounts() {
  return useMut(() => api.post<Ok>('/api/hub/update', {}), { invalidate: [keys.all] })
}
