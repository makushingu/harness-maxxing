// Tabs mode (Sessions page, per browser; the default): one session on screen, the open sessions as chips above it.
// A chip shows its session (and whether it works, waits for you or failed); click it, Alt+←/→ or swipe on a phone to
// change (a phone: the tabs button, phone.tsx); its cross closes the session; a right click on a chip (a phone: press, then lift without
// moving) opens its menu: Close, Close other tabs, Close tabs to the right / left; drag a chip (a phone: press, then move) to change the order of the open
// sessions (Zones follows it: a session moved out of a stack gets its own column). The other mode, Zones, shows the
// sessions side by side.
import * as React from 'react'
import { ChevronLeft, ChevronRight, X } from 'lucide-react'
import { useT } from '@/i18n'
import { cn } from '@/lib/utils'
import type { Session } from '@/lib/types'
import { Button, DropdownMenuItem, DropdownMenuSeparator, Sensitive, StatusDot, Tooltip, useContextMenu } from '@/components/ui'
import { useSessionsUI, type Col } from './store'
import { topicLabel } from './util'
import { useTabIndicator } from './tabMotion'
import { tabsToClose, type TabCloseCommand } from './tabClose'
import { EASE_OUT, reducedMotion } from '@/lib/presence'

/** Shown first by "Next waiting": a session that finished and was not read, or stopped on an error. */
const waits = (s: Session | undefined) => !!s && s.state !== 'running' && (s.unread || s.state === 'error')

/** Computer: the one button at the top right of the page (phone: in every session's header; Tabs shows the chips of
 *  the open sessions above it, even a single one, Zones hides them) that goes from one way of showing the open sessions to the
 *  other. Tabs = one session on screen, the others as chips; Zones = the sessions next to each other (columns, grid,
 *  layouts). One icon, no text, in the colour of the icons beside it, square blocks as in the logo: it draws the
 *  mode in use with four bars - three tab heads over the
 *  session, or three columns - and the bars move from one picture to the other when the mode changes (globals.css
 *  `.mx-view-glyph`). The tooltip names where a click leads. */
export function ViewSwitch({ className }: { className?: string } = {}) {
  const t = useT()
  const tabs = useSessionsUI((s) => s.tabs)
  const label = tabs ? t('tabs.toZones') : t('tabs.toTabs')
  return (
    <Tooltip content={`${label} (Alt+T)`}>
      <button
        type="button"
        aria-label={label}
        onClick={() => useSessionsUI.getState().setTabs(!tabs)}
        className={cn('inline-flex size-8 shrink-0 items-center justify-center rounded-md transition-colors outline-none hover:bg-accent hover:text-accent-foreground focus-visible:ring-2 focus-visible:ring-ring', className)}
        data-testid="tabs-toggle"
        data-tour="view-switch"
        data-mode={tabs ? 'tabs' : 'zones'}
      >
        <span aria-hidden className="mx-view-glyph" data-kind={tabs ? 'tabs' : 'zones'}>
          <i />
          <i />
          <i />
          <i />
        </span>
      </button>
    </Tooltip>
  )
}

/** Phone: what the session layer puts under the app bar of the session's header (Zones: where you are, PagerDots). */
export const MobileTabsSlot = React.createContext<React.ReactNode>(null)

/** The col shown after `dir` steps from the focused one (wraps around). */
export function stepCol(dir: -1 | 1): Col | null {
  const st = useSessionsUI.getState()
  if (st.cols.length < 2) return null
  const i = Math.max(0, st.cols.findIndex((c) => c.key === st.focused))
  return st.cols[(i + dir + st.cols.length) % st.cols.length]
}

/** Where the chips are scrolled to: kept from one bar to the next (a phone mounts a bar per session). */
let barScroll = 0

/** Chips of the open sessions. `onPick` shows a col (desktop: focus; phone: its URL). */
export function TabsBar({ sessions, onPick, className, compact, edge }: { sessions: Session[] | undefined; onPick: (c: Col) => void; className?: string; /** "Waiting": its number only. */ compact?: boolean; /** Phone: the chips scroll from one edge of the screen to the other (the bar brings its own margin). */ edge?: boolean }) {
  const t = useT()
  const cols = useSessionsUI((s) => s.cols)
  const focused = useSessionsUI((s) => s.focused)
  const byId = React.useMemo(() => new Map((sessions || []).map((s) => [s.id, s])), [sessions])
  const bar = React.useRef<HTMLDivElement>(null)
  const line = React.useRef<HTMLSpanElement>(null)
  useTabIndicator(bar, line, [focused, cols.map((c) => c.key).join(' ')])
  // The chip on screen stays visible in the bar. Only the bar scrolls (scrollIntoView also moves every ancestor that
  // can scroll). A phone gives each session its own bar (it sits in the session's header): a new bar starts where the
  // last one was, without an animation - closing or changing a tab no longer sweeps the chips across the screen.
  const mounted = React.useRef(false)
  React.useLayoutEffect(() => {
    const el = bar.current
    if (!el) return
    const first = !mounted.current
    mounted.current = true
    if (first) el.scrollLeft = barScroll
    const chip = el.querySelector<HTMLElement>('[aria-selected="true"]')
    if (!chip) return
    const pad = parseFloat(getComputedStyle(el).paddingLeft) || 0
    const b = el.getBoundingClientRect()
    const a = { left: b.left + pad, right: b.right - pad }
    const c = chip.getBoundingClientRect()
    const left = c.left < a.left ? el.scrollLeft + c.left - a.left : c.right > a.right ? el.scrollLeft + c.right - a.right : null
    if (left !== null) el.scrollTo({ left, behavior: first ? 'instant' : 'smooth' })
    barScroll = left ?? el.scrollLeft
  }, [focused, cols.length])

  const close = (c: Col) => {
    const go = () => {
      const st = useSessionsUI.getState()
      const wasShown = st.focused === c.key
      st.close(c.key)
      const next = useSessionsUI.getState().cols.find((x) => x.key === useSessionsUI.getState().focused)
      if (wasShown && next) onPick(next)
    }
    // the chip folds away (fades, its width goes), then the session closes
    const chip = bar.current?.querySelector<HTMLElement>(`[data-tab="${CSS.escape(c.key)}"]`)
    if (!chip || reducedMotion()) return go()
    chip.style.pointerEvents = 'none'
    chip.animate([{ opacity: 1, width: `${chip.offsetWidth}px`, minWidth: '0px' }, { opacity: 0, width: '0px', minWidth: '0px', paddingLeft: '0px', paddingRight: '0px' }], { duration: 150, easing: EASE_OUT, fill: 'forwards' }).onfinish = go
  }
  // a chip that comes (a session opened) grows in
  const seenKeys = React.useRef<Set<string> | null>(null)
  React.useLayoutEffect(() => {
    const before = seenKeys.current
    seenKeys.current = new Set(cols.map((c) => c.key))
    if (!before || reducedMotion()) return
    for (const c of cols) {
      if (before.has(c.key)) continue
      bar.current?.querySelector<HTMLElement>(`[data-tab="${CSS.escape(c.key)}"]`)?.animate([{ opacity: 0, transform: 'scale(0.92)' }, { opacity: 1, transform: 'none' }], { duration: 180, easing: EASE_OUT })
    }
  }, [cols])
  // Close several at once (the chip's menu): no fold animation; the session on screen, if it goes, gives way to `keep`.
  const closeMany = (keep: Col, cmd: TabCloseCommand) => {
    const st = useSessionsUI.getState()
    const keys = tabsToClose(st.cols.map((c) => c.key), keep.key, cmd)
    const wasShown = !!st.focused && keys.includes(st.focused)
    for (const k of keys) st.close(k)
    if (wasShown) onPick(keep)
  }
  // One menu for the bar (right click on a chip; a phone: press, then lift without moving - a press that moves drags)
  const ctx = useContextMenu({ touch: false })
  const [menuKey, setMenuKey] = React.useState<string | null>(null)
  const menuAt = cols.findIndex((c) => c.key === menuKey)
  const menuCol = menuAt >= 0 ? cols[menuAt] : null
  const waiting = cols.filter((c) => c.key !== focused && c.kind === 'session' && waits(byId.get(c.id)))
  const { drag, startDrag, dragged } = useTabDrag(bar, (key, x, y) => {
    setMenuKey(key)
    ctx.openAt(x, y)
  })

  if (!cols.length) return null
  return (
    <div className={cn('flex min-w-0 shrink-0 items-center gap-1 border-b bg-sidebar/40 px-1.5 py-1', className)} data-testid="tabs-bar">
      <div ref={bar} role="tablist" onScroll={(e) => (barScroll = e.currentTarget.scrollLeft)} className={cn('relative flex min-w-0 flex-1 items-center gap-0.5 overflow-x-auto overscroll-x-contain [scrollbar-width:none]', edge && 'px-3')}>
        <span
          ref={line}
          aria-hidden
          className="pointer-events-none absolute top-1/2 left-0 z-0 -translate-y-1/2 rounded-md bg-accent opacity-0 transition-[transform,width,opacity] duration-200 ease-[cubic-bezier(0.22,1,0.36,1)]"
        />
        {cols.map((c) => {
          const s = c.kind === 'session' ? byId.get(c.id) : undefined
          const on = c.key === focused
          const title = c.kind === 'new' ? `${t('sessions.newSession')} · ${topicLabel(c.path, t('sessions.root'))}` : (s?.title ?? '…')
          return (
            <div
              key={c.key}
              role="tab"
              aria-selected={on}
              className={cn(
                // computer: the chips share the bar with the page's actions - they narrow (a long title down to 6rem, a short one
                // never below its own width) before the bar scrolls
                'group flex h-8 max-w-48 max-md:max-w-40 max-md:shrink-0 items-center gap-1 rounded-md border pr-0.5 pl-2 pointer-coarse:h-9 pointer-coarse:pr-0 text-[13px] transition-colors',
                'relative z-10 border-transparent mx-tab',
                title.length > 8 && 'md:min-w-24',
                on ? 'font-semibold text-foreground' : 'text-muted-foreground hover:bg-muted hover:text-foreground',
                'select-none [-webkit-touch-callout:none]',
                drag?.key === c.key && 'cursor-grabbing bg-muted text-foreground opacity-90 shadow-md transition-none',
              )}
              data-tab={c.key}
              onPointerDown={(e) => startDrag(e, c.key)}
              onContextMenu={(e) => {
                if (drag) return e.preventDefault()
                setMenuKey(c.key)
                ctx.props.onContextMenu?.(e)
              }}
              style={drag?.key === c.key ? { transform: `translateX(${drag.dx}px)`, zIndex: 30 } : undefined}
            >
              {drag?.over?.key === c.key && <span aria-hidden className={cn('pointer-events-none absolute inset-y-1 w-0.5 rounded-full bg-primary', drag.over.side === 'left' ? '-left-[3px]' : '-right-[3px]')} />}
              <button type="button" className="flex min-w-0 items-center gap-1 outline-none pointer-coarse:self-stretch focus-visible:underline" onClick={() => !dragged() && onPick(c)} title={s ? topicLabel(s.path, t('sessions.root')) : undefined}>
                {s?.state === 'running' ? (
                  <StatusDot tone="running" pulse label={t('sessions.state.running')} />
                ) : s?.state === 'error' ? (
                  <StatusDot tone="error" label={t('sessions.state.error')} />
                ) : s?.unread ? (
                  <StatusDot tone="unread" label={t('sessions.unreadOne')} />
                ) : (
                  <StatusDot tone="idle" className="size-1.5" />
                )}
                <span className="min-w-0 truncate">
                  <Sensitive length={10}>{title}</Sensitive>
                </span>
              </button>
              <button
                type="button"
                aria-label={t('tabs.close')}
                data-tab-close=""
                onClick={() => close(c)}
                className={cn('flex size-5 shrink-0 items-center justify-center rounded-full text-muted-foreground pointer-coarse:h-9 pointer-coarse:w-8 hover:bg-foreground/10 hover:text-foreground', !on && 'md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100')}
              >
                <X className="size-3" />
              </button>
            </div>
          )
        })}
      </div>
      {menuCol &&
        ctx.menu(
          <>
            <DropdownMenuItem onSelect={() => close(menuCol)} data-testid="tab-menu-close">
              {t('tabs.menu.close')}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={cols.length < 2} onSelect={() => closeMany(menuCol, 'others')} data-testid="tab-menu-others">
              {t('tabs.menu.closeOthers')}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={menuAt >= cols.length - 1} onSelect={() => closeMany(menuCol, 'right')} data-testid="tab-menu-right">
              {t('tabs.menu.closeRight')}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={menuAt <= 0} onSelect={() => closeMany(menuCol, 'left')} data-testid="tab-menu-left">
              {t('tabs.menu.closeLeft')}
            </DropdownMenuItem>
          </>,
          { className: 'min-w-52' },
        )}
      {waiting.length > 0 && (
        <Tooltip content={t('tabs.nextWaitingTip')}>
          <Button variant="ghost" size="sm" onClick={() => onPick(waiting[0])} className="shrink-0 gap-1.5 tabular-nums" data-testid="tabs-next-waiting">
            <StatusDot tone="unread" className="size-1.5" />
            {!compact && <span className="max-md:hidden">{t('tabs.nextWaiting')}</span>} {waiting.length}
          </Button>
        </Tooltip>
      )}
    </div>
  )
}

type TabDrag = { key: string; dx: number; over: { key: string; side: 'left' | 'right' } | null }

/** Drag a chip to another place in the bar: with a mouse once it moved 5 px, with a finger after a press of 350 ms
 *  without moving (a quick swipe still scrolls the bar). The drop puts the session beside the chip under the pointer.
 *  A finger that presses and lifts without moving calls `onHold` (the chip's menu) instead. */
function useTabDrag(bar: React.RefObject<HTMLDivElement | null>, onHold: (key: string, x: number, y: number) => void) {
  const [drag, setDrag] = React.useState<TabDrag | null>(null)
  const justDragged = React.useRef(false)
  const startDrag = (e: React.PointerEvent, key: string) => {
    if (e.button !== 0 || (e.target as HTMLElement).closest('[data-tab-close]')) return
    const x0 = e.clientX
    const y0 = e.clientY
    const id = e.pointerId
    const mouse = e.pointerType === 'mouse'
    let active = false
    const begin = () => {
      active = true
      justDragged.current = true
      setDrag({ key, dx: 0, over: null })
    }
    const timer = mouse ? 0 : window.setTimeout(begin, 350)
    const over = (x: number): TabDrag['over'] => {
      for (const el of bar.current?.querySelectorAll<HTMLElement>('[data-tab]') ?? []) {
        if (el.dataset.tab === key) continue
        const r = el.getBoundingClientRect()
        if (x >= r.left && x <= r.right) return { key: el.dataset.tab!, side: x < r.left + r.width / 2 ? 'left' : 'right' }
      }
      // past either end of the bar: first or last
      const all = [...(bar.current?.querySelectorAll<HTMLElement>('[data-tab]') ?? [])].filter((el) => el.dataset.tab !== key)
      if (!all.length) return null
      if (x < all[0].getBoundingClientRect().left) return { key: all[0].dataset.tab!, side: 'left' }
      const last = all[all.length - 1]
      if (x > last.getBoundingClientRect().right) return { key: last.dataset.tab!, side: 'right' }
      return null
    }
    const move = (ev: PointerEvent) => {
      if (ev.pointerId !== id) return
      if (!active) {
        if (mouse && Math.abs(ev.clientX - x0) > 5) begin()
        else if (!mouse && Math.hypot(ev.clientX - x0, ev.clientY - y0) > 8) return end() // a swipe: the bar scrolls
        if (!active) return
      }
      setDrag({ key, dx: ev.clientX - x0, over: over(ev.clientX) })
    }
    const hold = (ev: TouchEvent) => active && ev.preventDefault() // the finger drags the chip, not the bar
    const end = (ev?: PointerEvent) => {
      if (ev && ev.pointerId !== id) return
      window.clearTimeout(timer)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', end)
      window.removeEventListener('pointercancel', end)
      window.removeEventListener('touchmove', hold)
      if (active && ev?.type === 'pointerup') {
        if (!mouse && Math.hypot(ev.clientX - x0, ev.clientY - y0) <= 8) onHold(key, ev.clientX, ev.clientY)
        else {
          const o = over(ev.clientX)
          if (o) useSessionsUI.getState().moveBeside(key, o.key, o.side)
        }
      }
      setDrag(null)
      if (active) window.setTimeout(() => (justDragged.current = false), 0)
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', end)
    window.addEventListener('pointercancel', end)
    window.addEventListener('touchmove', hold, { passive: false })
  }
  return { drag, startDrag, dragged: () => justDragged.current }
}

/** Computer: previous / next session, on the left and right edges of the session (faint until hovered). */
export function TabsArrows({ onPick }: { onPick: (c: Col) => void }) {
  const t = useT()
  const many = useSessionsUI((s) => s.cols.length > 1)
  if (!many) return null
  const step = (dir: -1 | 1) => {
    const c = stepCol(dir)
    if (c) onPick(c)
  }
  const cls =
    'absolute top-1/2 z-20 flex size-10 -translate-y-1/2 items-center justify-center rounded-full border bg-background/95 text-muted-foreground opacity-40 shadow-sm transition-opacity hover:text-foreground hover:opacity-100 focus-visible:opacity-100 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'
  return (
    <>
      <Tooltip content={`${t('sessions.shortcuts.prev')} (Alt+←)`} side="right">
        <button type="button" aria-label={t('sessions.shortcuts.prev')} onClick={() => step(-1)} className={cn(cls, 'left-2')} data-testid="tabs-prev">
          <ChevronLeft className="size-5" />
        </button>
      </Tooltip>
      <Tooltip content={`${t('sessions.shortcuts.next')} (Alt+→)`} side="left">
        <button type="button" aria-label={t('sessions.shortcuts.next')} onClick={() => step(1)} className={cn(cls, 'right-4')} data-testid="tabs-next">
          <ChevronRight className="size-5" />
        </button>
      </Tooltip>
    </>
  )
}
