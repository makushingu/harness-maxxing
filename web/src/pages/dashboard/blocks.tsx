// Renders API.md Card blocks with native components. Every user value goes through <Sensitive>.
import * as React from 'react'
import { Link } from 'react-router'
import { ArrowDownRight, ArrowUpRight, ChevronRight } from 'lucide-react'
import type { Block, StatBlock, TimelineBlock, Tone } from '@/lib/types'
import { cn, safeNext } from '@/lib/utils'
import { useLang } from '@/i18n'
import { NamedIcon, ProgressBar, Sensitive, Skeleton, StatusDot } from '@/components/ui'
import { reducedMotion } from '@/lib/presence'
import { Chart, compact } from './charts'
import { armPrompt } from '@/features/agents/EditWithClaude'
import { InViewContext } from './inview'
import { Avatar, Crumbs, Level, Pill, Rings, Spark, toneColor } from './rich'

const Markdown = React.lazy(() => import('@/components/ui/markdown').then((m) => ({ default: m.Markdown })))

const toneText: Record<Tone, string> = { ok: 'text-success', warn: 'text-warning', error: 'text-destructive' }

function fmtValue(v: string | number, lang: string) {
  return typeof v === 'number' ? compact(v, lang) : v
}

/** A number that glides to its value: from 0 when it first shows, from the old value when it changes (ease-out,
 *  ~0.6 s; only the text changes, nothing is laid out again). Strings and reduced motion show the value at once. */
/** False while the card is below the fold and has not been seen yet (its animations wait, see index.tsx). */
export const InView = InViewContext

function useCountUp(value: string | number, ms = 600): string | number {
  const inView = React.useContext(InView)
  const [shown, setShown] = React.useState<string | number>(() => (typeof value === 'number' && !reducedMotion() ? 0 : value))
  const from = React.useRef(typeof value === 'number' ? 0 : null)
  React.useEffect(() => {
    if (typeof value !== 'number' || reducedMotion()) {
      setShown(value)
      return
    }
    if (!inView) return                       // keeps 0 until the card is seen, then counts up
    const start = typeof from.current === 'number' ? from.current : value
    if (start === value) {
      setShown(value)
      return
    }
    const int = Number.isInteger(value) && Number.isInteger(start)
    const t0 = performance.now()
    let raf = 0
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / ms)
      const v = start + (value - start) * (1 - Math.pow(1 - k, 3))
      from.current = v
      setShown(k < 1 ? (int ? Math.round(v) : v) : value)
      if (k < 1) raf = requestAnimationFrame(step)
    }
    raf = requestAnimationFrame(step)
    return () => cancelAnimationFrame(raf)
  }, [value, ms, inView])
  return shown
}

/** Rows of a list / tiles of a grid: they rise in one after the other when they first show (28 ms apart). */
const rise = (i: number) => ({ className: 'mx-rise', style: { '--i': Math.min(i, 10) } as React.CSSProperties })

/** Internal links stay in the SPA; external ones open in a new tab. A path that a browser reads as another site
 *  ("/\\site.com", a tab or a line break after the "/") is neither: plain text. */
export function SmartLink({ href, className, children }: { href: string; className?: string; children: React.ReactNode }) {
  if (href.startsWith('/') && safeNext(href) === href)
    return (
      <Link to={href} className={className} onClick={() => armPrompt(href)}>
        {children}
      </Link>
    )
  if (!/^https?:/i.test(href)) return <span className={className}>{children}</span>
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow" className={className}>
      {children}
    </a>
  )
}

function Delta({ delta }: { delta: string | number }) {
  const s = String(delta)
  const neg = s.trim().startsWith('-') || s.trim().startsWith('−')
  const pos = /^\+|^\d/.test(s.trim()) && !neg && s.trim() !== '0'
  const Icon = neg ? ArrowDownRight : ArrowUpRight
  return (
    <span className={cn('inline-flex items-center gap-0.5 text-xs font-medium', neg ? 'text-destructive' : pos ? 'text-success' : 'text-muted-foreground')}>
      {(neg || pos) && <Icon className="size-3.5" />}
      <Sensitive length={3}>{s}</Sensitive>
    </span>
  )
}

function Stat({ b, size = 'lg' }: { b: Omit<StatBlock, 'type'>; size?: 'lg' | 'md' }) {
  const lang = useLang()
  const value = useCountUp(b.value)
  return (
    <div className="grid min-w-0 gap-1">
      <span className="flex min-w-0 items-center gap-1.5 text-[13px] text-muted-foreground">
        {b.live && <StatusDot tone={b.tone ?? 'running'} pulse />}
        <span className="truncate">{b.label}</span>
      </span>
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        <span className={cn('min-w-0 truncate font-semibold tracking-tight', size === 'lg' ? 'text-[28px] leading-9' : 'text-xl leading-7', b.tone && toneText[b.tone])}>
          <Sensitive length={4}>{fmtValue(value, lang)}</Sensitive>
        </span>
        {b.delta != null && b.delta !== '' && <Delta delta={b.delta} />}
      </div>
      {b.hint && <span className="truncate text-xs text-muted-foreground">{b.hint}</span>}
      {b.spark && b.spark.length > 1 && <Spark points={b.spark} kind={b.spark_kind} tone={b.tone} className="mt-1 h-8 w-full" />}
    </div>
  )
}

/** A stat drawn as a tile: its icon in a tinted chip, the value, then its hint or its curve. In a narrow tile (3 side
 *  by side in a small card) the label goes under the value. */
function StatTile({ b, i }: { b: Omit<StatBlock, 'type'>; i: number }) {
  const lang = useLang()
  const value = useCountUp(b.value)
  const col = b.tone ? toneColor[b.tone] : 'var(--primary)'
  const label = (
    <>
      <span className="truncate">{b.label}</span>
      {b.live && <StatusDot tone={b.tone ?? 'running'} pulse className="ml-auto" />}
    </>
  )
  return (
    <div className="@container/tile mx-rise min-w-0 overflow-hidden rounded-xl border bg-sunken" style={{ '--i': i } as React.CSSProperties}>
      <div className="flex h-full flex-col gap-1.5 p-2.5 @[140px]/tile:gap-2 @[140px]/tile:p-3">
        <div className="flex min-w-0 items-center gap-2">
          {b.icon && (
            <span aria-hidden className="flex size-7 shrink-0 items-center justify-center rounded-lg [&_svg]:size-4"
              style={{ background: `color-mix(in oklch, ${col} 14%, transparent)`, color: `color-mix(in oklch, ${col} 85%, var(--foreground))` }}>
              <NamedIcon name={b.icon} className={cn(b.live && b.icon === 'loader' && 'animate-spin [animation-duration:2.4s]')} />
            </span>
          )}
          <span className="hidden min-w-0 flex-1 items-center gap-1.5 text-[12.5px] text-muted-foreground @[140px]/tile:flex">{label}</span>
          <span className={cn('min-w-0 truncate text-xl font-semibold tracking-tight tabular-nums @[140px]/tile:hidden', b.tone && toneText[b.tone])}>
            <Sensitive length={4}>{fmtValue(value, lang)}</Sensitive>
          </span>
        </div>
        <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground @[140px]/tile:hidden">{label}</span>
        <div className="hidden min-w-0 flex-col gap-1 @[140px]/tile:flex @[230px]/tile:flex-row @[230px]/tile:items-end @[230px]/tile:justify-between @[230px]/tile:gap-2">
          <div className="grid min-w-0">
            <span className={cn('truncate font-semibold leading-8 tracking-tight tabular-nums', String(b.value).length > 7 ? 'text-lg' : 'text-2xl', b.tone && toneText[b.tone])}>
              <Sensitive length={4}>{fmtValue(value, lang)}</Sensitive>
            </span>
            {b.delta != null && b.delta !== '' && <Delta delta={b.delta} />}
            {b.hint && <span className="truncate text-xs text-muted-foreground">{b.hint}</span>}
          </div>
          {b.spark && b.spark.length > 1 && <Spark points={b.spark} kind={b.spark_kind} tone={b.tone} className="h-7 w-full shrink-0 @[230px]/tile:mb-1 @[230px]/tile:h-8 @[230px]/tile:w-[52%] @[230px]/tile:max-w-28" />}
        </div>
      </div>
    </div>
  )
}

const pct = (at: number, b: TimelineBlock) => Math.min(100, Math.max(0, ((at - b.start) / (b.end - b.start)) * 100))

function axisLabel(at: number, span: number, lang: string) {
  const d = new Date(at * 1000)
  return span > 2 * 86400
    ? d.toLocaleDateString(lang, { day: 'numeric', month: 'short' })
    : d.toLocaleTimeString(lang, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
}

/** Width in px of a lane's track (the second grid column), followed on resize. */
function useTrackWidth(ref: React.RefObject<HTMLDivElement | null>) {
  const [w, setW] = React.useState(0)
  React.useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const read = () => setW(el.querySelector<HTMLElement>('[data-track]')?.clientWidth || 0)
    read()
    const ro = new ResizeObserver(read)
    ro.observe(el)
    return () => ro.disconnect()
  }, [ref])
  return w
}

type Lane = TimelineBlock['lanes'][number]

/** How a lane is drawn, from the room between its closest two events: round dots while they stay apart,
 *  thin bars on their exact times when dots would touch, a band when even bars would merge. */
function laneMode(lane: Lane, b: TimelineBlock, width: number): { mode: 'dots' | 'bars' | 'band'; px: number } {
  if (lane.dense) return { mode: 'band', px: 0 }
  const at = lane.events.map((e) => e.at).sort((x, y) => x - y)
  let gap = Infinity
  for (let k = 1; k < at.length; k++) if (at[k] - at[k - 1] > 0) gap = Math.min(gap, at[k] - at[k - 1])
  if (gap === Infinity || !width) return { mode: 'dots', px: Infinity }
  const px = (gap / (b.end - b.start)) * width
  return { mode: px >= 16 ? 'dots' : px >= 5 ? 'bars' : 'band', px }
}

function LaneTrack({ lane, b, i, width }: { lane: Lane; b: TimelineBlock; i: number; width: number }) {
  const lang = useLang()
  const span = b.end - b.start
  const color = lane.color || 'var(--color-primary)'
  const { mode, px } = laneMode(lane, b, width)
  const shown = mode === 'band' ? lane.events.filter((e) => e.state === 'error' || e.state === 'running') : lane.events
  const now = b.now != null ? pct(b.now, b) : null
  const toneOf = (st: string) => (st === 'error' ? 'var(--color-destructive)' : st === 'ok' ? 'var(--color-success)' : color)
  const vars = (e: { at: number }) => ({ '--i': Math.min(i, 10), '--x': Math.round(pct(e.at, b)), left: `${pct(e.at, b)}%` })
  return (
    <div data-track className="relative h-7 rounded-md bg-muted">
      {mode !== 'band' && (
        <div
          className="mx-sweep absolute inset-x-1 top-1/2 h-px -translate-y-1/2"
          style={{ background: `color-mix(in oklab, ${color} 35%, transparent)`, '--i': Math.min(i, 10) } as React.CSSProperties}
        />
      )}
      {mode === 'band' && (
        <div
          className="mx-sweep absolute inset-x-1 top-1/2 h-1.5 -translate-y-1/2 rounded-full"
          style={{
            '--i': Math.min(i, 10),
            background:
              now == null
                ? `color-mix(in oklab, ${color} 45%, transparent)`
                : `linear-gradient(90deg, color-mix(in oklab, var(--color-success) 75%, transparent) ${now}%, color-mix(in oklab, ${color} 40%, transparent) ${now}%)`,
          } as React.CSSProperties}
        />
      )}
      {shown.map((e, j) => {
        const st = e.state || 'ok'
        const tone = toneOf(st)
        const title = e.label || axisLabel(e.at, span, lang)
        if (mode === 'bars' && st !== 'running')
          return (
            <span
              key={j}
              title={title}
              className={cn('mx-dot-in absolute top-1/2 -translate-x-1/2 -translate-y-1/2 rounded-full', px >= 8 ? 'w-[3px]' : 'w-0.5', st === 'error' ? 'h-4' : 'h-3')}
              style={{
                ...vars(e),
                background: st === 'planned' ? `color-mix(in oklab, ${tone} 55%, transparent)` : tone,
                boxShadow: st === 'planned' ? undefined : `0 0 6px color-mix(in oklab, ${tone} 50%, transparent)`,
              } as React.CSSProperties}
            />
          )
        return (
          <span
            key={j}
            title={title}
            className="mx-dot-in absolute top-1/2 size-2.5 -translate-x-1/2 -translate-y-1/2 rounded-full"
            style={{
              ...vars(e),
              background: st === 'planned' ? 'var(--color-card)' : tone,
              border: `2px solid ${tone}`,
              boxShadow: st === 'planned' ? undefined : `0 0 8px color-mix(in oklab, ${tone} 60%, transparent)`,
            } as React.CSSProperties}
          >
            {st === 'running' && (
              <span className="absolute inset-0 rounded-full" style={{ background: tone, animation: 'mx-ping 1.4s ease-out infinite' }} />
            )}
          </span>
        )
      })}
    </div>
  )
}

const laneGrid = 'grid grid-cols-[minmax(0,7.5rem)_1fr] gap-3 sm:grid-cols-[minmax(0,10rem)_1fr]'

/** One lane per row on a start..end axis (a 24 h span is labelled 00:00..24:00 from `start`, so the
 *  server's time zone wins over the browser's): filled dots = done (green ok / red failed), hollow = planned,
 *  pulsing = running, a glowing line = now. Runs too close for dots draw thin bars at their times, and lanes
 *  too dense even for bars (or `dense`) draw a band: done up to now, planned after. */
function Timeline({ b }: { b: TimelineBlock }) {
  const lang = useLang()
  const ref = React.useRef<HTMLDivElement>(null)
  const width = useTrackWidth(ref)
  const span = b.end - b.start
  if (!(span > 0)) return null
  const ticks = [0, 0.25, 0.5, 0.75, 1].map((f) => b.start + f * span)
  const now = b.now != null && b.now >= b.start && b.now <= b.end ? pct(b.now, b) : null
  return (
    <div className="grid gap-1.5">
      <div ref={ref} className="relative grid gap-1">
        {b.lanes.map((lane, i) => {
          const name = (
            <span className="block truncate text-[13px] font-medium text-foreground/90">
              <Sensitive length={8}>{lane.name}</Sensitive>
            </span>
          )
          return (
            <div key={i} className={cn(laneGrid, 'mx-rise items-center')} style={{ '--i': Math.min(i, 10) } as React.CSSProperties}>
              <div className="min-w-0" title={lane.sub}>
                {lane.href ? (
                  <SmartLink href={lane.href} className="hover:underline">
                    {name}
                  </SmartLink>
                ) : (
                  name
                )}
                {lane.sub && <span className="block truncate text-[11px] text-muted-foreground">{lane.sub}</span>}
              </div>
              <LaneTrack lane={lane} b={b} i={i} width={width} />
            </div>
          )
        })}
        {now != null && (
          <div className={cn(laneGrid, 'mx-fade pointer-events-none absolute inset-0 [animation-delay:500ms]')}>
            <div />
            <div className="relative">
              <div
                className="absolute -inset-y-1 w-0.5 -translate-x-1/2 rounded-full bg-primary"
                style={{ left: `${now}%`, boxShadow: '0 0 10px var(--color-primary), 0 0 2px var(--color-primary)' }}
              />
            </div>
          </div>
        )}
      </div>
      <div className={laneGrid}>
        <span className="truncate text-[11px] text-muted-foreground">{b.more || ''}</span>
        <div className="relative h-4 text-[11px] tabular-nums text-muted-foreground">
          {ticks.map((at, i) => {
            const last = i === ticks.length - 1
            return (
              <span
                key={i}
                className={cn('absolute', i === 0 ? 'left-0' : last ? 'right-0' : '-translate-x-1/2', i % 2 === 1 && 'hidden sm:inline')}
                style={i === 0 || last ? undefined : { left: `${(i / (ticks.length - 1)) * 100}%` }}
              >
                {span === 86400 ? `${String(i * 6).padStart(2, '0')}:00` : axisLabel(at, span, lang)}
              </span>
            )
          })}
        </div>
      </div>
    </div>
  )
}

export function BlockView({ block }: { block: Block }) {
  const lang = useLang()
  switch (block.type) {
    case 'stat':
      return <Stat b={block} />
    case 'stats':
      if (block.items.some((it) => it.icon))
        return (
          <div className="@container">
            <div className={cn('grid gap-2', block.items.length === 2 ? 'grid-cols-2' : block.items.length === 3 ? 'grid-cols-3' : 'grid-cols-2 @xl:grid-cols-[repeat(auto-fit,minmax(130px,1fr))]')}>
              {block.items.map((it, i) => (
                <StatTile key={i} b={it} i={i} />
              ))}
            </div>
          </div>
        )
      return (
        <div className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-[repeat(auto-fit,minmax(110px,1fr))]">
          {block.items.map((it, i) => (
            <Stat key={i} b={it} size="md" />
          ))}
        </div>
      )
    case 'list':
      if (!block.items.length) return <p className="py-2 text-sm text-muted-foreground">{block.empty || '—'}</p>
      if (block.grid)
        return (
          // sized by the card (container query), not the window: 1 tile per row in a narrow card, up to 3 in a wide one
          <div className="@container">
          <ul className="grid gap-2.5 @2xl:grid-cols-2 @4xl:grid-cols-3">
            {block.items.map((it, i) => {
              const inner = (
                <>
                  {it.icon ? (
                    <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
                      <NamedIcon name={it.icon} />
                    </span>
                  ) : it.emoji ? (
                    <span aria-hidden className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted text-lg">
                      {it.emoji}
                    </span>
                  ) : null}
                  <span className="grid min-w-0 flex-1 gap-0.5">
                    <span className="line-clamp-2 text-sm font-medium">
                      <Sensitive length={10}>{it.title}</Sensitive>
                    </span>
                    {it.subtitle && (
                      <span className="line-clamp-2 text-xs leading-snug text-muted-foreground">
                        <Sensitive length={8}>{it.subtitle}</Sensitive>
                      </span>
                    )}
                  </span>
                  {it.value != null && (
                    <span className="shrink-0 text-sm font-medium tabular-nums">
                      <Sensitive length={3}>{fmtValue(it.value, lang)}</Sensitive>
                    </span>
                  )}
                </>
              )
              const cls = 'group flex h-full items-center gap-3 rounded-lg border bg-sunken px-3 py-2.5'
              return (
                <li key={i} {...rise(i)}>
                  {it.href ? (
                    <SmartLink href={it.href} className={cn(cls, 'outline-none transition-colors hover:border-primary/50 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring')}>
                      {inner}
                    </SmartLink>
                  ) : (
                    <div className={cls}>{inner}</div>
                  )}
                </li>
              )
            })}
          </ul>
          </div>
        )
      return (
        <ul className="-mx-2 grid">
          {block.items.map((it, i) => {
            const inner = (
              <>
                {it.avatar ? (
                  <span className="relative shrink-0">
                    <Avatar a={it.avatar} />
                    {it.status && <StatusDot tone={it.status} className="absolute -right-0.5 -top-0.5 ring-2 ring-card" />}
                  </span>
                ) : (
                  it.status && <StatusDot tone={it.status} className="mt-[7px] self-start" />
                )}
                {it.avatar ? null : it.icon ? (
                  <NamedIcon name={it.icon} className="mt-0.5 shrink-0 self-start text-muted-foreground" />
                ) : it.emoji ? (
                  <span aria-hidden className="w-5 shrink-0 text-center">{it.emoji}</span>
                ) : null}
                <span className="grid min-w-0 flex-1">
                  <span className={cn('truncate text-sm', it.avatar && 'font-medium')}>
                    <Sensitive length={10}>{it.title}</Sensitive>
                  </span>
                  {it.crumbs?.length ? (
                    <Crumbs parts={it.crumbs} />
                  ) : it.subtitle ? (
                    <span className="truncate text-xs text-muted-foreground">
                      <Sensitive length={8}>{it.subtitle}</Sensitive>
                    </span>
                  ) : null}
                </span>
                {!!it.level && <Level n={it.level} />}
                {it.badge ? <Pill text={it.badge.text} tone={it.badge.tone} live={it.badge.live} /> : it.value != null && (
                  <span className="shrink-0 text-sm font-medium tabular-nums">
                    <Sensitive length={3}>{fmtValue(it.value, lang)}</Sensitive>
                  </span>
                )}
                {it.href && <ChevronRight className="size-4 shrink-0 text-muted-foreground opacity-0 transition group-hover:opacity-100" />}
              </>
            )
            const cls = cn('group flex min-h-10 items-center gap-2.5 rounded-md px-2', it.avatar ? 'py-2' : 'py-1.5')
            return (
              <li key={i} {...rise(i)}>
                {it.href ? (
                  <SmartLink href={it.href} className={cn(cls, 'outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring')}>
                    {inner}
                  </SmartLink>
                ) : (
                  <div className={cls}>{inner}</div>
                )}
              </li>
            )
          })}
        </ul>
      )
    case 'chart':
      return (
        <Sensitive placeholder={<div className="h-[140px] rounded-lg bg-muted" />}>
          <Chart kind={block.kind} series={block.series} unit={block.unit} />
        </Sensitive>
      )
    case 'table':
      return (
        <div className="-mx-1 overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b text-left text-xs text-muted-foreground">
                {block.columns.map((c, i) => (
                  <th key={i} className={cn('px-1 py-1.5 font-medium', i > 0 && 'text-right')}>
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.rows.map((r, ri) => (
                <tr key={ri} className="mx-rise border-b last:border-0" style={{ '--i': Math.min(ri, 10) } as React.CSSProperties}>
                  {r.map((cell, ci) => (
                    <td key={ci} className={cn('px-1 py-2', ci > 0 && 'text-right tabular-nums')}>
                      <Sensitive length={4}>{cell == null ? '—' : typeof cell === 'number' ? fmtValue(cell, lang) : cell}</Sensitive>
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
    case 'progress': {
      const ratio = Number(block.max) ? (Number(block.value) / Number(block.max)) * 100 : 0
      const pct = Number.isFinite(ratio) ? ratio : 0
      return (
        <div className="grid gap-1.5">
          <div className="flex justify-between gap-3 text-sm">
            <span className="truncate text-muted-foreground">{block.label}</span>
            <span className="font-medium tabular-nums">
              <Sensitive length={5}>
                {block.format === 'percent'
                  ? `${new Intl.NumberFormat(lang, { maximumFractionDigits: 1 }).format(pct)} %`
                  : `${compact(block.value, lang)} / ${compact(block.max, lang)}${block.unit ? ` ${block.unit}` : ''}`}
              </Sensitive>
            </span>
          </div>
          <ProgressBar value={block.value} max={block.max} tone={pct >= 90 ? 'error' : pct >= 75 ? 'warn' : undefined} label={block.label} grow />
          {block.hint && <span className="text-xs text-muted-foreground">{block.hint}</span>}
        </div>
      )
    }
    case 'markdown':
      return (
        <Sensitive block>
          <React.Suspense fallback={<Skeleton className="h-10" />}>
            {/* a link of the widget may open a pre-filled session (armPrompt) */}
            <div onClickCapture={(e) => armPrompt((e.target as Element).closest?.('a')?.getAttribute('href'))}>
              <Markdown className="text-[13px]">{block.text}</Markdown>
            </div>
          </React.Suspense>
        </Sensitive>
      )
    case 'timeline':
      return <Timeline b={block} />
    case 'rings':
      return <Rings items={block.items} title={block.title} icon={block.icon} />
    default:
      return null
  }
}
