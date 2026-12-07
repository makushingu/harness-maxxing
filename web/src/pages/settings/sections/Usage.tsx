import * as React from 'react'
import { Link } from 'react-router'
import { BarChart3, Download, RotateCw, X } from 'lucide-react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { qk, useBudget, useEngines, useProviders, useSaveSettings, useSettings, useTokenDay, useTokenStats, useUsage } from '@/lib/queries'
import type { TokenCounts, TokenDayStats, TokenStats, UsageWindow } from '@/lib/types'
import { fmtDate, fmtNumber } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import { Button, EmptyState, Input, ProgressBar, Segmented, Select, Sensitive, Skeleton, Switch } from '@/components/ui'
import { Callout, SettingRow } from '@/features/common'
import { Chart, compact } from '@/pages/dashboard/charts'
import { SettingsCard, SectionStack } from './ui'

type Group = 'projects' | 'topics' | 'agents' | 'sessions'
const GROUP_KEY = { projects: 'stats.byProject', topics: 'stats.byTopic', agents: 'stats.byAgent', sessions: 'stats.bySession' } as const
const cost = (v: number) => `$${v.toFixed(v < 10 ? 2 : 0)}`


function QuotaRow({ label, w }: { label: string; w: UsageWindow | null }) {
  const t = useT()
  const lang = useLang()
  if (!w || w.pct == null || !Number.isFinite(w.pct)) return null      // no percentage: no row (not "0 %")
  const pct = Math.min(100, Math.max(0, w.pct))
  return (
    <div className="grid gap-1.5">
      <div className="flex items-baseline justify-between gap-3 text-sm">
        <span className="font-medium">{label}</span>
        <span className="tabular-nums">
          {Math.round(pct)} %
          {w.resets_at && <span className="ml-2 text-xs text-muted-foreground">{t('stats.resets', { at: fmtDate(w.resets_at, lang, undefined, { dateStyle: undefined, timeStyle: undefined, weekday: 'short', hour: '2-digit', minute: '2-digit' }) })}</span>}
        </span>
      </div>
      <ProgressBar value={pct} tone={pct >= 90 ? 'error' : pct >= 70 ? 'warn' : undefined} label={label} />
    </div>
  )
}

function QuotaCard() {
  const t = useT()
  const { data: settings } = useSettings()
  const save = useSaveSettings()
  const on = !!settings?.usage_widget
  const usage = useUsage(on)
  const lang = useLang()
  const fmtRelativeFuture = (at: number) => new Date(at * 1000).toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit' })
  /** A sentence for why the plan usage is missing (never a bare error code). */
  const usageReason = (reason: string | undefined, retryAt: number | undefined) => {
    if (!reason) return t('stats.quotaUnavailable')
    if (reason === 'rate_limited') return t('stats.reason.rate_limited', { when: retryAt ? fmtRelativeFuture(retryAt) : '…' })
    if (reason === 'no_oauth_credentials' || reason === 'api_key' || reason === 'http_401') return t(`stats.reason.${reason}` as const)
    return t('stats.reason.other', { code: reason })
  }
  return (
    <SettingsCard title={t('stats.quota')} description={t('stats.quotaDesc')}>
      <SettingRow label={t('stats.quotaEnable')} description={t('stats.quotaEnableDesc')} htmlFor="mx-usage">
        <Switch id="mx-usage" checked={on} disabled={!settings} onCheckedChange={(v) => save.mutate({ usage_widget: v })} />
      </SettingRow>
      {on && (
        <div className="mt-4 grid gap-4">
          {usage.isPending ? (
            <Skeleton className="h-12" />
          ) : usage.data?.available ? (
            <>
              {usage.data.plan && <p className="text-sm text-muted-foreground">{t('stats.plan', { plan: usage.data.plan })}</p>}
              {!usage.data.five_hour && usage.data.plan === 'Ultra' ? (
                <p className="text-sm">{t('stats.noFiveHour')}</p>
              ) : (
                <QuotaRow label={t('stats.fiveHour')} w={usage.data.five_hour} />
              )}
              <QuotaRow label={t('stats.sevenDay')} w={usage.data.seven_day} />
              {usage.data.stale && (
                <p className="text-xs text-muted-foreground">
                  {t('stats.stale')} {usage.data.retry_at ? t('stats.nextReading', { when: fmtRelativeFuture(usage.data.retry_at) }) : null}
                </p>
              )}
            </>
          ) : (
            <Callout tone="info">{usageReason(usage.data?.reason, usage.data?.retry_at)}</Callout>
          )}
        </div>
      )}
      <OtherEnginesQuota />
    </SettingsCard>
  )
}

/** The credits left on the providers paid by key (OpenRouter): the plan usage above is the Claude subscription's. */
function OtherEnginesQuota() {
  const t = useT()
  const { data } = useProviders(true)
  const rows = (data?.providers || []).filter((p) => p.connected && p.usage)
  if (!rows.length) return null
  const usd = (n: number) => '$' + n.toFixed(2)
  return (
    <ul className="mt-4 grid gap-1 border-t pt-3 text-sm" data-testid="quota-engines">
      {rows.map((p) => (
        <li key={p.id} className="flex flex-wrap gap-x-2">
          <span className="font-medium">{p.label}</span>
          <span className="text-muted-foreground">
            {p.usage!.remaining != null
              ? t('providers.credits', { left: usd(p.usage!.remaining), limit: usd(p.usage!.limit ?? 0) })
              : t('providers.used', { used: usd(p.usage!.used) })}
          </span>
        </li>
      ))}
    </ul>
  )
}

/** The server's daily budget: the amount (saved on Enter or when the field is left) and what today cost so far. */
function BudgetCard() {
  const t = useT()
  const qc = useQueryClient()
  const { data: settings } = useSettings()
  const save = useSaveSettings()
  const budget = useBudget()
  const saved = settings?.daily_budget_usd ?? 0
  const [text, setText] = React.useState<string | null>(null)       // null: not being typed, the saved amount shows
  const commit = () => {
    const n = text === null || text.trim() === '' ? 0 : Number(text.replace(',', '.'))
    setText(null)
    if (!Number.isFinite(n) || n < 0 || n > 100000 || Math.round(n * 100) / 100 === saved) return
    save.mutate({ daily_budget_usd: Math.round(n * 100) / 100 }, { onSettled: () => void qc.invalidateQueries({ queryKey: qk.stats.budget }) })
  }
  const b = budget.data
  const pct = b && b.usd_per_day > 0 ? Math.min(100, (b.spent_today / b.usd_per_day) * 100) : 0
  return (
    <SettingsCard title={t('stats.budget')} description={t('stats.budgetDesc')}>
      <SettingRow label={t('stats.budgetField')} description={t('stats.budgetFieldDesc')} htmlFor="mx-budget">
        <Input
          id="mx-budget"
          data-testid="daily-budget"
          inputMode="decimal"
          className="w-28 text-right tabular-nums"
          disabled={!settings}
          value={text ?? String(saved)}
          onChange={(e) => setText(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur()
          }}
        />
      </SettingRow>
      <SettingRow label={t('stats.budgetHard')} description={t('stats.budgetHardDesc')} htmlFor="mx-budget-hard">
        <Switch id="mx-budget-hard" data-testid="budget-hard" checked={!!settings?.daily_budget_hard} disabled={!settings} onCheckedChange={(v) => save.mutate({ daily_budget_hard: v })} />
      </SettingRow>
      {b && b.usd_per_day > 0 && (
        <div className="mt-4 grid gap-1.5" data-testid="budget-today">
          <div className="flex items-baseline justify-between gap-3 text-sm">
            <span className="font-medium">{t('stats.budgetToday')}</span>
            <span className="tabular-nums">{t('stats.budgetSpent', { spent: b.spent_today.toFixed(2), limit: b.usd_per_day.toFixed(2) })}</span>
          </div>
          <ProgressBar value={pct} tone={b.reached ? 'error' : pct >= 80 ? 'warn' : undefined} label={t('stats.budgetToday')} />
          {b.reached && <p className="text-xs text-muted-foreground">{t(settings?.daily_budget_hard ? 'stats.budgetReachedHard' : 'stats.budgetReached')}</p>}
        </div>
      )}
    </SettingsCard>
  )
}

const SPEND_FACTORS = [0, 2, 3, 5, 10]
const PLAN_PCTS = [0, 50, 70, 80, 90, 95]

/** Usage alerts: the feed says when a day, an agent or a turn leaves the usual range (server/maxxing/usage_alerts.py;
 *  config `alert_spend_factor`, `alert_turn_usd`, `alert_tool_errors`). Nothing is stopped: that is the budgets' job. */
function AlertsCard() {
  const t = useT()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const factor = s?.alert_spend_factor ?? 3
  const saved = s?.alert_turn_usd ?? 0
  const [text, setText] = React.useState<string | null>(null)
  const commit = () => {
    const n = text === null || text.trim() === '' ? 0 : Number(text.replace(',', '.'))
    setText(null)
    if (!Number.isFinite(n) || n < 0 || n > 100000 || Math.round(n * 100) / 100 === saved) return
    save.mutate({ alert_turn_usd: Math.round(n * 100) / 100 })
  }
  const plan = s?.plan_alert_pct ?? 80
  const plans = PLAN_PCTS.includes(plan) ? PLAN_PCTS : [...PLAN_PCTS, plan].sort((a, b) => a - b)
  const factors = SPEND_FACTORS.includes(factor) ? SPEND_FACTORS : [...SPEND_FACTORS, factor].sort((a, b) => a - b)
  return (
    <SettingsCard title={t('stats.alerts')} description={t('stats.alertsDesc')}>
      <SettingRow label={t('stats.alertSpend')} description={t('stats.alertSpendDesc')} htmlFor="mx-alert-spend">
        <Select
          id="mx-alert-spend"
          data-testid="alert-spend"
          className="w-36"
          disabled={!s}
          value={String(factor)}
          onValueChange={(v) => save.mutate({ alert_spend_factor: Number(v) })}
          options={factors.map((f) => ({ value: String(f), label: f ? t('stats.alertSpendTimes', { n: f }) : t('stats.alertOff') }))}
        />
      </SettingRow>
      <SettingRow label={t('stats.alertTurn')} description={t('stats.alertTurnDesc')} htmlFor="mx-alert-turn">
        <Input
          id="mx-alert-turn"
          data-testid="alert-turn"
          inputMode="decimal"
          className="w-28 text-right tabular-nums"
          disabled={!s}
          value={text ?? String(saved)}
          onChange={(e) => setText(e.target.value)}
          onBlur={commit}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur()
          }}
        />
      </SettingRow>
      <SettingRow label={t('stats.alertPlan')} description={t('stats.alertPlanDesc')} htmlFor="mx-alert-plan">
        <Select
          id="mx-alert-plan"
          data-testid="alert-plan"
          className="w-36"
          disabled={!s}
          value={String(plan)}
          onValueChange={(v) => save.mutate({ plan_alert_pct: Number(v) })}
          options={plans.map((p) => ({ value: String(p), label: p ? t('stats.alertPlanFrom', { n: p }) : t('stats.alertOff') }))}
        />
      </SettingRow>
      <SettingRow label={t('stats.alertErrors')} description={t('stats.alertErrorsDesc')} htmlFor="mx-alert-errors">
        <Switch id="mx-alert-errors" data-testid="alert-errors" checked={s?.alert_tool_errors !== false} disabled={!s} onCheckedChange={(v) => save.mutate({ alert_tool_errors: v })} />
      </SettingRow>
    </SettingsCard>
  )
}

/** A job or an agent run stopped by the plan's usage limit starts again after the reset (config `limit_retry`,
 *  `limit_retry_delay_s`; server/maxxing/crons.py limit_retry_at); the owner's sessions only when
 *  `session_limit_retry` is on (off by default; server/maxxing/sessions/limitretry.py). */
function LimitRetryCard() {
  const t = useT()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const saved = s?.limit_retry_delay_s ?? 60
  const [text, setText] = React.useState<string | null>(null)
  const commit = () => {
    const n = text === null || text.trim() === '' ? saved : Number(text)
    setText(null)
    if (!Number.isInteger(n) || n < 0 || n > 3600 || n === saved) return
    save.mutate({ limit_retry_delay_s: n })
  }
  const on = s?.limit_retry !== false
  return (
    <SettingsCard>
      <SettingRow label={t('stats.limitRetry')} description={t('stats.limitRetryDesc')} htmlFor="mx-limit-retry">
        <Switch id="mx-limit-retry" data-testid="limit-retry" checked={on} disabled={!s} onCheckedChange={(v) => save.mutate({ limit_retry: v })} />
      </SettingRow>
      {on && (
        <SettingRow label={t('stats.sessionLimitRetry')} description={t('stats.sessionLimitRetryDesc')} htmlFor="mx-session-limit-retry">
          <Switch
            id="mx-session-limit-retry"
            data-testid="session-limit-retry"
            checked={s?.session_limit_retry === true}
            disabled={!s}
            onCheckedChange={(v) => save.mutate({ session_limit_retry: v })}
          />
        </SettingRow>
      )}
      {on && (
        <SettingRow label={t('stats.limitRetryDelay')} description={t('stats.limitRetryDelayDesc')} htmlFor="mx-limit-retry-delay">
          <Input
            id="mx-limit-retry-delay"
            data-testid="limit-retry-delay"
            inputMode="numeric"
            className="w-28 text-right tabular-nums"
            disabled={!s}
            value={text ?? String(saved)}
            onChange={(e) => setText(e.target.value)}
            onBlur={commit}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.currentTarget.blur()
            }}
          />
        </SettingRow>
      )}
    </SettingsCard>
  )
}

function Tile({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="grid content-start gap-0.5 rounded-lg border bg-fill-1 px-3 py-2.5">
      <span className="text-xs text-muted-foreground">{label}</span>
      <span className="text-lg font-semibold tracking-tight tabular-nums">{value}</span>
      {hint && <span className="text-[11px] text-muted-foreground">{hint}</span>}
    </div>
  )
}

type BillingRow = NonNullable<TokenStats['billing']>[number]

/** One payer block: the total of its rows (subscriptions, or API keys) and one line per subscription / key. */
function PayBlock({ title, hint, rows, empty, testid, n }: { title: string; hint: string; rows: BillingRow[]; empty: string; testid: string; n: (v: number) => string }) {
  const t = useT()
  const sum = rows.reduce((a, r) => a + r.cost_usd, 0)
  return (
    <div className="col-span-2 grid content-start gap-0.5 rounded-lg border bg-fill-1 px-3 py-2.5 sm:col-span-1" data-testid={testid}>
      <span className="text-xs text-muted-foreground">{title}</span>
      <span className="text-lg font-semibold tracking-tight tabular-nums">
        <Sensitive length={4}>{cost(sum)}</Sensitive>
      </span>
      <span className="text-[11px] text-muted-foreground">{hint}</span>
      {rows.length ? (
        <ul className="mt-1.5 grid gap-0.5 border-t pt-1.5 text-[11px] text-muted-foreground">
          {rows.map((r) => (
            <li key={r.id} className="flex min-w-0 items-baseline gap-2">
              <span className="min-w-0 truncate" title={r.key ? `${r.label} · ${r.key}` : r.label}>
                {r.label}
                {r.key && <span className="ml-1 font-mono">{r.key}</span>}
              </span>
              <span className="ml-auto shrink-0 tabular-nums">{t('stats.payTokens', { tokens: n(r.total) })}</span>
              <span className="shrink-0 font-medium text-foreground tabular-nums">
                <Sensitive length={4}>{cost(r.cost_usd)}</Sensitive>
              </span>
            </li>
          ))}
        </ul>
      ) : (
        <span className="mt-1.5 border-t pt-1.5 text-[11px] text-muted-foreground">{empty}</span>
      )}
    </div>
  )
}

function rowsOf(data: TokenStats, group: Group, root: string) {
  if (group === 'projects') return data.projects.map((p) => ({ key: p.name || '~', label: p.name || root, href: null as string | null, c: p as Omit<TokenCounts, 'sessions'> & { sessions?: number } }))
  if (group === 'topics') return data.topics.map((tp) => ({ key: tp.path || '~', label: tp.path ? tp.path.replace(/^projects\//, '').replace('/topics/', ' / ').replace('/agents/', ' · ') : root, href: `/sessions?path=${encodeURIComponent(tp.path)}`, c: tp }))
  if (group === 'agents') return (data.agents || []).map((a) => ({ key: a.path, label: a.label, href: `/sessions?path=${encodeURIComponent(a.path)}`, c: a }))
  return data.sessions.map((s) => ({ key: s.id, label: s.title, href: `/sessions?path=${encodeURIComponent(s.path)}&session=${s.id}`, c: s }))
}

/** The rows of one day (only tokens and cost are kept per day). */
function dayRowsOf(day: TokenDayStats, group: Group, root: string) {
  if (group === 'projects') return day.projects.map((p) => ({ key: p.name || '~', label: p.name || root, href: null as string | null, c: p }))
  if (group === 'topics') return day.topics.map((tp) => ({ key: tp.path || '~', label: tp.path ? tp.label : root, href: `/sessions?path=${encodeURIComponent(tp.path)}`, c: tp }))
  if (group === 'agents') return day.agents.map((a) => ({ key: a.path, label: a.label, href: `/sessions?path=${encodeURIComponent(a.path)}`, c: a }))
  return day.sessions.map((s) => ({ key: s.id, label: s.title, href: `/sessions?path=${encodeURIComponent(s.path)}&session=${s.id}`, c: { ...s, sessions: 1 } }))
}

/** "2026-12-05" as the user reads a day ("Fri, Dec 5"); the date is a calendar day, never shifted by a time zone. */
export function dayLabel(date: string, lang: string) {
  const d = new Date(`${date}T00:00:00Z`)
  return Number.isNaN(d.getTime()) ? date : d.toLocaleDateString(lang, { weekday: 'short', day: 'numeric', month: 'short', timeZone: 'UTC' })
}

/** The tiles of the day picked in the chart: what it used, its cost, the sessions that worked, against the 30 days. */
function DayTiles({ day, days, n }: { day: TokenDayStats; days: TokenStats['days']; n: (v: number) => string }) {
  const t = useT()
  const sum = days.reduce((a, d) => a + d.tokens, 0)
  const active = days.filter((d) => d.tokens > 0).length
  const avg = active ? sum / active : 0
  const top = day.projects[0]
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-4" data-testid="usage-day-tiles">
      <Tile label={t('stats.dayTokens')} value={n(day.totals.total)} hint={avg ? t('stats.dayVsAvg', { x: (day.totals.total / avg).toFixed(1) }) : undefined} />
      <Tile label={t('stats.dayCost')} value={cost(day.totals.cost_usd)} />
      <Tile label={t('stats.daySessions')} value={String(day.totals.sessions)} />
      <Tile
        label={t('stats.dayShare')}
        value={sum ? `${Math.round((day.totals.total / sum) * 100)} %` : '–'}
        hint={top && day.totals.total ? t('stats.dayTop', { name: top.name || t('sessions.root'), pct: Math.round((top.total / day.totals.total) * 100) }) : undefined}
      />
    </div>
  )
}

function TokensCard() {
  const t = useT()
  const defaultEngine = useEngines().data?.default
  const lang = useLang()
  const qc = useQueryClient()
  const q = useTokenStats()
  const [group, setGroup] = React.useState<Group>('projects')
  // a day picked in the chart (or the list): the table and the tiles show who used that day
  const [pickedDay, setPickedDay] = React.useState<string | null>(null)
  const dayQ = useTokenDay(pickedDay)
  const day = pickedDay ? dayQ.data : undefined
  const [refreshing, setRefreshing] = React.useState(false)
  const refresh = async () => {
    setRefreshing(true)
    try {
      qc.setQueryData(qk.stats.tokens, await api.get<TokenStats>('/api/stats/tokens', { force: true }))
      if (pickedDay) await qc.invalidateQueries({ queryKey: qk.stats.day(pickedDay) })
    } finally {
      setRefreshing(false)
    }
  }
  const n = (v: number) => compact(v, lang)
  const data = q.data
  const days = data?.days.slice(-30) || []
  const pickedAt = pickedDay ? days.findIndex((d) => d.date === pickedDay) : -1
  const hasAgents = pickedDay ? !!day?.agents.length : !!data?.agents?.length
  const g: Group = group === 'agents' && !hasAgents ? 'projects' : group     // a day without agents: by project
  const rows = data ? (pickedDay ? (day ? dayRowsOf(day, g, t('sessions.root')) : []) : rowsOf(data, g, t('sessions.root'))) : []
  const whole = pickedDay ? (day?.totals.total ?? 0) : (data?.totals.total ?? 0)
  return (
    <SettingsCard
      title={t('stats.tokens')}
      description={t('stats.tokensDesc')}
      actions={
        <Button variant="ghost" size="sm" onClick={() => void refresh()} loading={refreshing}>
          <RotateCw /> {t('common.refresh')}
        </Button>
      }
    >
      {q.isPending ? (
        <div className="grid gap-3">
          <Skeleton className="h-16" />
          <Skeleton className="h-40" />
        </div>
      ) : !data || data.totals.sessions === 0 ? (
        <EmptyState compact icon={BarChart3} title={t('stats.empty')} />
      ) : (
        <div className="grid gap-5">
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3" data-testid="usage-billing">
            <Tile label={t('stats.total')} value={n(data.totals.total)} hint={t('stats.turns', { count: data.totals.turns })} />
            <Tile label={t('stats.inOut')} value={`${n(data.totals.input)} / ${n(data.totals.output)}`} />
            <Tile label={t('stats.cache')} value={`${n(data.totals.cache_read)} / ${n(data.totals.cache_write)}`} hint={t('stats.cacheHint')} />
            {data.latency?.start_s != null && (
              <Tile
                label={t('stats.turnStart')}
                value={`${data.latency.start_s.toFixed(2)} s`}
                hint={data.latency.first_answer_s != null ? t('stats.turnStartHint', { first: data.latency.first_answer_s.toFixed(1), count: data.latency.turns }) : undefined}
              />
            )}
            {data.billing && (
              <>
                <PayBlock
                  testid="usage-sub-cost"
                  title={t('stats.subCost')}
                  hint={t('stats.subCostHint')}
                  rows={data.billing.filter((b) => b.kind === 'subscription')}
                  empty={t('stats.subNone')}
                  n={n}
                />
                <PayBlock
                  testid="usage-api-cost"
                  title={t('stats.apiCost')}
                  hint={t('stats.apiCostHint')}
                  rows={data.billing.filter((b) => b.kind === 'key')}
                  empty={t('stats.apiNone')}
                  n={n}
                />
              </>
            )}
          </div>
          {data.engines && (data.engines.length > 1 || data.engines.some((e) => !!defaultEngine && e.engine !== defaultEngine)) && (
            <div className="grid gap-1.5" data-testid="usage-engines">
              <h4 className="text-[13px] font-medium">{t('stats.byEngine')}</h4>
              <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
                {data.engines.map((e) => (
                  <Tile key={e.engine} label={e.label} value={n(e.total)} hint={t('stats.engineHint', { cost: `$${e.cost_usd.toFixed(2)}`, count: e.sessions })} />
                ))}
              </div>
            </div>
          )}
          {days.length > 1 && (
            <div className="grid gap-1.5" data-testid="usage-days">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                <h4 className="text-[13px] font-medium">{t('stats.perDay')}</h4>
                <span className="text-xs text-muted-foreground max-sm:hidden">{t('stats.dayHint')}</span>
                <Select
                  className="ml-auto h-8 w-44 max-sm:w-full"
                  aria-label={t('stats.dayPick')}
                  data-testid="usage-day-pick"
                  value={pickedDay ?? 'all'}
                  onValueChange={(v) => setPickedDay(v === 'all' ? null : v)}
                  options={[
                    { value: 'all', label: t('stats.allDays') },
                    ...[...days].reverse().map((d) => ({ value: d.date, label: `${dayLabel(d.date, lang)} · ${n(d.tokens)}` })),
                  ]}
                />
              </div>
              <Chart
                kind="bar"
                series={[{ name: t('stats.total'), points: days.map((d) => [d.date.slice(5), d.tokens]) }]}
                height={150}
                picked={pickedAt >= 0 ? pickedAt : null}
                onPick={(i) => setPickedDay((cur) => (cur === days[i].date ? null : days[i].date))}
              />
            </div>
          )}
          {pickedDay && (
            <div className="grid gap-2" data-testid="usage-day">
              <div className="flex items-center gap-2">
                <h4 className="text-[13px] font-medium">{t('stats.dayShowing', { date: dayLabel(pickedDay, lang) })}</h4>
                <Button variant="ghost" size="sm" className="ml-auto" onClick={() => setPickedDay(null)} data-testid="usage-day-clear">
                  <X /> {t('stats.allDays')}
                </Button>
              </div>
              {day ? <DayTiles day={day} days={days} n={n} /> : <Skeleton className="h-16" />}
            </div>
          )}
          <div className="grid gap-2">
            <Segmented<Group>
              value={g}
              onChange={setGroup}
              size="sm"
              aria-label={t('stats.groupBy')}
              options={[
                { value: 'projects', label: t('stats.byProject') },
                { value: 'topics', label: t('stats.byTopic') },
                ...(hasAgents ? [{ value: 'agents' as const, label: t('stats.byAgent') }] : []),
                { value: 'sessions', label: t('stats.bySession') },
              ]}
            />
            <div className="-mx-2 overflow-x-auto">
              <table className="w-full text-sm" data-testid="usage-table">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="w-2/5 px-2 py-1.5 font-medium">{t(GROUP_KEY[g])}</th>
                    <th className="px-2 py-1.5 text-right font-medium">{t('stats.total')}</th>
                    <th className="px-2 py-1.5 text-right font-medium">{t('stats.costCol')}</th>
                    {pickedDay ? (
                      <th className="px-2 py-1.5 text-right font-medium">{t('stats.shareCol')}</th>
                    ) : (
                      <>
                        <th className="px-2 py-1.5 text-right font-medium max-sm:hidden">{t('stats.inOut')}</th>
                        <th className="px-2 py-1.5 text-right font-medium max-md:hidden">{t('stats.cache')}</th>
                        <th className="px-2 py-1.5 text-right font-medium max-sm:hidden">{t('stats.turnsCol')}</th>
                      </>
                    )}
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {pickedDay && day && !rows.length && (
                    <tr>
                      <td colSpan={3} className="px-2 py-3 text-center text-xs text-muted-foreground">
                        {t('stats.dayNone')}
                      </td>
                    </tr>
                  )}
                  {rows
                    .slice(0, 50)
                    .map((r) => {
                      const share = whole ? r.c.total / whole : 0
                      return (
                        <tr key={r.key}>
                          <td className="max-w-0 px-2 py-1.5">
                            <div className="flex min-w-0 flex-col gap-1">
                              {r.href ? (
                                <Link to={r.href} className="truncate hover:underline">
                                  <Sensitive length={10}>{r.label}</Sensitive>
                                </Link>
                              ) : (
                                <span className="truncate">
                                  <Sensitive length={10}>{r.label}</Sensitive>
                                </span>
                              )}
                              <span className="h-1 rounded-full bg-primary/70" style={{ width: `${Math.max(2, share * 100)}%` }} aria-hidden />
                            </div>
                          </td>
                          <td className="px-2 py-1.5 text-right font-medium tabular-nums">{n(r.c.total)}</td>
                          <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums">
                            <Sensitive length={4}>{cost(r.c.cost_usd)}</Sensitive>
                          </td>
                          {'input' in r.c ? (
                            <>
                              <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums max-sm:hidden">
                                {n(r.c.input)} / {n(r.c.output)}
                              </td>
                              <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums max-md:hidden">{n(r.c.cache_read + r.c.cache_write)}</td>
                              <td className={cn('px-2 py-1.5 text-right text-muted-foreground tabular-nums max-sm:hidden')}>{fmtNumber(r.c.turns, lang)}</td>
                            </>
                          ) : (
                            <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums">{Math.round(share * 100)} %</td>
                          )}
                        </tr>
                      )
                    })}
                </tbody>
              </table>
            </div>
            {/* the same grouping as a file, every row (the table stops at 50); "days" = the chart above */}
            <div hidden={!!pickedDay} className="flex flex-wrap items-center gap-2 pt-1 text-xs text-muted-foreground">
              <span>{t('stats.export')}</span>
              {(['csv', 'json'] as const).map((f) => (
                <Button key={f} asChild variant="outline" size="sm">
                  <a href={`/api/stats/export?group=${g}&format=${f}`} download={`harness-usage-${g}.${f}`} data-testid={`usage-export-${f}`}>
                    <Download /> {f.toUpperCase()}
                  </a>
                </Button>
              ))}
              <Button asChild variant="ghost" size="sm">
                <a href="/api/stats/export?group=days&format=csv" download="harness-usage-days.csv">
                  <Download /> {t('stats.exportDays')}
                </a>
              </Button>
            </div>
          </div>
        </div>
      )}
    </SettingsCard>
  )
}

export function UsageSection() {
  return (
    <SectionStack>
      <BudgetCard />
      <AlertsCard />
      <LimitRetryCard />
      <QuotaCard />
      <TokensCard />
    </SectionStack>
  )
}
