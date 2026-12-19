import { useRef, type CSSProperties } from 'react'
import { Link, useMatch } from 'react-router'
import { useSessionsUI } from '@/pages/sessions/store'
import { useSessionSeeded, useUsage } from '@/lib/queries'
import { fmtDate, fmtRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import type { UsagePayload, UsageWindow } from '@/lib/types'
import { Sensitive, Tooltip } from '@/components/ui'
import { usePulseOnChange, useTween } from '@/lib/useTween'
import { MeterValue, RingArc, toneText, type MeterTone } from './Meter'

function useFocusedUsage() {
  const sessions = useMatch('/sessions/*')
  const col = useSessionsUI((s) => s.cols.find((c) => c.key === s.focused))
  const { data: session } = useSessionSeeded(sessions && col?.kind === 'session' ? col.id : null)
  return useUsage(true, true, session?.engine_choice, session?.model)
}

function usePlanUsage(payload?: UsagePayload) {
  const t = useT()
  const lang = useLang()
  const engine = payload?.engine
  const codex = engine?.provider === 'chatgpt'
  const plan = engine?.plan_usage
  const u: UsagePayload | undefined = codex ? {
    available: !!plan,
    plan: plan?.plan,
    five_hour: plan?.windows.find((w) => w.minutes === 300) ?? null,
    seven_day: plan?.windows.find((w) => w.minutes === 10080) ?? null,
  } : engine && engine.provider !== 'claude' ? undefined : payload
  if (!u?.available) return null
  const rows = [
    { key: 'five', label: t('usage.fiveHour'), w: u.five_hour },
    { key: 'week', label: t('usage.week'), w: u.seven_day },
  ].filter((r): r is { key: string; label: string; w: UsageWindow & { pct: number } } => Number.isFinite(r.w?.pct)) // no percentage: no row (not "0 % used")
  if (!rows.length) return null
  const reset = (w: UsageWindow) =>
    w.resets_at ? t('usage.resets', { at: fmtDate(w.resets_at, lang, undefined, { dateStyle: undefined, timeStyle: undefined, weekday: 'short', hour: '2-digit', minute: '2-digit' }) }) : null
  const noFive = !u.five_hour && u.plan === 'Ultra' // verified Ultra accounts have no 5-hour window
  /** the details without their title (the sidebar's Claude entry puts its own "Claude quota" heading on top) */
  const lines = (
    <>
      {noFive && <span>{t('usage.noFiveHour')}</span>}
      {rows.map((r) => (
        <span key={r.key} className="tabular-nums">
          {r.label} · {t('usage.used', { pct: used(r.w) })}
          {reset(r.w) && <span className="opacity-70"> · {reset(r.w)}</span>}
        </span>
      ))}
      {u.source === 'turn' && u.seen_at && <span className="max-w-60 opacity-70">{t('usage.seen', { when: fmtRelative(u.seen_at, lang) })}</span>}
    </>
  )
  return { rows, lines, codex, plan: u.plan || null }
}

const used = (w: { pct: number }) => Math.min(100, Math.max(0, Math.round(w.pct)))
const tone = (w: { pct: number }): MeterTone => (used(w) >= 90 ? 'error' : used(w) >= 70 ? 'warn' : undefined)

/** The ring's figures: the 5-hour window as the main ring (the week when there is no 5-hour window), the week as a
 *  thin inner ring when both exist; null without plan usage. */
function usePlanRing(payload?: UsagePayload) {
  const p = usePlanUsage(payload)
  if (!p) return null
  const five = p.rows.find((r) => r.key === 'five')
  const week = p.rows.find((r) => r.key === 'week')
  const main = five ?? week!
  return { ...p, main: { label: main.label, pct: used(main.w), tone: tone(main.w) }, second: five && week ? { label: week.label, pct: used(week.w), tone: tone(week.w) } : null }
}

export function useFocusedRing() {
  const { data } = useFocusedUsage()
  const plan = usePlanRing(data)
  const pct = creditPercent(data?.engine?.quota)
  return pct == null ? plan : { main: { label: data?.engine?.provider_label, pct, tone: tone({ pct }) }, second: null }
}

function creditPercent(q?: NonNullable<UsagePayload['engine']>['quota']) {
  return q && q.limit != null && q.limit > 0 && Number.isFinite(q.used) ? used({ pct: 100 * q.used / q.limit }) : null
}

/** Plan usage as a ring: the main window's arc with its percentage counting in the centre, an optional thin
 *  inner arc (the week). Arcs glide (500 ms) and change colour smoothly (70 % warning, 90 % critical), the ring pops
 *  once when the main level changes; all instant under reduced motion. Presentational: see `useFocusedRing`. */
function PlanRing({
  showMark = false,
  pct,
  tone: mainTone,
  second,
  size = 40,
  label,
  className,
}: {
  showMark?: boolean
  pct: number
  tone: MeterTone
  /** a thin inner ring (the week) */
  second?: { pct: number; tone: MeterTone } | null
  size?: number
  label?: string
  className?: string
}) {
  const ref = useRef<HTMLSpanElement>(null)
  usePulseOnChange(mainTone ?? 'ok', ref)
  const n = Math.round(useTween(pct))
  const w = Math.max(3, Math.round(size / 10)) // main arc: 4 px on a 40 px ring
  const r = size / 2 - w / 2
  const w2 = Math.max(1.5, w / 2)
  const r2 = r - w / 2 - 1.5 - w2 / 2
  return (
    <span ref={ref} role="img" aria-label={label} className={cn('relative inline-flex shrink-0 items-center justify-center', className)} style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden className="absolute inset-0">
        <RingArc r={r} width={w} pct={pct} tone={mainTone} size={size} />
        {second && <RingArc r={r2} width={w2} pct={second.pct} tone={second.tone} size={size} />}
      </svg>
      {/* Claude's sparkle as a faint watermark behind the figure */}
      {showMark && <ClaudeMark className="mx-claude-mark absolute" style={{ width: Math.round(size * 0.52), height: Math.round(size * 0.52) }} />}
      <span
        aria-hidden
        className={cn('relative font-semibold tabular-nums leading-none transition-colors duration-[400ms] ease-out motion-reduce:transition-none', mainTone ? toneText(mainTone) : 'text-foreground')}
        style={{ fontSize: Math.round(size * 0.28) }}
      >
        <Sensitive length={2}>
          {n}
          <span className="text-[0.65em] font-medium">%</span>
        </Sensitive>
      </span>
    </span>
  )
}

/** An eight-ray sparkle in Claude's terracotta, drawn faintly inside the quota ring (a generic glyph drawn here, not
 *  Anthropic's logo); its opacity is `.mx-claude-mark` (globals.css, lighter in light theme). */
function ClaudeMark({ className, style }: { className?: string; style?: CSSProperties }) {
  return (
    <svg viewBox="0 0 12 12" aria-hidden className={cn('shrink-0', className)} style={style} fill="none" stroke="#D97757" strokeLinecap="round">
      <path d="M6 1v10M1 6h10" strokeWidth={1.7} />
      <path d="M2.6 2.6l6.8 6.8M9.4 2.6l-6.8 6.8" strokeWidth={1.3} />
    </svg>
  )
}

/** The sidebar's Claude quota entry (under CPU / RAM / disk): the ring (Claude's sparkle faint inside it) alone in the
 *  folded bar, with "Claude quota · Max" and "5 h 47 % · Week 12 %" beside it once unfolded; the quota and its resets in a
 *  tooltip; a link to Settings -> Usage. The ring keeps its size and place in both states (only the text around it
 *  changes), and it is the same link, so the keyboard focus survives folding. Nothing without plan usage. */
export function ClaudeStatus({ collapsed }: { collapsed?: boolean }) {
  const { data } = useFocusedUsage()
  const ring = usePlanRing(data)
  if (ring) return <PlanStatus key={data?.engine?.provider} c={ring} collapsed={collapsed} />
  const e = data?.engine
  return e && e.provider !== 'claude' ? <EngineQuota e={e} collapsed={collapsed} /> : null
}

/** The sidebar's entry (a link to Settings -> Usage, as the Claude plan's) when the active engine is not paid by the Claude plan: "OpenCode · OpenRouter" and what is left
 *  of the key's credits (a ring when the key has a limit). Nothing to read (another provider): the engine's name only. */
function EngineQuota({ e, collapsed }: { e: NonNullable<UsagePayload['engine']>; collapsed?: boolean }) {
  const t = useT()
  const q = e.quota
  const pct = creditPercent(q)
  const usd = (n: number) => '$' + n.toFixed(2)
  const credit = q ? (typeof q.remaining === 'number' ? t('providers.left', { left: usd(q.remaining) }) : t('providers.spent', { used: usd(q.used) })) : e.model || ''
  const detail = pct == null ? credit : `${pct}% · ${credit}`
  const heading = e.provider_label ? `${e.label} · ${e.provider_label}` : e.label
  return (
    <Tooltip content={<span className="grid gap-1 text-xs"><span className="font-medium">{heading}</span>{detail && <span>{detail}</span>}</span>} side="right">
      <Link
        to="/settings/usage"
        aria-label={`${heading}: ${detail}`}
        data-testid="status-engine"
        className={cn(
          'flex h-[50px] min-w-0 items-center gap-2.5 rounded-md px-0.5 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring',
          collapsed && 'w-11 justify-center px-0',
        )}
      >
        {pct != null ? <PlanRing pct={pct} tone={tone({ pct })} /> : <svg viewBox="0 0 40 40" className="size-10 shrink-0 -rotate-90" aria-hidden>
          <circle cx="20" cy="20" r="16" fill="none" strokeWidth="4" className="stroke-muted" />
        </svg>}
        {!collapsed && (
          <span className="mx-side-reveal grid h-9 min-w-0 flex-1 content-center gap-0.5 leading-tight">
            <span className="truncate text-[13px] font-medium text-foreground">{heading}</span>
            <span className="truncate font-mono text-[11.5px] whitespace-nowrap text-muted-foreground"><Sensitive length={8}>{detail}</Sensitive></span>
          </span>
        )}
      </Link>
    </Tooltip>
  )
}

function PlanStatus({ c, collapsed }: { c: NonNullable<ReturnType<typeof usePlanRing>>; collapsed?: boolean }) {
  const t = useT()
  const lang = useLang()
  const pctText = (n: number) => (lang === 'en' ? `${n}%` : `${n} %`)
  const title = c.codex ? 'Codex' : t('shell.claudeQuota')
  const heading = c.plan ? `${title} · ${c.plan}` : title
  const summary = c.rows.map((r, i) => `${i ? r.label.toLowerCase() : r.label} ${pctText(used(r.w))}`).join(' · ')
  const label = lang === 'en' ? `${heading}: ${summary}` : `${heading} : ${summary}`
  const tip = (
    <div className="grid gap-1.5 text-xs">
      <span className="font-medium">{heading}</span>
      {c.lines}
    </div>
  )
  return (
    <Tooltip content={tip} side="right">
      <Link
        to="/settings/usage"
        aria-label={label}
        data-testid={c.codex ? 'status-codex' : 'status-claude'}
        className={cn(
          'flex h-[50px] min-w-0 items-center gap-2.5 rounded-md px-0.5 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring',
          collapsed && 'w-11 justify-center px-0',
        )}
      >
        <PlanRing showMark={!c.codex} pct={c.main.pct} tone={c.main.tone} second={c.second} size={40} />
        {!collapsed && (
          <span className="mx-side-reveal grid h-9 min-w-0 flex-1 content-center gap-0.5 leading-tight">
            <span className="truncate text-[13px] font-medium text-foreground">{heading}</span>
            <span className="truncate text-[11.5px] whitespace-nowrap text-muted-foreground">
              <Sensitive length={8}>
              {c.rows.map((r, i) => (
                <span key={r.key}>
                  {i > 0 && ' · '}
                  {r.label} <TweenPct pct={used(r.w)} tone={tone(r.w)} render={pctText} />
                </span>
              ))}
              </Sensitive>
            </span>
          </span>
        )}
      </Link>
    </Tooltip>
  )
}

function TweenPct({ pct, tone: tn, render }: { pct: number; tone: MeterTone; render: (n: number) => string }) {
  return <MeterValue pct={pct} tone={tn} render={render} className="font-medium" />
}
