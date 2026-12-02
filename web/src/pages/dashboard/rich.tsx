// The richer pieces of the Card blocks (API.md "Dashboard & extensions"): sparklines, round gauges, list chips
// (avatar, badge, level). Colours come from the theme tokens; a project colour is "hue/chroma" (pcolor).
import * as React from 'react'
import type { ListAvatar, RingItem, Tone } from '@/lib/types'
import { cn } from '@/lib/utils'
import { useLang } from '@/i18n'
import { NamedIcon, Sensitive } from '@/components/ui'
import { projectColor, PROJECT_COLORS } from '@/features/tasks/model'
import { InViewContext } from './inview'
import { compact } from './charts'

export const toneColor: Record<Tone, string> = { ok: 'var(--success)', warn: 'var(--warning)', error: 'var(--destructive)' }
const colorOf = (tone?: Tone | null) => (tone ? toneColor[tone] : 'var(--primary)')

/** A value from 0 to `to` (ease-out) once the card is seen; at once with reduced motion. */
function useGrow(to: number, ms = 900): number {
  const inView = React.useContext(InViewContext)
  const [v, setV] = React.useState(0)
  React.useEffect(() => {
    if (!inView) return
    const id = requestAnimationFrame(() => setV(to))      // the CSS transition does the glide
    return () => cancelAnimationFrame(id)
  }, [to, inView, ms])
  return v
}

/** Small curve (area + line) or bars of the last values, oldest first; the last point is marked. */
export function Spark({ points, kind = 'line', tone, className }: { points: number[]; kind?: 'line' | 'bar'; tone?: Tone | null; className?: string }) {
  const id = React.useId()
  if (points.length < 2) return null
  const max = Math.max(...points, 1)
  const W = 100
  const H = 32
  const col = colorOf(tone)
  if (kind === 'bar') {
    const w = W / points.length
    return (
      <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden className={cn('overflow-visible', className)}>
        {points.map((p, i) => {
          const h = Math.max(p > 0 ? 2 : 1, (p / max) * H)
          return (
            <rect key={i} x={i * w + w * 0.18} y={H - h} width={w * 0.64} height={h} rx={1.2}
              fill={col} opacity={p > 0 ? (i === points.length - 1 ? 1 : 0.55) : 0.18}
              style={{ transformOrigin: `0 ${H}px`, animation: `mx-grow-y 520ms cubic-bezier(0.22,1,0.36,1) ${i * 35}ms backwards` }} />
          )
        })}
      </svg>
    )
  }
  const xy = points.map((p, i) => [(i / (points.length - 1)) * W, H - 2 - (p / max) * (H - 4)] as const)
  // a smooth line: midpoints joined by quadratic curves
  let d = `M${xy[0][0]},${xy[0][1]}`
  for (let i = 1; i < xy.length; i++) {
    const [x0, y0] = xy[i - 1]
    const [x1, y1] = xy[i]
    d += ` Q${x0},${y0} ${(x0 + x1) / 2},${(y0 + y1) / 2}`
    if (i === xy.length - 1) d += ` T${x1},${y1}`
  }
  const last = xy[xy.length - 1]
  return (
    <svg viewBox={`0 0 ${W} ${H}`} preserveAspectRatio="none" aria-hidden className={cn('overflow-visible', className)}>
      <defs>
        <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
          <stop offset="0" stopColor={col} stopOpacity="0.32" />
          <stop offset="1" stopColor={col} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${d} L${W},${H} L0,${H} Z`} fill={`url(#${id})`} style={{ animation: 'mx-fade 700ms ease-out backwards' }} />
      <path d={d} fill="none" stroke={col} strokeWidth={1.75} vectorEffect="non-scaling-stroke" strokeLinecap="round"
        pathLength={1} strokeDasharray="1" style={{ animation: 'mx-draw 900ms cubic-bezier(0.22,1,0.36,1) backwards' }} />
      <circle cx={last[0]} cy={last[1]} r={2.4} fill={col} vectorEffect="non-scaling-stroke"
        style={{ animation: 'mx-dot-in 400ms ease-out 700ms backwards' }} />
    </svg>
  )
}

function ringText(it: RingItem, lang: string): { main: string; sub?: string } {
  const ratio = Number(it.max) ? (Number(it.value) / Number(it.max)) * 100 : 0
  if (it.format === 'percent') return { main: `${Math.round(Number.isFinite(ratio) ? ratio : 0)}`, sub: '%' }
  return { main: compact(it.value, lang), sub: `/${compact(it.max, lang)}${it.unit ? ` ${it.unit}` : ''}` }
}

function Ring({ it, size }: { it: RingItem; size: number }) {
  const lang = useLang()
  const ratio = Number(it.max) ? Math.min(100, Math.max(0, (Number(it.value) / Number(it.max)) * 100)) : 0
  const shown = useGrow(Number.isFinite(ratio) ? ratio : 0)
  const col = colorOf(it.tone)
  const { main, sub } = ringText(it, lang)
  const stroke = size >= 72 ? 7 : 6
  const r = (size - stroke) / 2
  return (
    <div className="relative shrink-0" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} className="-rotate-90" aria-hidden>
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth={stroke} style={{ stroke: 'color-mix(in oklch, var(--muted-foreground) 16%, transparent)' }} />
        <circle cx={size / 2} cy={size / 2} r={r} fill="none" strokeWidth={stroke} strokeLinecap="round" pathLength={100}
          className="mx-ring-arc" strokeDasharray={`${shown > 0 ? Math.max(shown, 0.5) : 0} 100`} opacity={shown > 0 ? 1 : 0}
          style={{ stroke: col, filter: `drop-shadow(0 0 6px color-mix(in oklch, ${col} 45%, transparent))` }} />
      </svg>
      <span className="absolute inset-0 flex items-center justify-center">
        <Sensitive length={3}>
          <span className="flex items-baseline font-semibold tabular-nums tracking-tight">
            <span className={size >= 72 ? 'text-lg' : 'text-[15px]'}>{main}</span>
            {sub && <span className="text-[10px] font-medium text-muted-foreground">{sub}</span>}
          </span>
        </Sensitive>
      </span>
    </div>
  )
}

/** Round gauges side by side; a lone one with its label, hint and spark beside it. */
export function Rings({ items, title, icon }: { items: RingItem[]; title?: string; icon?: string }) {
  if (!items.length) return null
  if (title)
    // one box: the heading, then the gauges side by side (an engine's plan windows)
    return (
      <div className="grid gap-3 rounded-xl border bg-sunken px-3.5 pb-3 pt-2.5">
        <span className="flex min-w-0 items-center gap-1.5 text-[12.5px] font-medium text-muted-foreground">
          {icon && <NamedIcon name={icon} className="size-3.5 shrink-0" />}
          <span className="truncate">{title}</span>
        </span>
        <div className="grid gap-2" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
          {items.length === 1 && (
            <div className="flex min-w-0 items-center gap-4">
              <Ring it={items[0]} size={72} />
              <div className="grid min-w-0 gap-0.5">
                <span className="truncate text-[13px] font-medium">{items[0].label}</span>
                {items[0].hint && <span className="truncate text-xs text-muted-foreground">{items[0].hint}</span>}
              </div>
            </div>
          )}
          {items.length > 1 && items.map((it, i) => (
            <div key={i} className="mx-rise grid min-w-0 justify-items-center gap-1 text-center" style={{ '--i': i } as React.CSSProperties}>
              <Ring it={it} size={72} />
              <span className="mt-0.5 max-w-full truncate text-[13px] font-medium">{it.label}</span>
              {it.hint && <span className="max-w-full truncate text-[11px] text-muted-foreground">{it.hint}</span>}
            </div>
          ))}
        </div>
      </div>
    )
  if (items.length === 1) {
    const it = items[0]
    return (
      <div className="flex items-center gap-4 rounded-xl border bg-sunken px-3.5 py-3">
        <Ring it={it} size={72} />
        <div className="grid min-w-0 flex-1 gap-0.5">
          <span className="truncate text-[13px] font-medium">{it.label}</span>
          {it.hint && <span className="truncate text-xs text-muted-foreground">{it.hint}</span>}
          {it.spark && it.spark.length > 1 && <Spark points={it.spark} kind="bar" tone={it.tone} className="mt-1.5 h-7 w-full max-w-44" />}
        </div>
      </div>
    )
  }
  return (
    <div className="grid gap-2" style={{ gridTemplateColumns: `repeat(${items.length}, minmax(0, 1fr))` }}>
      {items.map((it, i) => (
        <div key={i} className="mx-rise grid min-w-0 justify-items-center gap-1.5 rounded-xl border bg-sunken px-2 pb-2.5 pt-3 text-center" style={{ '--i': i } as React.CSSProperties}>
          <Ring it={it} size={64} />
          <span className="max-w-full truncate text-[13px] font-medium">{it.label}</span>
          {it.hint && <span className="-mt-1 max-w-full truncate text-[11px] text-muted-foreground">{it.hint}</span>}
        </div>
      ))}
    </div>
  )
}

function hashHue(s: string): number {
  let h = 0
  for (const ch of s) h = (h * 31 + ch.codePointAt(0)!) >>> 0
  return h % 360
}

/** The CSS colour of an avatar: a project colour "hue/chroma", a task colour name, #rrggbb, else a hue from its text. */
export function avatarColor(a: ListAvatar): string {
  const c = a.color || ''
  const m = /^(\d{1,3})\/(0(?:\.\d{1,3})?)$/.exec(c)
  if (m) return `oklch(0.66 ${Math.max(+m[2], 0.03)} ${m[1]})`
  if (/^#[0-9a-f]{6}$/i.test(c) || (PROJECT_COLORS as readonly string[]).includes(c)) return projectColor(c)
  return `oklch(0.66 0.12 ${hashHue(a.text || a.emoji || '?')})`
}

function initials(text: string): string {
  const words = text.split(/[\s\-_./]+/).filter(Boolean)
  const s = words.length > 1 ? words[0][0] + words[1][0] : (words[0] || '?').slice(0, 2)
  return s.toUpperCase()
}

export function Avatar({ a }: { a: ListAvatar }) {
  const col = avatarColor(a)
  return (
    <span aria-hidden className="flex size-8 shrink-0 items-center justify-center rounded-[10px] text-[11px] font-semibold tracking-wide"
      style={{
        background: `color-mix(in oklch, ${col} 16%, transparent)`,
        boxShadow: `inset 0 0 0 1px color-mix(in oklch, ${col} 30%, transparent)`,
        color: `color-mix(in oklch, ${col} 80%, var(--foreground))`,
      }}>
      {a.emoji ? <span className="text-[15px] leading-none">{a.emoji}</span> : initials(a.text || '?')}
    </span>
  )
}

export function Pill({ text, tone, live }: { text: string; tone?: Tone | null; live?: boolean }) {
  const col = live && !tone ? 'var(--primary)' : tone ? toneColor[tone] : 'var(--muted-foreground)'
  return (
    <span className={cn('inline-flex shrink-0 items-center gap-1.5 whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium tabular-nums', live && 'mx-live-pill')}
      style={{
        background: `color-mix(in oklch, ${col} ${tone || live ? 14 : 10}%, transparent)`,
        color: tone || live ? `color-mix(in oklch, ${col} 85%, var(--foreground))` : undefined,
        boxShadow: `inset 0 0 0 1px color-mix(in oklch, ${col} 22%, transparent)`,
      }}>
      {live && (
        <span className="relative inline-flex size-1.5">
          <span className="absolute inline-flex size-full animate-ping rounded-full opacity-70" style={{ background: col }} />
          <span className="relative inline-flex size-full rounded-full" style={{ background: col }} />
        </span>
      )}
      <Sensitive length={4}>{text}</Sensitive>
    </span>
  )
}

/** 1-3 small bars (a priority): grey, amber, red. */
export function Level({ n }: { n: number }) {
  if (!n || n < 1) return null
  const col = n >= 3 ? 'var(--destructive)' : n === 2 ? 'var(--warning)' : 'var(--muted-foreground)'
  return (
    <span aria-hidden className="flex h-3 shrink-0 items-end gap-[2px]">
      {[5, 8, 11].map((h, i) => (
        <span key={i} className="w-[3px] rounded-full" style={{ height: h, background: i < n ? col : 'color-mix(in oklch, var(--muted-foreground) 22%, transparent)' }} />
      ))}
    </span>
  )
}

/** "acme › blog": the first part a little stronger. */
export function Crumbs({ parts }: { parts: string[] }) {
  return (
    <span className="flex min-w-0 items-center gap-1 truncate text-xs text-muted-foreground">
      {parts.map((p, i) => (
        <React.Fragment key={i}>
          {i > 0 && <span className="opacity-50">›</span>}
          <span className={cn('truncate', i === 0 && parts.length > 1 && 'text-foreground/70')}>
            <Sensitive length={6}>{p}</Sensitive>
          </span>
        </React.Fragment>
      ))}
    </span>
  )
}
