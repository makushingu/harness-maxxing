// Phone: how the open sessions are reached, one session on screen in both modes.
// The mode is picked by the Tabs / Zones switch of the header (ViewSwitch); each mode has its own way, never both:
// - Tabs: a tap on the tabs button (top right, the number of open sessions in a square, as in a mobile browser) drops
//   a menu of the open sessions under it: tap one to show it, its cross closes it, New session; a long press on one opens
//   its menu (Close, Close other tabs, Close the tabs above / below). A swipe made while reading changes nothing.
// - Zones: no tabs button; the open sessions lie side by side and a sideways swipe drags the session under the finger
//   and brings the next one in, while the app bar and the dots (where you are) stay still. Not from the edges of the
//   screen: they belong to the system's back gesture (Android, iOS).
import * as React from 'react'
import { Plus, X } from 'lucide-react'
import { useT } from '@/i18n'
import { cn } from '@/lib/utils'
import type { Session } from '@/lib/types'
import { EASE_OUT, reducedMotion } from '@/lib/presence'
import { DropdownMenuItem, DropdownMenuSeparator, Popover, PopoverAnchor, PopoverContent, Sensitive, StatusDot, useContextMenu } from '@/components/ui'
import { useSessionsUI, type Col } from './store'
import { topicLabel } from './util'
import { tabsToClose, type TabCloseCommand } from './tabClose'

/** What the tabs button needs: given by the session layer (MobileOverlay). */
export const PhoneTabs = React.createContext<{ sessions: Session[] | undefined; onPick: (c: Col) => void; onNew: () => void; openList: (from: HTMLElement) => void } | null>(null)

/** A session drawn beside the one on screen (Zones, phone), to slide in under the finger: it is not "seen" (unread
 *  stays), takes no focus and no tap. */
export const PeekPage = React.createContext(false)

/** Width of the strips along the left and right edges where a swipe is left to the system (back gesture). */
export const EDGE = 28
/** Space between two pages while one is dragged (px; the pages' `0.75rem`). */
export const GAP = 12

export function PhoneTabsButton({ className }: { className?: string }) {
  const t = useT()
  const ctx = React.useContext(PhoneTabs)
  const n = useSessionsUI((s) => s.cols.length)
  const tabs = useSessionsUI((s) => s.tabs)
  const box = React.useRef<HTMLSpanElement>(null)
  // the number changes (a session opened or closed): it bumps
  const was = React.useRef(n)
  React.useLayoutEffect(() => {
    if (was.current !== n && !reducedMotion()) box.current?.animate([{ transform: 'scale(1.3)' }, { transform: 'none' }], { duration: 260, easing: EASE_OUT })
    was.current = n
  }, [n])
  if (!ctx || !tabs) return null
  return (
      <button
        type="button"
        aria-label={t('tabs.phone.open', { n })}
        onClick={(e) => ctx.openList(e.currentTarget)}
        className={cn('inline-flex size-10 shrink-0 items-center justify-center rounded-md outline-none active:bg-accent focus-visible:ring-2 focus-visible:ring-ring', className)}
        data-testid="phone-tabs"
      >
        <span ref={box} aria-hidden className="grid h-[19px] min-w-[19px] place-items-center rounded-[5px] border-2 border-current px-0.5 text-[11px] leading-none font-semibold tabular-nums">
          {n > 99 ? '99+' : n}
        </span>
      </button>
  )
}

/** The menu of the open sessions, under the tabs button that opened it (`anchor`): one for the session layer (it stays
 *  open while the session on screen changes). */
export function PhoneTabsMenu({ open, onOpenChange, anchor }: { open: boolean; onOpenChange: (o: boolean) => void; anchor: React.RefObject<{ getBoundingClientRect: () => DOMRect } | null> }) {
  const t = useT()
  const ctx = React.useContext(PhoneTabs)!
  const cols = useSessionsUI((s) => s.cols)
  const focused = useSessionsUI((s) => s.focused)
  const byId = React.useMemo(() => new Map((ctx.sessions || []).map((s) => [s.id, s])), [ctx.sessions])
  const list = React.useRef<HTMLUListElement>(null)
  // the list opens: its rows rise in one after the other, the session on screen in view
  React.useEffect(() => {
    if (!open) return
    requestAnimationFrame(() => {
      const ul = list.current
      if (!ul) return
      ul.querySelector('[aria-current="true"]')?.scrollIntoView({ block: 'nearest' })
      if (reducedMotion()) return
      ul.querySelectorAll<HTMLElement>(':scope > li').forEach((li, i) =>
        li.animate([{ opacity: 0, transform: 'translateY(-6px)' }, { opacity: 1, transform: 'none' }], { duration: 200, delay: 20 + Math.min(i, 8) * 22, easing: EASE_OUT, fill: 'backwards' }),
      )
    })
  }, [open])
  const pick = (c: Col) => {
    if (c.key !== focused) ctx.onPick(c)
    onOpenChange(false)
  }
  const close = (c: Col) => {
    const st = useSessionsUI.getState()
    const wasShown = st.focused === c.key
    const el = list.current?.querySelector<HTMLElement>(`[data-tab="${CSS.escape(c.key)}"]`)
    const go = () => {
      st.close(c.key)
      const now = useSessionsUI.getState()
      const next = now.cols.find((x) => x.key === now.focused)
      if (wasShown && next) ctx.onPick(next)
      if (!now.cols.length) onOpenChange(false)
    }
    // the row folds away, the others close the gap
    if (!el || reducedMotion()) return go()
    const h = el.offsetHeight
    el.animate([{ opacity: 1, height: `${h}px` }, { opacity: 0, height: '0px', marginTop: '-0.375rem' }], { duration: 180, easing: EASE_OUT, fill: 'forwards' }).onfinish = go
  }
  // a long press on a row (a right click with a mouse): its menu; "right" / "left" of the bar are below / above here
  const menu = useContextMenu()
  const [menuKey, setMenuKey] = React.useState<string | null>(null)
  const menuAt = cols.findIndex((c) => c.key === menuKey)
  const menuCol = menuAt >= 0 ? cols[menuAt] : null
  const closeMany = (keep: Col, cmd: TabCloseCommand) => {
    const st = useSessionsUI.getState()
    const keys = tabsToClose(st.cols.map((c) => c.key), keep.key, cmd)
    const wasShown = !!st.focused && keys.includes(st.focused)
    for (const k of keys) st.close(k)
    if (wasShown) ctx.onPick(keep)
  }
  return (
    <Popover open={open} onOpenChange={onOpenChange}>
      <PopoverAnchor virtualRef={anchor as React.RefObject<{ getBoundingClientRect: () => DOMRect }>} />
      <PopoverContent
        align="end"
        sideOffset={4}
        aria-label={t('tabs.phone.title', { n: cols.length })}
        onOpenAutoFocus={(e) => e.preventDefault()}
        // a tap in the row's menu (portaled outside the list) keeps the list open
        onInteractOutside={(e) => e.target instanceof Element && e.target.closest('[data-testid="context-menu"]') && e.preventDefault()}
        className="flex max-h-[min(70dvh,32rem)] w-[min(21rem,calc(100vw-16px))] flex-col rounded-xl p-1.5"
        data-testid="phone-tabs-sheet"
      >
        <ul ref={list} className="grid min-h-0 flex-1 content-start gap-0.5 overflow-y-auto" data-testid="phone-tabs-list">
          {cols.map((c) => {
            const s = c.kind === 'session' ? byId.get(c.id) : undefined
            const on = c.key === focused
            const title = c.kind === 'new' ? t('sessions.newSession') : (s?.title ?? '…')
            const place = topicLabel(c.kind === 'new' ? c.path : (s?.path ?? ''), t('sessions.root'))
            return (
              <li
                key={c.key}
                data-tab={c.key}
                aria-current={on}
                onContextMenu={(e) => {
                  setMenuKey(c.key)
                  menu.props.onContextMenu?.(e)
                }}
                onTouchStart={(e) => {
                  setMenuKey(c.key)
                  menu.props.onTouchStart?.(e)
                }}
                onTouchMove={menu.props.onTouchMove}
                onTouchEnd={menu.props.onTouchEnd}
                onTouchCancel={menu.props.onTouchCancel}
                className={cn('flex min-h-12 items-center overflow-hidden rounded-lg transition-colors', on ? 'bg-primary/15' : 'active:bg-accent')}
              >
                <button type="button" onClick={() => pick(c)} className="flex min-w-0 flex-1 items-center gap-2.5 self-stretch py-1.5 pl-2.5 text-left outline-none focus-visible:underline">
                  {s?.state === 'running' ? (
                    <StatusDot tone="running" pulse label={t('sessions.state.running')} />
                  ) : s?.state === 'error' ? (
                    <StatusDot tone="error" label={t('sessions.state.error')} />
                  ) : s?.unread ? (
                    <StatusDot tone="unread" label={t('sessions.unreadOne')} />
                  ) : (
                    <StatusDot tone="idle" />
                  )}
                  <span className="grid min-w-0">
                    <span className={cn('truncate text-[14px]', on ? 'font-semibold text-primary' : 'font-medium')}>
                      <Sensitive>{title}</Sensitive>
                    </span>
                    <span className="truncate text-[12px] text-muted-foreground">{place}</span>
                  </span>
                </button>
                <button type="button" aria-label={t('tabs.close')} onClick={() => close(c)} className="grid size-11 shrink-0 place-items-center text-muted-foreground outline-none active:text-foreground focus-visible:ring-2 focus-visible:ring-ring" data-testid="phone-tab-close">
                  <X className="size-4" />
                </button>
              </li>
            )
          })}
        </ul>
        <div className="mt-1 border-t pt-1">
          <button
            type="button"
            onClick={() => {
              onOpenChange(false)
              ctx.onNew()
            }}
            className="flex h-11 w-full items-center gap-2.5 rounded-lg px-2.5 text-sm font-medium text-muted-foreground outline-none active:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
            data-testid="phone-tabs-new"
          >
            <Plus className="size-4" /> {t('sessions.newSession')}
          </button>
        </div>
      </PopoverContent>
      {open &&
        menuCol &&
        menu.menu(
          <>
            <DropdownMenuItem onSelect={() => close(menuCol)} data-testid="tab-menu-close">
              {t('tabs.menu.close')}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem disabled={cols.length < 2} onSelect={() => closeMany(menuCol, 'others')} data-testid="tab-menu-others">
              {t('tabs.menu.closeOthers')}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={menuAt <= 0} onSelect={() => closeMany(menuCol, 'left')} data-testid="tab-menu-left">
              {t('tabs.menu.closeAbove')}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={menuAt >= cols.length - 1} onSelect={() => closeMany(menuCol, 'right')} data-testid="tab-menu-right">
              {t('tabs.menu.closeBelow')}
            </DropdownMenuItem>
          </>,
          { className: 'min-w-52' },
        )}
    </Popover>
  )
}

/** Zones, phone: where the session on screen is among the open ones (a dot each, a count past 9). The dot of the
 *  session on screen is long and coloured; while a session is dragged, it shrinks and the next one grows by how far
 *  the drag went (`--pager-p` of the track, in pages), then they finish at the pace of the slide. One element per dot:
 *  the dots keep their spacing and never overlap. */
export function PagerDots({ index, count }: { index: number; count: number }) {
  const t = useT()
  if (count < 2) return null
  const label = t('tabs.phone.position', { i: index + 1, n: count })
  if (count > 9)
    return (
      <div className="flex h-6 items-center justify-center" role="img" aria-label={label} data-testid="pager-dots">
        <span className="rounded-full bg-fill-1 px-2.5 py-0.5 text-[12px] font-medium text-muted-foreground tabular-nums">
          {index + 1} / {count}
        </span>
      </div>
    )
  return (
    <div className="flex h-6 items-center justify-center gap-1.5" role="img" aria-label={label} data-testid="pager-dots">
      {Array.from({ length: count }, (_, i) => (
        <span key={i} className="mx-pager-dot" style={{ '--d': `calc(${i - index} - var(--pager-p, 0))` } as React.CSSProperties} />
      ))}
    </div>
  )
}

const SLIDE = 'cubic-bezier(0.22, 1, 0.36, 1)'

/** Zones, phone: puts the pages of the track `dx` px off their places, in `ms` (0 = now). Written straight on the few
 *  elements that move - the 3 pages, the app bar and the dots of the one on screen - never as a custom property of
 *  the track: an inherited property makes the browser restyle every node of the 3 sessions at each move of the
 *  finger (the stutter). The app bar and the dots move back by the same offset, so they stay still. */
export function placePages(track: HTMLElement, dx: number, ms = 0) {
  const w = track.clientWidth + GAP
  const tr = ms ? `transform ${ms}ms ${SLIDE}` : 'none'
  for (const p of track.querySelectorAll<HTMLElement>(':scope > [data-page]')) {
    const k = Number(p.dataset.page)
    p.style.transition = tr
    p.style.transform = `translate3d(${k * w + dx}px, 0, 0)`
    if (k !== 0) continue
    for (const a of p.querySelectorAll<HTMLElement>('[data-appbar], [data-tabs]')) {
      a.style.transition = tr
      a.style.transform = dx ? `translate3d(${-dx}px, 0, 0)` : ''
    }
    for (const d of p.querySelectorAll<HTMLElement>('[data-testid=pager-dots]')) {
      d.style.setProperty('--pager-ms', `${ms}ms`)
      d.style.setProperty('--pager-p', String(-dx / w))
    }
  }
}

/** Zones, phone: stops what is moving where it is (no transition), before the pages change places. */
function holdPages(track: HTMLElement) {
  for (const n of track.querySelectorAll<HTMLElement>(':scope > [data-page], [data-page="0"] [data-appbar], [data-page="0"] [data-tabs]')) n.style.transition = 'none'
}

/** Zones, phone: the sideways drag of the pages (placePages, once per frame); `go(dir)` shows the neighbour once the
 *  slide ended; `touched()` asks for the neighbours when a finger lands (they are mounted a moment after a change, not
 *  during the slide). Vertical moves stay the thread's scroll: the direction is decided on the first moves (before the
 *  browser starts scrolling) and kept until the finger lifts. */
export function usePager(track: React.RefObject<HTMLElement | null>, on: boolean, has: { prev: boolean; next: boolean }, go: (dir: -1 | 1) => void, touched?: () => void) {
  const hasNow = React.useRef(has)
  hasNow.current = has
  const goNow = React.useRef(go)
  goNow.current = go
  const touchedNow = React.useRef(touched)
  touchedNow.current = touched
  React.useEffect(() => {
    const el = track.current
    if (!el || !on) return
    let g: { x: number; y: number; lock: 'x' | 'y' | null; dx: number; samples: [number, number][] } | null = null
    let settling = 0
    let frame = 0
    const flush = () => {
      frame = 0
      if (g) placePages(el, g.dx)
    }
    // the slide that ends the gesture: from where the finger left the page, as fast as it went (150-320 ms)
    const settle = (dir: -1 | 0 | 1, from = 0, v = 0) => {
      if (frame) cancelAnimationFrame(frame)
      frame = 0
      const w = el.clientWidth + GAP
      const to = dir === 0 ? 0 : -dir * w
      const left = Math.abs(to - from)
      const ms = reducedMotion() ? 0 : Math.round(Math.max(150, Math.min(320, Math.abs(v) > 0.5 ? (left / Math.abs(v)) * 1.5 : (left / w) * 380 + 110)))
      placePages(el, to, ms)
      settling = window.setTimeout(() => {
        settling = 0
        if (!dir) return
        holdPages(el)
        goNow.current(dir)
      }, ms)
    }
    const onStart = (e: TouchEvent) => {
      g = null
      if (settling || e.touches.length !== 1) return
      const x = e.touches[0].clientX
      const y = e.touches[0].clientY
      // the edges: the system's back gesture
      if (x < EDGE || x > window.innerWidth - EDGE) return
      const target = e.target as HTMLElement
      if (target.closest('textarea, input, select, [contenteditable="true"], [data-own-swipe], [role="dialog"]')) return
      // something that scrolls sideways (a table, a code block) keeps its own swipe
      for (let n: HTMLElement | null = target; n && n !== el; n = n.parentElement)
        if (n.scrollWidth > n.clientWidth + 1 && /auto|scroll/.test(getComputedStyle(n).overflowX)) return
      // text being selected: a flick moves the selection handles
      if (document.getSelection()?.toString()) return
      g = { x, y, lock: null, dx: 0, samples: [[x, e.timeStamp]] }
      touchedNow.current?.()
    }
    const onMove = (e: TouchEvent) => {
      if (!g || e.touches.length !== 1) return
      const x = e.touches[0].clientX
      const dx = x - g.x
      const dy = e.touches[0].clientY - g.y
      if (!g.lock) {
        if (Math.abs(dx) < 8 && Math.abs(dy) < 8) return
        g.lock = Math.abs(dx) > Math.abs(dy) * 1.2 ? 'x' : 'y'
        if (g.lock === 'y') return void (g = null)
        g.x = x - Math.sign(dx) * 2 // no jump of the 8 px waited for: the page starts from under the finger
      }
      e.preventDefault() // the thread does not scroll while a page is dragged
      const d = x - g.x
      const end = d > 0 ? !hasNow.current.prev : !hasNow.current.next
      g.dx = end ? d / 3 : d // the first / last session resists
      g.samples.push([x, e.timeStamp])
      while (g.samples.length > 2 && e.timeStamp - g.samples[0][1] > 100) g.samples.shift() // the speed of the last 100 ms
      if (!frame) frame = requestAnimationFrame(flush)
    }
    const onEnd = (e: TouchEvent) => {
      const cur = g
      g = null
      if (!cur || cur.lock !== 'x') return
      if (e.type === 'touchcancel') return settle(0, cur.dx) // the system took the gesture over
      const [x0, t0] = cur.samples[0]
      const [x1, t1] = cur.samples[cur.samples.length - 1]
      const v = t1 > t0 ? (x1 - x0) / (t1 - t0) : 0 // px / ms
      const w = el.clientWidth
      const dir: -1 | 1 = cur.dx < 0 ? 1 : -1
      const can = dir === 1 ? hasNow.current.next : hasNow.current.prev
      const far = Math.abs(cur.dx) > w * 0.33
      const flick = Math.abs(v) > 0.35 && Math.sign(v) === Math.sign(cur.dx) && Math.abs(cur.dx) > 20
      settle(can && (far || flick) ? dir : 0, cur.dx, v)
    }
    el.addEventListener('touchstart', onStart, { passive: true })
    el.addEventListener('touchmove', onMove, { passive: false })
    el.addEventListener('touchend', onEnd, { passive: true })
    el.addEventListener('touchcancel', onEnd, { passive: true })
    return () => {
      el.removeEventListener('touchstart', onStart)
      el.removeEventListener('touchmove', onMove)
      el.removeEventListener('touchend', onEnd)
      el.removeEventListener('touchcancel', onEnd)
      if (frame) cancelAnimationFrame(frame)
      if (settling) window.clearTimeout(settling)
      placePages(el, 0)
    }
  }, [track, on])
}
