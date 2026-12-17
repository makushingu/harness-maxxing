// Settings -> Updates, first card: the installed version, Check / Update now (with its plan and progress), the
// automatic update switch. Was the first card of Settings -> System before 2.0.0a132.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { RefreshCw, Sparkles, Wrench, GitBranch } from 'lucide-react'
import { useWhatsNew } from '@/features/whatsnew/store'
import { applyUpdate } from '@/pwa'
import { useCheckVersion, useUpdate, useAutoUpdate, useVersion } from '@/lib/queries'
import { fmtRelative } from '@/lib/format'
import { api } from '@/lib/api'
import type { AuthState, VersionInfo } from '@/lib/types'
import { tDyn, useLang, useT } from '@/i18n'
import { Badge, Button, ProgressBar, Skeleton, Spinner, Switch, confirm, toast } from '@/components/ui'
import { Callout, SettingRow } from '@/features/common'
import { SettingsCard } from './ui'
import { UpdatePlan, UpdateReportView } from './UpdatePlan'
import { useHarnessTopic } from './harnessTopic'

/** No result after this long: the update is shown as stopped, with its button again. */
const UPDATE_TIMEOUT_MS = 15 * 60_000

export function VersionCard() {
  const t = useT()
  const qc = useQueryClient()
  const { data: v, isLoading } = useVersion()
  const update = useUpdate()
  const autoUpdate = useAutoUpdate()
  const check = useCheckVersion()
  const lang = useLang()
  // the topic that handles updates: system/harness (system/update on workspaces installed before 2.0.0a33)
  const updateTopic = useHarnessTopic()
  const [phase, setPhase] = React.useState<'idle' | 'running' | 'restarting' | 'done' | 'blocked' | 'unknown'>('idle')
  const autoLast = v?.auto_update?.last
  const autoTried = v?.auto_update?.tried
  const autoWhat = !autoLast
    ? ''
    : autoLast.result === 'busy'
      ? tDyn(t, `system.autoWhy.${autoLast.why || 'work'}`, t('system.autoWhy.work'))
      : tDyn(t, `system.autoRes.${autoLast.result}`, autoLast.result)
  const start = React.useRef(0)
  const [elapsed, setElapsed] = React.useState(0)

  React.useEffect(() => {
    if (phase !== 'running' && phase !== 'restarting') return
    let wentDown = false
    const id = setInterval(async () => {
      setElapsed(Math.round((Date.now() - start.current) / 1000))
      try {
        const st = await api.get<AuthState>('/api/auth/state', undefined, { noAuthRedirect: true })
        if (wentDown || st.version) {
          const nv = await api.get<VersionInfo>('/api/system/version', undefined, { noAuthRedirect: true }).catch(() => null)
          if (nv?.pending && nv.pending.at * 1000 >= start.current - 5000) {
            setPhase('blocked') // customizations conflict / rolled back: the old version keeps running
            qc.invalidateQueries()
          } else if (nv?.after && nv.after.at * 1000 >= start.current - 5000) {
            // written by `maxxing update` once the new version answered its health check: the update is over
            setPhase('done')
            qc.invalidateQueries()
            applyUpdate() // load the new version straight away (the success message stays if it cannot)
          } else if (Date.now() - start.current > UPDATE_TIMEOUT_MS) {
            // no result: the update stopped before changing anything (download, signature) or never finished
            setPhase('unknown')
            qc.invalidateQueries()
          }
        }
      } catch {
        wentDown = true
        setPhase('restarting')
      }
    }, 3000)
    return () => clearInterval(id)
  }, [phase, qc])

  if (isLoading || !v) return <Skeleton className="h-36 rounded-xl" />
  // an account of a Hub: its organization updates it (no Update button, no automatic update)
  if (v.managed)
    return (
      <SettingsCard title={t('system.version')} description={t('system.managedUpdates')}>
        <span className="font-mono text-sm" data-testid="version-managed">{v.version}</span>
      </SettingsCard>
    )
  const upToDate = v.behind === 0
  return (
    <SettingsCard
      title={t('system.version')}
      actions={
        <Button variant="outline" size="sm" onClick={() => useWhatsNew.getState().show(null)}>
          <Sparkles /> {t('whatsnew.title')}
        </Button>
      }
    >
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
        <div className="flex flex-wrap items-center gap-3">
          <span className="text-2xl font-semibold tracking-tight tabular-nums">v{v.version}</span>
          <code className="rounded bg-muted px-1.5 font-mono text-xs">{v.commit?.slice(0, 7)}</code>
          {v.behind == null ? (
            <Badge variant="muted">{t('system.unknownLatest')}</Badge>
          ) : upToDate ? (
            <Badge variant="success">{t('system.upToDate')}</Badge>
          ) : (
            <Badge variant="warning">{t('system.behind', { n: v.behind })}</Badge>
          )}
          <Button
            variant="ghost"
            size="sm"
            loading={check.isPending || !!v.checking}
            onClick={() => check.mutate(undefined, { onError: () => toast.error(t('system.checkFailed')) })}
            aria-label={t('system.check')}
          >
            <RefreshCw /> {t('system.check')}
          </Button>
          {v.checked_at ? (
            <span className="text-xs text-muted-foreground">{t('system.checkedAt', { when: fmtRelative(v.checked_at, lang) })}</span>
          ) : null}
        </div>
        {v.behind == null && v.checked_at && !v.checking && !check.isPending ? (
          <p className="text-[13px] text-muted-foreground">{t('system.unknownLatestDesc')}</p>
        ) : null}
        {v.license?.enabled && !!v.license.move_error && (
          <p className="text-[13px] text-muted-foreground">
            <GitBranch className="mr-1.5 inline size-3.5 align-[-2px]" />
            {t('system.licenseMoving', { error: v.license.move_error })}
          </p>
        )}
        {!v.license?.enabled && !!v.license?.moved_to_git && (
          <p className="text-[13px] text-muted-foreground">
            <GitBranch className="mr-1.5 inline size-3.5 align-[-2px]" />
            {t('system.movedToGit', { date: new Date(v.license.moved_to_git * 1000).toLocaleDateString(lang) })}
          </p>
        )}
        {!!v.custom?.count && (
          <p className="text-[13px] text-muted-foreground" title={v.custom.titles.join('\n')}>
            <Wrench className="mr-1.5 inline size-3.5 align-[-2px]" />
            {t('system.customs', { count: v.custom.count })}
          </p>
        )}
        {(v.pending || v.custom?.rebase) && phase !== 'running' && phase !== 'restarting' && (
          <Callout
            tone="warning"
            title={v.pending?.reason === 'conflict' || v.custom?.rebase ? t('system.pendingConflict', { version: v.pending?.target_version || '' }) : t('system.pendingRolledBack', { version: v.pending?.target_version || '' })}
            action={
              <Button size="sm" variant="outline" asChild>
                <Link to={`/sessions?path=${encodeURIComponent(updateTopic)}&new=1`}>{t('system.askClaude')}</Link>
              </Button>
            }
          >
            {v.pending?.reason === 'conflict' || v.custom?.rebase ? t('system.pendingConflictDesc') : t('system.pendingRolledBackDesc')}
          </Callout>
        )}
        {phase === 'idle' && <UpdateReportView v={v} />}
        {phase === 'idle' && !upToDate && v.behind != null && !v.pending && !v.custom?.rebase && (
          <UpdatePlan
            v={v}
            updating={update.isPending}
            onUpdate={async () => {
              const ok = await confirm({ title: t('system.updateTitle'), description: t('system.updateDesc'), confirmText: t('system.update') })
              if (!ok) return
              update.mutate(undefined, {
                onSuccess: () => {
                  start.current = Date.now()
                  setPhase('running')
                },
              })
            }}
          />
        )}
        {(phase === 'running' || phase === 'restarting') && (
          <div className="grid gap-2" aria-live="polite">
            <div className="flex items-center gap-2 text-sm">
              <Spinner /> {phase === 'running' ? t('system.updating') : t('system.restarting')} <span className="text-muted-foreground tabular-nums">{elapsed}s</span>
            </div>
            <ProgressBar value={phase === 'running' ? 40 : 80} />
          </div>
        )}
        {phase === 'unknown' && (
          <Callout
            tone="warning"
            title={t('system.updateUnknown')}
            action={
              <Button size="sm" variant="outline" onClick={() => setPhase('idle')}>
                {t('common.retry')}
              </Button>
            }
          >
            {t('system.updateUnknownDesc')}
          </Callout>
        )}
        {phase === 'done' && (
          <Callout
            tone="success"
            title={t('system.updated')}
            action={
              <Button size="sm" onClick={() => window.location.reload()}>
                {t('error.reload')}
              </Button>
            }
          >
            {t('system.updatedDesc')}
          </Callout>
        )}
        <SettingRow label={t('system.autoUpdate')} description={t('system.autoUpdateHint')} htmlFor="mx-auto-update" className="py-4 first:pt-4 last:pb-4">
          <Switch id="mx-auto-update" checked={v.auto_update?.enabled ?? false} onCheckedChange={(on) => autoUpdate.mutate(on)} />
        </SettingRow>
        {/* why nothing happened: what the last pass of the automatic update decided */}
        {v.auto_update?.enabled && (autoLast || autoTried) && (
          <p className="pb-4 text-xs text-muted-foreground" data-testid="auto-update-last">
            {autoLast && t('system.autoLast', { when: fmtRelative(autoLast.at, lang), what: autoWhat })}
            {autoTried?.version && autoLast?.result !== 'started' && <> {t('system.autoTried', { version: autoTried.version, when: fmtRelative(autoTried.at, lang) })}</>}
          </p>
        )}
      </div>
    </SettingsCard>
  )
}
