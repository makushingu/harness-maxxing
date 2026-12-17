// The bar at the top of the desktop: the logo, the project spaces (focus.ts), the search, then the server at a
// glance (CPU / RAM / disk and the Claude quota, the figures of the sidebar's status block, which opens under them),
// the widgets of the desktop and the time.
import * as React from 'react'
import { useNavigate } from 'react-router'
import { LayoutDashboard, LayoutGrid, Search } from 'lucide-react'
import { Kbd, MOD, NamedIcon, Popover, PopoverContent, PopoverTrigger, Sensitive, Switch, Tooltip } from '@/components/ui'
import { openPalette } from '@/commands/registry'
import { useLang, useT } from '@/i18n'
import { useDashboard, useDesk, useHealth, useSaveDesk, useSessions, useWorkspace } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { pcVars } from '@/features/pcolor'
import { healthTone, StatusBlock, useHealthRows } from '@/components/shell/HealthIndicator'
import { HelpMenu } from '@/components/shell/HelpMenu'
import { Logo } from '@/components/shell/Logo'
import { MeterBar, MeterIcon, MeterValue, RingArc } from '@/components/shell/Meter'
import { useClaudeRing } from '@/components/shell/UsageIndicator'
import { UpdateIndicator } from '@/components/shell/UpdateIndicator'
import { useFocusProject } from './focus'
import { chooseFocusProject } from './unsaved'

const item = 'flex h-8 shrink-0 items-center gap-2 rounded-md px-2 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:bg-accent'
const dot = { ok: 'bg-success', warn: 'bg-warning', error: 'bg-destructive', idle: 'bg-muted-foreground/40' } as const

function Clock() {
  const [now, setNow] = React.useState(() => new Date())
  React.useEffect(() => {
    const h = setInterval(() => setNow(new Date()), 15_000)
    return () => clearInterval(h)
  }, [])
  return <time className="px-1.5 text-[13px] font-medium tabular-nums whitespace-nowrap max-lg:hidden">{now.toLocaleString(undefined, { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}</time>
}

/** The project spaces: every project, then one per project (its emoji, its colour, a dot while one of its sessions
 *  is unread or running). The strip scrolls when the projects do not fit. */
function Spaces() {
  const t = useT()
  const { data: ws } = useWorkspace()
  const { data: sessions } = useSessions(undefined, false)
  const focus = useFocusProject()
  const marks = React.useMemo(() => {
    const m = new Map<string, 'unread' | 'running'>()
    for (const s of sessions || []) {
      const p = /^projects\/([^/]+)/.exec(s.path)?.[1]
      if (!p) continue
      if (s.unread) m.set(p, 'unread')
      else if (s.state === 'running' && !m.has(p)) m.set(p, 'running')
    }
    return m
  }, [sessions])
  const strip = React.useRef<HTMLDivElement>(null)
  // the space on screen stays in view (picked from a folder, or reached by a link)
  React.useEffect(() => {
    strip.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }, [focus])
  const projects = ws?.projects || []
  if (!projects.length) return <span className="min-w-0 flex-1" />
  const chip = (on: boolean) => cn('mx-desk-space', on && 'bg-accent text-foreground shadow-xs')
  return (
    <div ref={strip} role="toolbar" aria-label={t('desktop.spaces')} data-testid="desk-spaces" className="mx-desk-spaces" onWheel={(e) => e.deltaY && (e.currentTarget.scrollLeft += e.deltaY)}>
      <button type="button" className={chip(!focus)} aria-pressed={!focus} onClick={() => void chooseFocusProject(null, ws, t)}>
        <LayoutGrid className="size-3.5" strokeWidth={1.7} />
        {t('desktop.all')}
      </button>
      {projects.map((p) => {
        const mark = marks.get(p.name)
        return (
          <button key={p.name} type="button" className={chip(focus === p.name)} aria-pressed={focus === p.name} data-space={p.name} style={pcVars(p.color)} data-pc-chip={p.color ? '' : undefined} onClick={() => void chooseFocusProject(p.name, ws, t)}>
            {p.emoji ? <span aria-hidden>{p.emoji}</span> : <i aria-hidden className="mx-desk-space-dot" />}
            <Sensitive length={8}>{p.name}</Sensitive>
            {mark && <i className={cn('size-1.5 shrink-0 rounded-full', mark === 'unread' ? 'bg-primary' : 'animate-pulse bg-success')} aria-hidden />}
          </button>
        )
      })}
    </div>
  )
}

/** CPU / RAM / disk and the Claude quota, always on screen; a click opens the sidebar's own status block (the
 *  health line, the same meters in full, the quota, theme, presentation mode, Help). */
function Status() {
  const t = useT()
  const lang = useLang()
  const { data: health } = useHealth()
  const tone = healthTone(health)
  const rows = useHealthRows()
  const claude = useClaudeRing()
  const pct = (n: number) => (lang === 'en' ? `${n}%` : `${n} %`)
  return (
    <Popover>
      <Tooltip content={t('desktop.status')}>
        <PopoverTrigger asChild>
          <button type="button" className={cn(item, 'gap-3 text-muted-foreground hover:text-foreground')} aria-label={t('desktop.status')} data-testid="desk-status">
            <span className={cn('size-2 shrink-0 rounded-full', dot[tone])} />
            {rows?.map((r) => (
              <span key={r.key} className="flex items-center gap-1.5 text-xs max-xl:hidden" data-testid={`desk-meter-${r.key}`}>
                <MeterIcon icon={r.icon} tone={r.tone} />
                <span className="max-2xl:hidden">{r.label}</span>
                <Sensitive length={3}>{r.pct == null ? <span className="tabular-nums">–</span> : <MeterValue pct={r.pct} tone={r.tone} render={pct} className="font-medium" />}</Sensitive>
                <MeterBar pct={r.pct ?? 0} tone={r.tone} label={r.label} className="h-1 w-8 bg-muted-foreground/15" />
              </span>
            ))}
            {claude && (
              <span className="flex items-center gap-1.5 text-xs max-md:hidden" data-testid="desk-quota">
                <svg width={18} height={18} viewBox="0 0 18 18" aria-hidden className="shrink-0">
                  <RingArc r={7.5} width={3} pct={claude.main.pct} tone={claude.main.tone} size={18} />
                </svg>
                <Sensitive length={8}>
                  <span className="whitespace-nowrap">
                    {claude.main.label} <MeterValue pct={claude.main.pct} tone={claude.main.tone} render={pct} className="font-medium" />
                    {claude.second && (
                      <span className="max-lg:hidden">
                        {' · '}
                        {claude.second.label} <MeterValue pct={claude.second.pct} tone={claude.second.tone} render={pct} className="font-medium" />
                      </span>
                    )}
                  </span>
                </Sensitive>
              </span>
            )}
          </button>
        </PopoverTrigger>
      </Tooltip>
      <PopoverContent align="end" className="mx-frame w-[280px] p-0 [&>div]:border-t-0">
        <StatusBlock tail={<HelpMenu collapsed={false} compact />} />
      </PopoverContent>
    </Popover>
  )
}

/** The widgets kept on the desktop: the dashboard's own, each one put on or taken off (Surface.tsx draws them). */
function WidgetsMenu({ area }: { area: { w: number; h: number } }) {
  const t = useT()
  const [open, setOpen] = React.useState(false)
  const { data } = useDashboard(open)
  const deskQ = useDesk()
  const desk = deskQ.data?.items || []
  // the list is sent whole: until the desktop's widgets are read, a change would replace them all
  const ready = deskQ.isSuccess
  const save = useSaveDesk()
  const toggle = (id: string, on: boolean) => {
    if (!ready) return
    if (!on) return save.mutate(desk.filter((x) => x.id !== id))
    const w = data?.widgets.find((x) => x.id === id)
    const width = w && w.span > 1 ? 460 : 340
    const height = Math.min(520, w?.card?.html ? (w.card.height || 260) + 76 : 300)
    const n = desk.length
    save.mutate([...desk.filter((x) => x.id !== id), { id, x: Math.max(16, area.w - width - 24 - (n % 4) * 28), y: 16 + (n % 4) * 28, w: width, h: height }])
  }
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <Tooltip content={t('desktop.widgets')}>
        <PopoverTrigger asChild>
          <button type="button" className={cn(item, 'text-muted-foreground hover:text-foreground')} aria-label={t('desktop.widgets')} data-testid="desk-widgets-menu">
            <LayoutDashboard className="size-4" />
          </button>
        </PopoverTrigger>
      </Tooltip>
      <PopoverContent align="end" className="w-[300px] p-0">
        <p className="border-b px-3 py-2.5 text-[13px] text-muted-foreground">{t('desktop.widgetsHint')}</p>
        <ul className="max-h-[50dvh] overflow-y-auto p-1.5">
          {(data?.widgets || []).map((w) => {
            const on = desk.some((x) => x.id === w.id)
            return (
              <li key={w.id}>
                <label className="flex h-9 cursor-pointer items-center gap-2.5 rounded-md px-2 text-sm hover:bg-accent">
                  <NamedIcon name={w.icon} className="size-4 shrink-0 text-muted-foreground" />
                  <span className="min-w-0 flex-1 truncate">{w.title}</span>
                  <Switch checked={on} disabled={!ready} onCheckedChange={(v) => toggle(w.id, v)} aria-label={w.title} />
                </label>
              </li>
            )
          })}
        </ul>
      </PopoverContent>
    </Popover>
  )
}

export function TopBar({ area }: { area: { w: number; h: number } }) {
  const t = useT()
  const navigate = useNavigate()
  return (
    <header className="mx-desk-top" data-testid="desk-top">
      <button type="button" className={item} aria-label="Harness Maxxing" onClick={() => navigate('/')}>
        <Logo boot className="[&_img]:size-6" nameClassName="text-sm max-xl:hidden" />
      </button>
      <Spaces />
      <button type="button" onClick={openPalette} data-tour="palette" aria-label={t('palette.open')} className="flex h-8 w-56 shrink-0 items-center gap-2 rounded-md border bg-fill-1 px-2.5 text-sm text-muted-foreground transition hover:border-ring/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring max-lg:w-auto">
        <Search className="size-4 shrink-0" strokeWidth={1.7} />
        <span className="flex-1 truncate text-left max-lg:hidden">{t('palette.search')}</span>
        <Kbd>{MOD} K</Kbd>
      </button>
      <div className="flex shrink-0 items-center gap-1 [&_svg]:[stroke-width:1.7]">
        <UpdateIndicator collapsed />
        <Status />
        <WidgetsMenu area={area} />
        <Clock />
      </div>
    </header>
  )
}
