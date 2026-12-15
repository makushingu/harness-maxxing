import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api'
import type { LicenseState, Ok, Profile, RegisterState, Settings } from '../types'
import { qk } from './keys'
import { useMut } from './util'

export const settingsQuery = () => ({ queryKey: qk.settings, queryFn: () => api.get<Settings>('/api/settings') })
export function useSettings(enabled = true) {
  return useQuery({ ...settingsQuery(), enabled })
}

/** Optimistic: PUT only the changed fields (the server takes a partial object, so a setting changed elsewhere since
 *  the cache was read is not sent back), write the merged object to the cache immediately. */
export function useSaveSettings() {
  const qc = useQueryClient()
  return useMut(
    (patch: Partial<Settings>) => api.put<Ok>('/api/settings', patch),
    {
      onMutate: async (patch) => {
        await qc.cancelQueries({ queryKey: qk.settings })
        const prev = qc.getQueryData<Settings>(qk.settings)
        if (prev) qc.setQueryData<Settings>(qk.settings, { ...prev, ...patch })
        return { prev }
      },
      onError: (_e, _v, ctx) => {
        const c = ctx as { prev?: Settings } | undefined
        if (c?.prev) qc.setQueryData(qk.settings, c.prev)
      },
      invalidate: [qk.settings, qk.authState],
    },
  )
}

const profileQuery = () => ({ queryKey: qk.profile, queryFn: () => api.get<Profile>('/api/settings/profile'), staleTime: 5 * 60_000 })
/** The user's pseudo (empty name: none). */
export function useProfile() {
  return useQuery(profileQuery())
}
/** Optimistic: the pseudo changes everywhere at once; rolled back on error. */
export function useSaveProfile() {
  const qc = useQueryClient()
  return useMut((p: Profile) => api.put<Profile>('/api/settings/profile', p), {
    onMutate: async (p) => {
      await qc.cancelQueries({ queryKey: qk.profile })
      const prev = qc.getQueryData<Profile>(qk.profile)
      qc.setQueryData<Profile>(qk.profile, p)
      return { prev }
    },
    onError: (_e, _v, ctx) => {
      const c = ctx as { prev?: Profile } | undefined
      if (c?.prev) qc.setQueryData(qk.profile, c.prev)
    },
    onSuccess: (p) => {
      qc.setQueryData(qk.profile, p)
    },
  })
}

/** The profile photo (the UI sends a 256 px square, see Settings -> Profile); removing it brings back emoji / initials. */
export function useSaveProfilePhoto() {
  const qc = useQueryClient()
  return useMut((photo: Blob) => api.put<Profile>('/api/settings/profile/photo', photo), {
    invalidate: [['team']],
    onSuccess: (p) => qc.setQueryData(qk.profile, p),
  })
}
export function useRemoveProfilePhoto() {
  const qc = useQueryClient()
  return useMut(() => api.del<Profile>('/api/settings/profile/photo'), {
    invalidate: [['team']],
    onSuccess: (p) => qc.setQueryData(qk.profile, p),
  })
}

/** Saying hello to the authors (Settings -> Profile, onboarding step Profile). */
export type FeedbackType = 'bug' | 'idea' | 'other'
/** Feedback button: the email it prefills and the version sent along (docs/user/23-license.md). */
export function useFeedbackDefaults(enabled: boolean) {
  return useQuery({ queryKey: qk.feedback, queryFn: () => api.get<{ email: string; version: string; /** The pseudo of Settings -> Profile, sent along. */ name?: string }>('/api/settings/feedback'), enabled })
}
export function useSendFeedback() {
  return useMut((b: { email: string; type: FeedbackType; message: string; image?: { mime: string; data: string; width: number; height: number }; /** Sent although this server's Claude had answered it. */ forced?: boolean }) => api.post<{ ok: boolean }>('/api/settings/feedback', b), {
    invalidate: [qk.feedback],
    errorToast: false,
  })
}
/** What this server's Claude makes of a message before it is sent: `send` (a bug, a general idea: it goes), `answer`
 *  (answered here) or `self` (this installation can do it itself); `prompt` = the request for a new session in `topic`. */
export type FeedbackCheck = { verdict: 'send' | 'answer' | 'self'; answer: string; prompt: string; topic: string; checked: boolean }
export function useCheckFeedback() {
  return useMut((b: { type: FeedbackType; message: string }) => api.post<FeedbackCheck>('/api/settings/feedback/check', b), { errorToast: false })
}
export function useRegister() {
  return useQuery({ queryKey: qk.register, queryFn: () => api.get<RegisterState>('/api/settings/register') })
}
export function useSaveRegister() {
  return useMut((b: Partial<Pick<RegisterState, 'count' | 'email' | 'news' | 'asked'>>) => api.put<RegisterState>('/api/settings/register', b), {
    invalidate: [qk.register, qk.onboarding],
  })
}

// optional Enterprise key (Settings -> License, onboarding step "About you")
export function useLicense() {
  return useQuery({ queryKey: qk.license, queryFn: () => api.get<LicenseState>('/api/settings/license') })
}
export function useSaveLicense() {
  return useMut((key: string) => api.put<LicenseState>('/api/settings/license', { key }), { invalidate: [qk.license, ['system']], errorToast: false })
}
export function useRemoveLicense() {
  return useMut(() => api.del<LicenseState>('/api/settings/license'), { invalidate: [qk.license, ['system']] })
}
