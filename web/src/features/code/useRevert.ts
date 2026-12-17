// "Revert to before this message" (lot 2): every repository the turn changed goes back to its photo from before
// it (files only); the toast offers "Restore" for 10 s (server: POST /api/sessions/{id}/revert, /api/code/undo).
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { toast } from '@/components/ui'
import { errorMessage, isApiError } from '@/lib/api'
import { loadGroups, useT } from '@/i18n'
import { codeApi } from './api'

export function useRevert(sid: string | undefined) {
  const t = useT()
  const qc = useQueryClient()
  return React.useCallback(
    async (n: number) => {
      if (!sid) return
      await loadGroups(['code']) // its texts (a toast shown with an empty text would be useless)
      const refresh = () => void qc.invalidateQueries({ queryKey: ['code'] })
      try {
        const out = await codeApi.revert(sid, n)
        refresh()
        // Restore puts back only the files the revert changed (without `paths` the server puts the whole repository
        // back to its photo, and would undo what changed meanwhile); a repository where nothing changed is skipped
        // ([] would mean every file)
        const back = out.repos
          .map((r) => ({ root: r.root, undo: r.undo, paths: [...new Set([...(r.restored ?? []), ...(r.removed ?? [])])] }))
          .filter((r) => r.paths.length > 0)
        const left = [...(out.missing ?? []), ...(out.failed ?? []).map((f) => f.root)].map((r) => r.split('/').pop() || r)
        for (const r of out.repos) if (r.error) toast.error(t('code.revertFailed'), `${r.name}: ${r.error}`)
        if (!back.length) return void toast.success(left.length ? t('code.revertPartial', { names: left.join(', ') }) : t('code.revertDone'))
        toast.action(left.length ? t('code.revertPartial', { names: left.join(', ') }) : t('code.revertDone'), out.repos.some((r) => r.commits_kept) ? t('code.revertCommits') : undefined, {
          label: t('code.revertRestore'),
          onClick: () => void codeApi.undo(back).then(refresh, (e) => toast.error(t('code.revertFailed'), errorMessage(e))),
        }, 10_000)
      } catch (e) {
        if (isApiError(e, 'running')) toast.error(t('code.revertBusy'))
        else toast.error(t('code.revertFailed'), errorMessage(e))
      }
    },
    [sid, t, qc],
  )
}
