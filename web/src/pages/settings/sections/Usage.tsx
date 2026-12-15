import * as React from 'react'
import { Link } from 'react-router'
import { BarChart3, Download, RotateCw } from 'lucide-react'
import { keepPreviousData, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { qk, useBudget, useEngines, useProviders, useSaveSettings, useSettings, useUsage } from '@/lib/queries'
import type { TokenCounts, TokenStats, UsageWindow } from '@/lib/types'
import { fmtDate, fmtNumber } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import { Button, EmptyState, Input, ProgressBar, Segmented, Select, Sensitive, Skeleton, Switch } from '@/components/ui'
import { Callout, SettingRow } from '@/features/common'
import { compact } from '@/pages/dashboard/charts'
import { SettingsCard, SectionStack } from './ui'
import { DayBars, PeriodBar, fmtShort, localToday, resolve, usePeriod, useRolling } from './UsagePeriod'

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
    if (text === null) return     // left without typing: keep the saved amount
    const n = text.trim() === '' ? 0 : Number(text.replace(',', '.'))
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
    if (text === null) return     // left without typing: keep the saved amount
    const n = text.trim() === '' ? 0 : Number(text.replace(',', '.'))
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

function Tile({ label, value, hint, num, fmt }: { label: string; value?: string; hint?: string; num?: number; fmt?: (v: number) => string }) {
  const rolled = useRolling(num ?? 0)
  if (num != null && fmt) value = fmt(rolled)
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
  const sum = useRolling(rows.reduce((a, r) => a + r.cost_usd, 0))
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

function TokensCard() {
  const t = useT()
  const defaultEngine = useEngines().data?.default
  const lang = useLang()
  const qc = useQueryClient()
  const [period, setPeriod] = usePeriod()
  const [serverToday, setServerToday] = React.useState<string | null>(null)
  const today = serverToday || localToday() // the server's day (its time zone) once it answered
  const range = resolve(period, today)
  const params = range ? { from: range.from, to: range.to } : {}
  const key = [...qk.stats.tokens, range?.from ?? '', range?.to ?? '']
  // (qk.stats.tokens as a prefix: a turn's end still refreshes it; the previous period stays shown while loading)
  const q = useQuery({ queryKey: key, queryFn: () => api.get<TokenStats>('/api/stats/tokens', params), staleTime: 30_000, placeholderData: keepPreviousData })
  React.useEffect(() => {
    if (q.data?.today && q.data.today !== serverToday) setServerToday(q.data.today)
  }, [q.data?.today, serverToday])
  const active = React.useMemo(() => new Set((q.data?.days || []).filter((d) => d.tokens > 0).map((d) => d.date)), [q.data?.days])
  const [group, setGroup] = React.useState<Group>('projects')
  const [refreshing, setRefreshing] = React.useState(false)
  const refresh = async () => {
    setRefreshing(true)
    try {
      qc.setQueryData(key, await api.get<TokenStats>('/api/stats/tokens', { ...params, force: true }))
    } finally {
      setRefreshing(false)
    }
  }
  const n = (v: number) => compact(v, lang)
  const data = q.data
  const exportQs = range ? `&from=${range.from}&to=${range.to}` : ''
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
      ) : !data || (data.totals.sessions === 0 && !data.days.length) ? (
        <EmptyState compact icon={BarChart3} title={t('stats.empty')} />
      ) : (
        <div className={cn('grid gap-5 transition-opacity duration-300', q.isPlaceholderData && 'opacity-60')}>
          <PeriodBar value={period} onChange={setPeriod} today={today} active={active} />
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-3" data-testid="usage-billing">
            <Tile label={t('stats.total')} num={data.totals.total} fmt={(v) => n(Math.round(v))} hint={t('stats.turns', { count: data.totals.turns })} />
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
                  rows={data.billing.filter((b) => b.kind === 'subscription' || (b.kind === 'key' && b.plan))}
                  empty={t('stats.subNone')}
                  n={n}
                />
                <PayBlock
                  testid="usage-api-cost"
                  title={t('stats.apiCost')}
                  hint={t('stats.apiCostHint')}
                  rows={data.billing.filter((b) => b.kind === 'key' && !b.plan)}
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
          {data.days.length > 0 && (
            <div className="grid gap-1.5">
              <h4 className="flex flex-wrap items-baseline justify-between gap-x-3 text-[13px] font-medium">
                {t('stats.perDay')}
                <span className="text-xs font-normal text-muted-foreground">{t('stats.period.barHint')}</span>
              </h4>
              <DayBars
                days={data.days}
                range={range}
                today={today}
                label={(d, v) => `${fmtShort(lang, d, true)} · ${n(v)}`}
                // a bar: that day alone; the same bar again: back to 30 days
                onPick={(d) => setPeriod(range && range.from === d && range.to === d ? { p: '30' } : { from: d, to: d })}
              />
            </div>
          )}
          <div className="grid gap-2">
            <Segmented<Group>
              value={group}
              onChange={setGroup}
              size="sm"
              aria-label={t('stats.groupBy')}
              options={[
                { value: 'projects', label: t('stats.byProject') },
                { value: 'topics', label: t('stats.byTopic') },
                ...(data.agents?.length ? [{ value: 'agents' as const, label: t('stats.byAgent') }] : []),
                { value: 'sessions', label: t('stats.bySession') },
              ]}
            />
            <div className="-mx-2 overflow-x-auto">
              <table className="w-full text-sm" data-testid="usage-table">
                <thead>
                  <tr className="text-left text-xs text-muted-foreground">
                    <th className="w-2/5 px-2 py-1.5 font-medium">{t(GROUP_KEY[group])}</th>
                    <th className="px-2 py-1.5 text-right font-medium">{t('stats.total')}</th>
                    <th className="px-2 py-1.5 text-right font-medium">{t('stats.costCol')}</th>
                    <th className="px-2 py-1.5 text-right font-medium max-sm:hidden">{t('stats.inOut')}</th>
                    <th className="px-2 py-1.5 text-right font-medium max-md:hidden">{t('stats.cache')}</th>
                    <th className="px-2 py-1.5 text-right font-medium max-sm:hidden">{t('stats.turnsCol')}</th>
                  </tr>
                </thead>
                <tbody className="divide-y">
                  {data.totals.sessions === 0 && (
                    <tr>
                      <td colSpan={6} className="px-2 py-6 text-center text-sm text-muted-foreground">
                        {t('stats.period.none')}
                      </td>
                    </tr>
                  )}
                  {rowsOf(data, group, t('sessions.root'))
                    .slice(0, 50)
                    .map((r) => {
                      const share = data.totals.total ? r.c.total / data.totals.total : 0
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
                          <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums max-sm:hidden">
                            {n(r.c.input)} / {n(r.c.output)}
                          </td>
                          <td className="px-2 py-1.5 text-right text-muted-foreground tabular-nums max-md:hidden">{n(r.c.cache_read + r.c.cache_write)}</td>
                          <td className={cn('px-2 py-1.5 text-right text-muted-foreground tabular-nums max-sm:hidden')}>{fmtNumber(r.c.turns, lang)}</td>
                        </tr>
                      )
                    })}
                </tbody>
              </table>
            </div>
            {/* the same grouping as a file, every row (the table stops at 50); "days" = the chart above */}
            <div className="flex flex-wrap items-center gap-2 pt-1 text-xs text-muted-foreground">
              <span>{t('stats.export')}</span>
              {(['csv', 'json'] as const).map((f) => (
                <Button key={f} asChild variant="outline" size="sm">
                  <a href={`/api/stats/export?group=${group}&format=${f}${exportQs}`} download={`harness-usage-${group}.${f}`} data-testid={`usage-export-${f}`}>
                    <Download /> {f.toUpperCase()}
                  </a>
                </Button>
              ))}
              <Button asChild variant="ghost" size="sm">
                <a href={`/api/stats/export?group=days&format=csv${exportQs}`} download="harness-usage-days.csv">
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
