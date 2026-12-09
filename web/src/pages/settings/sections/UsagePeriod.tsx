import * as React from 'react'
import { CalendarDays, ChevronLeft, ChevronRight } from 'lucide-react'
import { useLang, useT } from '@/i18n'
import { Button, Segmented } from '@/components/ui'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { EASE_OUT, reducedMotion } from '@/lib/presence'
import { cn } from '@/lib/utils'

/** The period of Settings -> Usage -> Tokens: a preset counted from today, or days picked in the calendar.
 *  Dates are YYYY-MM-DD (the server's `days`, Harness time zone); the arithmetic runs in UTC so that no browser
 *  time zone moves a day. */
export type Preset = 'today' | 'yesterday' | 'week' | 'month' | 'lastmonth' | '3' | '7' | '15' | '30' | '90' | 'all'
export type Period = { p: Preset } | { from: string; to: string }
export type Range = { from: string; to: string } | null

const KEY = 'mx-usage-period'
const BAR: Preset[] = ['today', '3', '7', '15', '30', 'lastmonth', 'all']
const MORE: Preset[] = ['today', 'yesterday', 'week', '3', '15', '30', 'month', 'lastmonth', '90']
const DAY_RE = /^\d{4}-\d{2}-\d{2}$/
const DAY_MS = 864e5

export const toDay = (ms: number) => new Date(ms).toISOString().slice(0, 10)
export const msOf = (d: string) => Date.parse(d + 'T00:00:00Z')
export const addDays = (d: string, n: number) => toDay(msOf(d) + n * DAY_MS)
/** Today in the browser (the server's own `today` replaces it once known). */
export const localToday = () => {
  const n = new Date()
  return toDay(Date.UTC(n.getFullYear(), n.getMonth(), n.getDate()))
}

export function resolve(p: Period, today: string): Range {
  if ('from' in p) return { from: p.from, to: p.to }
  const [y, m] = today.split('-').map(Number)
  switch (p.p) {
    case 'all':
      return null
    case 'today':
      return { from: today, to: today }
    case 'yesterday':
      return { from: addDays(today, -1), to: addDays(today, -1) }
    case 'week':
      return {
        from: addDays(today, -((new Date(msOf(today)).getUTCDay() + 6) % 7)),
        to: today,
      }
    case 'month':
      return { from: toDay(Date.UTC(y, m - 1, 1)), to: today }
    case 'lastmonth':
      return {
        from: toDay(Date.UTC(y, m - 2, 1)),
        to: toDay(Date.UTC(y, m - 1, 0)),
      }
    default:
      return { from: addDays(today, 1 - Number(p.p)), to: today }
  }
}

export function usePeriod(): [Period, (p: Period) => void] {
  const [p, set] = React.useState<Period>(() => {
    try {
      const v = JSON.parse(localStorage.getItem(KEY) || 'null')
      if (v && typeof v.p === 'string' && [...BAR, ...MORE].includes(v.p)) return { p: v.p }
      if (v && DAY_RE.test(v.from) && DAY_RE.test(v.to) && v.from <= v.to) return { from: v.from, to: v.to }
    } catch {
      /* a broken value: the default */
    }
    return { p: '30' }
  })
  const save = React.useCallback((v: Period) => {
    set(v)
    try {
      localStorage.setItem(KEY, JSON.stringify(v))
    } catch {
      /* private mode: kept for this visit */
    }
  }, [])
  return [p, save]
}

const presetLabel = (t: ReturnType<typeof useT>, p: Preset, short: boolean) =>
  /^\d+$/.test(p) ? (short ? t('stats.period.nDaysShort', { count: Number(p) }) : t('stats.period.nDays', { count: Number(p) })) : t(`stats.period.${p}` as 'stats.period.today')

function fmt(lang: string, d: string, o: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat(lang, { timeZone: 'UTC', ...o }).format(new Date(msOf(d)))
}
export const fmtShort = (lang: string, d: string, year = false) =>
  fmt(lang, d, {
    day: 'numeric',
    month: 'short',
    ...(year ? { year: 'numeric' } : {}),
  })

/** "9 déc." / "18 nov. → 2 déc. · 15 days" */
export function rangeText(t: ReturnType<typeof useT>, lang: string, r: { from: string; to: string }, long = false) {
  if (r.from === r.to) return long ? fmt(lang, r.from, { weekday: 'long', day: 'numeric', month: 'long' }) : fmtShort(lang, r.from)
  const n = Math.round((msOf(r.to) - msOf(r.from)) / DAY_MS) + 1
  return `${fmtShort(lang, r.from)} → ${fmtShort(lang, r.to)}` + (long ? ` · ${t('stats.period.days', { count: n })}` : '')
}

/** The presets, the calendar button and the period in words. */
export function PeriodBar({ value, onChange, today, active }: { value: Period; onChange: (p: Period) => void; today: string; active: Set<string> }) {
  const t = useT()
  const lang = useLang()
  const [open, setOpen] = React.useState(false)
  const range = resolve(value, today)
  const custom = 'from' in value || !BAR.includes(value.p)
  return (
    <div className="flex flex-wrap items-center gap-2" data-testid="usage-period">
      <Segmented<Preset | ''>
        value={'p' in value && BAR.includes(value.p) ? value.p : ''}
        onChange={(p) => p && onChange({ p })}
        size="sm"
        aria-label={t('stats.period.label')}
        options={BAR.map((p) => ({ value: p, label: presetLabel(t, p, true) }))}
      />
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <Button
            variant="outline"
            size="sm"
            className={cn('transition-colors duration-300', custom && 'border-primary/50 bg-primary/12 text-foreground')}
            data-testid="usage-period-custom"
          >
            <CalendarDays />
            {custom && range ? rangeText(t, lang, range) : t('stats.period.custom')}
          </Button>
        </PopoverTrigger>
        <PopoverContent sheet align="end" className="w-auto p-0 max-sm:w-full">
          {open && <CalendarPanel value={value} today={today} active={active} onApply={(p) => (onChange(p), setOpen(false))} onCancel={() => setOpen(false)} />}
        </PopoverContent>
      </Popover>
      <span
        key={range ? `${range.from}${range.to}` : 'all'}
        className="animate-in fade-in slide-in-from-bottom-1 duration-300 text-[12.5px] text-muted-foreground tabular-nums sm:ml-auto"
      >
        {range ? <b className="font-medium text-foreground">{rangeText(t, lang, range, true)}</b> : t('stats.period.allHint')}
      </span>
    </div>
  )
}

function CalendarPanel({ value, today, active, onApply, onCancel }: { value: Period; today: string; active: Set<string>; onApply: (p: Period) => void; onCancel: () => void }) {
  const t = useT()
  const lang = useLang()
  const start = resolve(value, today) || { from: today, to: today }
  const [draft, setDraft] = React.useState<{
    from: string
    to: string
    p?: Preset
  }>({ ...start, ...('p' in value ? { p: value.p } : {}) })
  const [anchor, setAnchor] = React.useState<string | null>(null)
  const phone = typeof window !== 'undefined' && window.matchMedia?.('(max-width: 639px)').matches
  // the first month shown: the one before the end of the period (two months side by side), its own on a phone
  const [view, setView] = React.useState(() => monthStart(draft.to, phone ? 0 : -1))
  const months = React.useRef<HTMLDivElement>(null)
  const slide = (dir: number) => {
    setView((v) => monthStart(v, dir))
    const el = months.current
    if (el && !reducedMotion())
      el.animate(
        [
          { transform: `translateX(${dir * 18}px)`, opacity: 0.3 },
          { transform: 'none', opacity: 1 },
        ],
        { duration: 320, easing: EASE_OUT },
      )
  }
  const pick = (d: string) => {
    if (!anchor) {
      setAnchor(d)
      setDraft({ from: d, to: d })
    } else {
      setDraft(d < anchor ? { from: d, to: anchor } : { from: anchor, to: d })
      setAnchor(null)
    }
  }
  const preset = (p: Preset) => {
    const r = resolve({ p }, today)!
    setDraft({ ...r, p })
    setAnchor(null)
    setView(monthStart(r.to, phone ? 0 : -1))
  }
  const n = Math.round((msOf(draft.to) - msOf(draft.from)) / DAY_MS) + 1
  return (
    <div className="flex max-sm:flex-col" data-testid="usage-calendar">
      <div className="flex gap-0.5 border-border p-2 max-sm:overflow-x-auto max-sm:border-b sm:min-w-40 sm:flex-col sm:border-r">
        {MORE.map((p) => (
          <button
            key={p}
            type="button"
            onClick={() => preset(p)}
            className={cn(
              'h-8 shrink-0 rounded-md px-2.5 text-left text-[13px] whitespace-nowrap text-muted-foreground transition-colors duration-200 hover:bg-accent hover:text-foreground max-sm:bg-fill-1',
              draft.p === p && 'bg-primary/15 text-foreground max-sm:bg-primary/15',
            )}
          >
            {presetLabel(t, p, false)}
          </button>
        ))}
      </div>
      <div className="p-3">
        <div className="mb-1.5 flex items-center justify-between gap-2">
          <Button variant="ghost" size="icon-sm" onClick={() => slide(-1)} aria-label={t('stats.period.prev')}>
            <ChevronLeft />
          </Button>
          <span className="text-center text-xs text-muted-foreground">{t('stats.period.hint')}</span>
          <Button variant="ghost" size="icon-sm" onClick={() => slide(1)} disabled={monthStart(view, phone ? 1 : 2) > today} aria-label={t('stats.period.next')}>
            <ChevronRight />
          </Button>
        </div>
        <div ref={months} className="flex justify-center gap-5">
          {(phone ? [0] : [0, 1]).map((i) => (
            <Month key={i} first={monthStart(view, i)} today={today} draft={draft} active={active} onPick={pick} lang={lang} />
          ))}
        </div>
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t pt-2.5 text-[12.5px] text-muted-foreground">
          <span className="tabular-nums">
            {draft.from === draft.to ? fmtShort(lang, draft.from, true) : `${fmtShort(lang, draft.from)} → ${fmtShort(lang, draft.to, true)}`} ·{' '}
            {t('stats.period.days', { count: n })}
          </span>
          <span className="flex gap-1.5">
            <Button variant="ghost" size="sm" onClick={onCancel}>
              {t('common.cancel')}
            </Button>
            <Button size="sm" onClick={() => onApply(draft.p ? { p: draft.p } : { from: draft.from, to: draft.to })} data-testid="usage-calendar-apply">
              {t('stats.period.apply')}
            </Button>
          </span>
        </div>
      </div>
    </div>
  )
}

function monthStart(d: string, add: number) {
  const [y, m] = d.split('-').map(Number)
  return toDay(Date.UTC(y, m - 1 + add, 1))
}

function Month({
  first,
  today,
  draft,
  active,
  onPick,
  lang,
}: {
  first: string
  today: string
  draft: { from: string; to: string }
  active: Set<string>
  onPick: (d: string) => void
  lang: string
}) {
  const [y, m] = first.split('-').map(Number)
  const days = new Date(Date.UTC(y, m, 0)).getUTCDate()
  const lead = (new Date(msOf(first)).getUTCDay() + 6) % 7
  // weekday initials from Monday, in the interface language
  const dows = Array.from({ length: 7 }, (_, i) => fmt(lang, toDay(Date.UTC(2024, 0, 1 + i)), { weekday: 'narrow' }))
  return (
    <div className="w-[238px] max-sm:w-[280px]">
      <h4 className="mb-2 text-center text-[13px] font-semibold capitalize">{fmt(lang, first, { month: 'long', year: 'numeric' })}</h4>
      <div className="grid grid-cols-7 gap-y-0.5">
        {dows.map((d, i) => (
          <div key={i} className="grid h-6 place-items-center text-[11px] text-muted-foreground">
            {d}
          </div>
        ))}
        {Array.from({ length: lead }, (_, i) => (
          <div key={'x' + i} />
        ))}
        {Array.from({ length: days }, (_, i) => {
          const d = toDay(Date.UTC(y, m - 1, i + 1))
          const future = d > today
          const inRange = d >= draft.from && d <= draft.to
          const edge = d === draft.from || d === draft.to
          return (
            <button
              key={d}
              type="button"
              disabled={future}
              onClick={() => onPick(d)}
              data-day={d}
              className={cn(
                'group relative grid h-[34px] place-items-center text-[13px] tabular-nums outline-none max-sm:h-10 disabled:cursor-default disabled:text-muted-foreground/40',
                // the band of the range: from the middle of its first day to the middle of its last one
                "before:absolute before:inset-y-0.5 before:bg-primary/15 before:opacity-0 before:transition-opacity before:duration-300 before:content-['']",
                inRange && draft.from !== draft.to && 'before:opacity-100',
                d === draft.from ? 'before:left-1/2' : 'before:left-0',
                d === draft.to ? 'before:right-1/2' : 'before:right-0',
              )}
            >
              <span
                className={cn(
                  'relative z-[1] grid size-8 place-items-center rounded-lg transition-[background-color,color,transform] duration-200 group-active:scale-90 max-sm:size-[38px]',
                  !future && !edge && 'group-hover:bg-accent group-focus-visible:ring-2 group-focus-visible:ring-ring',
                  edge && 'bg-primary text-primary-foreground shadow-[0_4px_14px_-4px] shadow-primary/70',
                  d === today && !edge && 'ring-1 ring-primary/60',
                )}
              >
                {i + 1}
              </span>
              {!future && active.has(d) && <i className="absolute bottom-1 left-1/2 z-[2] size-[3px] -translate-x-1/2 rounded-full bg-muted-foreground/70" aria-hidden />}
            </button>
          )
        })}
      </div>
    </div>
  )
}

/** Tokens per day: the days of the period (the 29 around a single day), a click keeps only that day. */
export function DayBars({
  days,
  range,
  today,
  onPick,
  label,
}: {
  days: { date: string; tokens: number }[]
  range: Range
  today: string
  onPick: (d: string) => void
  label: (d: string, tokens: number) => string
}) {
  const by = React.useMemo(() => new Map(days.map((d) => [d.date, d.tokens])), [days])
  let from: string, to: string
  if (!range) {
    to = today
    from = addDays(today, -29)
  } else if (range.from === range.to) {
    to = addDays(range.from, 14) > today ? today : addDays(range.from, 14)
    from = addDays(to, -29)
  } else {
    ;({ from, to } = range)
    if (msOf(to) - msOf(from) > 89 * DAY_MS) from = addDays(to, -89) // the server keeps 90 days
  }
  const list: string[] = []
  for (let d = from; d <= to; d = addDays(d, 1)) list.push(d)
  const max = Math.max(1, ...list.map((d) => by.get(d) || 0))
  const [grown, setGrown] = React.useState(reducedMotion())
  React.useEffect(() => {
    if (grown) return
    const id = requestAnimationFrame(() => setGrown(true))
    return () => cancelAnimationFrame(id)
  }, [grown])
  const lang = useLang()
  return (
    <div>
      <div className="flex h-[150px] items-end gap-[3px] border-b" role="list" data-testid="usage-days">
        {list.map((d, i) => {
          const v = by.get(d) || 0
          const sel = !range || (d >= range.from && d <= range.to)
          return (
            <button
              key={d}
              type="button"
              role="listitem"
              onClick={() => onPick(d)}
              title={label(d, v)}
              aria-label={label(d, v)}
              aria-pressed={!!range && range.from === d && range.to === d}
              className="group relative flex h-full min-w-0 flex-1 items-end outline-none"
            >
              <i
                className={cn(
                  'block w-full origin-bottom rounded-t-[4px] rounded-b-[1px] bg-primary transition-[height,opacity,transform] duration-500 group-hover:scale-x-110 group-hover:opacity-80 group-focus-visible:ring-2 group-focus-visible:ring-ring',
                  sel ? 'opacity-100' : 'opacity-35',
                )}
                style={{
                  height: grown ? `${Math.max(1.5, (v / max) * 100)}%` : '0%',
                  transitionDelay: grown ? undefined : `${i * 12}ms`,
                  transitionTimingFunction: EASE_OUT,
                }}
              />
            </button>
          )
        })}
      </div>
      <div className="mt-1 flex justify-between text-[11px] text-muted-foreground">
        <span>{fmtShort(lang, from)}</span>
        <span>{fmtShort(lang, to)}</span>
      </div>
    </div>
  )
}

/** A number that rolls to its new value (600 ms; at once with reduced motion). */
export function useRolling(value: number): number {
  const [shown, setShown] = React.useState(value)
  const from = React.useRef(value)
  React.useEffect(() => {
    if (reducedMotion() || from.current === value) {
      from.current = value
      setShown(value)
      return
    }
    const a = from.current
    const t0 = performance.now()
    let id = 0
    const step = (now: number) => {
      const k = Math.min(1, (now - t0) / 600)
      const v = a + (value - a) * (1 - Math.pow(1 - k, 3))
      from.current = v
      setShown(v)
      if (k < 1) id = requestAnimationFrame(step)
    }
    id = requestAnimationFrame(step)
    return () => cancelAnimationFrame(id)
  }, [value])
  return shown
}
