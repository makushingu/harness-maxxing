// The Usage tab of the Local models page: what each local model did over the last days, and who asked for it (an API
// key of the gateway or Harness itself: dictation, reading aloud). Counted by the server (local_models_usage.py) only
// while the page is on, for the calls that go through Harness.
import * as React from 'react'
import { BarChart3, KeyRound, Sparkles } from 'lucide-react'
import { useLang, useT } from '@/i18n'
import { useLocalUsage } from '@/lib/queries'
import type { LocalUsage, LocalUsageCounts } from '@/lib/types'
import { fmtDuration } from '@/lib/format'
import { cn } from '@/lib/utils'
import { Badge, EmptyState, Skeleton } from '@/components/ui'
import { Chart, compact } from '@/pages/dashboard/charts'
import { SettingsCard } from '@/pages/settings/sections/ui'

const PERIODS = [7, 30] as const

function Tile({ label, value, sub, warn }: { label: string; value: string; sub?: string; warn?: boolean }) {
  return (
    <div className="grid content-start gap-0.5 rounded-xl border bg-card px-4 py-3">
      <span className="text-[12px] text-muted-foreground">{label}</span>
      <span className={cn('text-xl font-semibold tabular-nums', warn && 'text-warning')}>{value}</span>
      {sub && <span className="text-[12px] text-muted-foreground">{sub}</span>}
    </div>
  )
}

/** Tokens, seconds of audio or characters: what a row did, in one short line. */
function did(c: LocalUsageCounts, lang: string, t: ReturnType<typeof useT>) {
  const parts: string[] = []
  if (c.out) parts.push(t('local.usage.tokensInOut', { in: compact(c.in, lang), out: compact(c.out, lang) }))
  else if (c.in) parts.push(t('local.usage.tokensIn', { in: compact(c.in, lang) }))
  if (c.audio_s) parts.push(fmtDuration(Math.round(c.audio_s)))
  if (c.chars) parts.push(t('local.usage.chars', { count: c.chars === 1 ? 1 : compact(c.chars, lang) }))
  return parts.join(' · ') || '—'
}

const fmtMs = (v: number, lang: string) =>
  v >= 1000 ? `${new Intl.NumberFormat(lang, { maximumFractionDigits: v >= 10000 ? 0 : 1 }).format(v / 1000)} s` : `${v} ms`

function Table({ head, rows }: { head: string[]; rows: React.ReactNode[][] }) {
  return (
    <div className="-mx-[var(--pad-card)] overflow-x-auto px-[var(--pad-card)]">
      <table className="w-full min-w-[560px] text-[13px]">
        <thead>
          <tr className="border-b text-left text-[12px] text-muted-foreground">
            {head.map((h, i) => <th key={i} className={cn('py-1.5 pr-3 font-medium', i > 0 && 'text-right')}>{h}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y">
          {rows.map((r, i) => (
            <tr key={i}>
              {r.map((c, j) => <td key={j} className={cn('py-2 pr-3 align-top', j > 0 && 'text-right tabular-nums whitespace-nowrap')}>{c}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Who({ c }: { c: LocalUsage['callers'][number] }) {
  const t = useT()
  if (c.via === 'harness')
    return <span className="flex items-center gap-2"><Sparkles className="size-4 text-primary" /> {t('local.usage.harness')}</span>
  return (
    <span className="flex flex-wrap items-center gap-2">
      <KeyRound className="size-4 text-muted-foreground" />
      <span className={cn(c.revoked && 'text-muted-foreground line-through')}>{c.name || t('local.usage.revoked')}</span>
      {c.default && <Badge variant="muted">{t('local.keys.default')}</Badge>}
    </span>
  )
}

export function Usage() {
  const t = useT()
  const lang = useLang()
  const [days, setDays] = React.useState<number>(30)
  const { data: u, isLoading } = useLocalUsage(days)
  const period = (
    <div className="flex gap-1" role="group" aria-label={t('local.usage.period')}>
      {PERIODS.map((d) => (
        <button key={d} type="button" onClick={() => setDays(d)} aria-pressed={days === d} data-testid={`local-usage-${d}`}
          className={cn('rounded-full border px-3 py-1 text-[12.5px] transition-colors hover:bg-accent max-md:min-h-11 pointer-coarse:min-h-11', days === d && 'border-primary/40 bg-primary/10 font-medium text-primary')}>
          {t('local.usage.days', { count: d })}
        </button>
      ))}
    </div>
  )
  if (isLoading || !u) return <div className="grid gap-3">{[0, 1].map((i) => <Skeleton key={i} className="h-28 rounded-xl" />)}</div>
  const tot = u.total
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4" data-testid="local-usage">
      <div className="flex flex-wrap items-center justify-between gap-3">
        {period}
        <span className="text-[12px] text-muted-foreground">{t('local.usage.scope')}</span>
      </div>
      {!tot.req ? (
        <EmptyState icon={BarChart3} title={t('local.usage.none')} description={t('local.usage.noneDesc')} />
      ) : (
        <>
          <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
            <Tile label={t('local.usage.requests')} value={compact(tot.req, lang)} sub={t('local.usage.avg', { time: fmtMs(tot.avg_ms, lang) })} />
            <Tile label={t('local.usage.tokens')} value={compact(tot.in + tot.out, lang)} sub={t('local.usage.tokensInOut', { in: compact(tot.in, lang), out: compact(tot.out, lang) })} />
            <Tile label={t('local.usage.speed')} value={tot.tps != null ? `${compact(tot.tps, lang)}` : '—'} sub={t('local.usage.speedSub')} />
            <Tile label={t('local.usage.errors')} value={compact(tot.err, lang)} warn={tot.err > 0}
              sub={tot.audio_s ? t('local.usage.audio', { time: fmtDuration(Math.round(tot.audio_s)) }) : undefined} />
          </div>
          <SettingsCard title={t('local.usage.perDay')}>
            <Chart kind="bar" series={[{ name: t('local.usage.requests'), points: u.per_day.map((d) => [Date.parse(`${d.date}T12:00:00`) / 1000, d.req]) }]} />
          </SettingsCard>
          <SettingsCard title={t('local.usage.byModel')} description={t('local.usage.byModelDesc')}>
            <Table
              head={[t('local.usage.model'), t('local.usage.requests'), t('local.usage.did'), t('local.usage.speed'), t('local.usage.time'), t('local.usage.errors')]}
              rows={u.models.map((m) => [
                <code key="m" className="font-mono text-[12.5px] [overflow-wrap:anywhere]">{m.model}</code>,
                compact(m.req, lang), did(m, lang, t), m.tps != null ? compact(m.tps, lang) : '—', fmtMs(m.avg_ms, lang),
                <span key="e" className={cn(m.err > 0 && 'text-warning')}>{m.err}</span>,
              ])}
            />
          </SettingsCard>
          <SettingsCard title={t('local.usage.byCaller')} description={t('local.usage.byCallerDesc')}>
            <Table
              head={[t('local.usage.caller'), t('local.usage.requests'), t('local.usage.did'), t('local.usage.models')]}
              rows={u.callers.map((c) => [<Who key="w" c={c} />, compact(c.req, lang), did(c, lang, t),
                <span key="m" className="text-[12px] text-muted-foreground">{c.models.join(', ')}</span>])}
            />
          </SettingsCard>
        </>
      )}
    </div>
  )
}
