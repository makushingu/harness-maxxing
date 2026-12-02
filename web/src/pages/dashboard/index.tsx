// Dashboard: widget cards from GET /api/dashboard rendered with native blocks.
// The layout is changed on the grid itself: a widget is moved by dragging its title line and widened or narrowed by
// pulling its right edge (a mouse or a pen); "Edit layout" adds to each card its buttons (move, width, hide: the way
// of a touch screen and of the keyboard) and lists the hidden widgets under the grid. Every change is saved at once
// (PUT /api/dashboard/layout: order, hidden, widths).
import * as React from 'react'
import { ArrowDown, ArrowUp, Bell, Check, Eye, EyeOff, LayoutDashboard, MoveHorizontal, Pencil, RefreshCw, TriangleAlert } from 'lucide-react'
import { useDashboard, useFeed, useFillPendingWidgets, useSaveLayout } from '@/lib/queries'
import { useNavigate, useSearchParams } from 'react-router'
import { useUI } from '@/stores/ui'
import { useMediaQuery } from '@/stores/media'
import { FeedPanel } from '@/features/feed/FeedItems'
import type { DashboardLayout, Widget } from '@/lib/types'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { Button, Card, CountBadge, EmptyState, NamedIcon, Skeleton, Spinner, Tooltip } from '@/components/ui'
import { Page } from '@/components/shell/Page'
import { useRegisterCommands } from '@/commands/registry'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { EASE_OUT, reducedMotion } from '@/lib/presence'
import { WidgetCard } from './WidgetCard'

/** With the notifications panel open, the grid has 2 columns up to 2xl (3 above). */
const spanCls = (s: number, panel = false) =>
  s >= 3 ? (panel ? 'md:col-span-2 2xl:col-span-3' : 'md:col-span-2 xl:col-span-3') : s === 2 ? 'md:col-span-2' : ''

function SkeletonGrid() {
  const spans = [2, 1, 1, 1, 1, 1]
  return (
    <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3" aria-busy>
      {spans.map((s, i) => (
        <Card key={i} className={cn('gap-4 p-[var(--pad-card)]', spanCls(s))}>
          <div className="flex items-center gap-2.5">
            <Skeleton className="size-4 rounded" />
            <Skeleton className="h-4 w-28" />
          </div>
          <Skeleton className="h-8 w-24" />
          <Skeleton className="h-[120px]" />
        </Card>
      ))}
    </div>
  )
}

/** The cards slide to their new place (2-D FLIP, transform only) when the grid changes under them: notifications
 *  panel opened / closed (2 <-> 3 columns), a widget shown, hidden or moved. Children of `grid` = cards, in `ids` order. */
function useGridFlip(grid: React.RefObject<HTMLDivElement | null>, ids: string[], sig: string) {
  type Box = { left: number; top: number; width: number }
  const last = React.useRef(new Map<string, Box>())
  const idsRef = React.useRef(ids)
  idsRef.current = ids
  // Layout offsets inside the grid, not getBoundingClientRect: a scrolled page or a running slide (transform) would
  // otherwise shift every "before" position.
  const measure = React.useCallback((el: HTMLElement) => {
    const m = new Map<string, Box>()
    const own = (c: HTMLElement) => c.offsetParent === el
    Array.from(el.children).forEach((c, i) => {
      const h = c as HTMLElement
      const id = idsRef.current[i]
      if (id) m.set(id, { left: h.offsetLeft - (own(h) ? 0 : el.offsetLeft), top: h.offsetTop - (own(h) ? 0 : el.offsetTop), width: h.offsetWidth })
    })
    return m
  }, [])
  React.useLayoutEffect(() => {
    const el = grid.current
    if (!el) {
      last.current = new Map()          // no grid on screen: it comes back with its own entrance, no slide
      return
    }
    const now = measure(el)
    if (!reducedMotion())
      Array.from(el.children).forEach((c, i) => {
        const before = last.current.get(ids[i])
        const after = now.get(ids[i])
        if (!before || !after) return
        const dx = before.left - after.left
        const dy = before.top - after.top
        const sx = after.width ? before.width / after.width : 1
        if (Math.abs(dx) < 1 && Math.abs(dy) < 1 && Math.abs(sx - 1) < 0.01) return
        ;(c as HTMLElement).animate(
          [{ transformOrigin: 'top left', transform: `translate(${dx}px, ${dy}px) scaleX(${sx})` }, { transformOrigin: 'top left', transform: 'none' }],
          { duration: 340, easing: EASE_OUT },
        )
      })
    last.current = now
    // between two changes, a card that grows with its data or a resized window moves the others: keep "before" true
    if (typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => {
      if (grid.current === el) last.current = measure(el)
    })
    ro.observe(el)
    Array.from(el.children).forEach((c) => ro.observe(c))
    return () => ro.disconnect()
  }, [sig]) // eslint-disable-line react-hooks/exhaustive-deps
}

/** The layout as the server keeps it, read from the widgets on screen. */
const layoutOf = (widgets: Widget[]): Required<DashboardLayout> => ({
  order: widgets.map((w) => w.id),
  hidden: widgets.filter((w) => w.hidden).map((w) => w.id),
  spans: Object.fromEntries(widgets.map((w) => [w.id, w.span])),
})

/** The buttons a card gets in edit mode: one place up / down, its width (1, 2 or 3 columns, in turn), hide. */
function EditTools({ w, first, last, onMove, onSpan, onHide }: { w: Widget; first: boolean; last: boolean; onMove: (by: -1 | 1) => void; onSpan: () => void; onHide: () => void }) {
  const t = useT()
  const b = 'size-7 text-muted-foreground'
  return (
    <span className="flex items-center" data-no-drag>
      <Button variant="ghost" size="icon-sm" className={b} onClick={() => onMove(-1)} disabled={first} aria-label={`${t('dash.moveUp')} ${w.title}`}>
        <ArrowUp className="size-3.5" />
      </Button>
      <Button variant="ghost" size="icon-sm" className={b} onClick={() => onMove(1)} disabled={last} aria-label={`${t('dash.moveDown')} ${w.title}`}>
        <ArrowDown className="size-3.5" />
      </Button>
      <Tooltip content={t('dashx.width', { n: w.span })}>
        <Button variant="ghost" size="icon-sm" className={cn(b, 'max-md:hidden')} onClick={onSpan} aria-label={`${t('dashx.width', { n: w.span })} · ${w.title}`} data-testid="widget-width">
          <MoveHorizontal className="size-3.5" />
        </Button>
      </Tooltip>
      <Tooltip content={t('dash.hide')}>
        <Button variant="ghost" size="icon-sm" className={b} onClick={onHide} aria-label={`${t('dash.hide')} ${w.title}`} data-testid="widget-hide">
          <EyeOff className="size-3.5" />
        </Button>
      </Tooltip>
    </span>
  )
}

export default function DashboardPage() {
  const t = useT()
  const { data, isLoading, isError, refetch, isFetching } = useDashboard()
  const save = useSaveLayout()
  const [edit, setEdit] = React.useState(false)
  const widgets = React.useMemo(() => data?.widgets || [], [data])
  useFillPendingWidgets(data?.widgets)
  const gridRef = React.useRef<HTMLDivElement>(null)

  const navigate = useNavigate()
  const feedPanel = useUI((s) => s.feedPanel)
  const setFeedPanel = useUI((s) => s.setFeedPanel)
  const wideScreen = useMediaQuery('(min-width: 1280px)')
  const feed = useFeed(null, false, 30)
  const unread = feed.data?.unread ?? 0
  const panel = feedPanel && wideScreen

  // A move or a resize in progress: what the grid shows until the pointer is released (then saved).
  const [live, setLive] = React.useState<{ id: string; order?: string[]; span?: number } | null>(null)
  const shownAll = React.useMemo(() => {
    if (!live) return widgets
    const rank = new Map((live.order || []).map((id, i) => [id, i]))
    const out = widgets.map((w) => (w.id === live.id && live.span ? { ...w, span: live.span as Widget['span'] } : w))
    return live.order ? out.sort((a, b) => (rank.get(a.id) ?? 1e6) - (rank.get(b.id) ?? 1e6)) : out
  }, [widgets, live])
  const visible = shownAll.filter((w) => !w.hidden)
  const hiddenOnes = widgets.filter((w) => w.hidden)
  const ids = visible.map((w) => w.id)
  useGridFlip(gridRef, ids, `${ids.join(',')}|${visible.map((w) => w.span).join('')}|${panel}`)

  const widgetsRef = React.useRef(widgets)
  widgetsRef.current = widgets
  const commit = React.useCallback((change: (l: Required<DashboardLayout>) => Required<DashboardLayout>) => save.mutate(change(layoutOf(widgetsRef.current))), [save])
  const moveBy = (id: string, by: -1 | 1) =>
    commit((l) => {
      // among the widgets on screen: a hidden one between two of them is not a step
      const hidden = new Set(l.hidden)
      const shown = l.order.filter((x) => !hidden.has(x))
      const other = shown[shown.indexOf(id) + by]
      if (!other) return l
      const order = l.order.filter((x) => x !== id)
      order.splice(order.indexOf(other) + (by > 0 ? 1 : 0), 0, id)
      return { ...l, order }
    })
  const setHidden = (id: string, hide: boolean) => commit((l) => ({ ...l, hidden: hide ? [...l.hidden, id] : l.hidden.filter((x) => x !== id) }))
  const setSpan = (id: string, span: number) => commit((l) => ({ ...l, spans: { ...l.spans, [id]: span } }))

  /** Drag of a title line: the card takes the place of the one the pointer passes the middle of. */
  const startMove = (id: string) => (e: React.PointerEvent<HTMLDivElement>) => {
    if (e.button !== 0 || e.pointerType === 'touch' || (e.target as Element).closest('button, a, [data-no-drag]')) return
    const grid = gridRef.current
    if (!grid) return
    // listeners on the window: the card moves in the page while it is dragged, a capture on it would be lost
    const sx = e.clientX
    const sy = e.clientY
    let order = widgetsRef.current.map((w) => w.id)
    const start = order.join(',')
    let moved = false
    let quiet = 0
    const onMove = (ev: PointerEvent) => {
      if (!moved) {
        if (Math.abs(ev.clientX - sx) + Math.abs(ev.clientY - sy) < 6) return
        moved = true
        setLive({ id, order })
      }
      if (ev.timeStamp < quiet) return
      for (const el of Array.from(grid.children) as HTMLElement[]) {
        const other = el.dataset.widget
        if (!other || other === id) continue
        const r = el.getBoundingClientRect()
        if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) continue
        const from = order.indexOf(id)
        const to = order.indexOf(other)
        // past its middle, in the direction of the move: never back and forth over a card of another size
        const past = from < to ? ev.clientX > r.left + r.width / 2 || ev.clientY > r.top + r.height / 2 : ev.clientX < r.left + r.width / 2 || ev.clientY < r.top + r.height / 2
        if (!past) return
        order = order.filter((x) => x !== id)
        order.splice(to, 0, id)
        quiet = ev.timeStamp + 220
        setLive({ id, order })
        return
      }
    }
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      if (!moved) return
      if (order.join(',') !== start) commit((l) => ({ ...l, order }))
      setLive(null)
      // the click that ends a drag is not a click on what is under the pointer
      const eat = (ev: Event) => ev.stopPropagation()
      window.addEventListener('click', eat, true)
      setTimeout(() => window.removeEventListener('click', eat, true), 0)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  /** Drag of a card's right edge: its width follows the pointer, a whole number of the grid's columns. */
  const startResize = (w: Widget) => (e: React.PointerEvent<HTMLElement>) => {
    const grid = gridRef.current
    const item = (e.currentTarget.parentElement as HTMLElement | null)
    if (e.button !== 0 || !grid || !item) return
    e.preventDefault()
    const cs = getComputedStyle(grid)
    const tracks = cs.gridTemplateColumns.split(' ').map(parseFloat).filter(Number.isFinite)
    const gap = parseFloat(cs.columnGap) || 0
    const col = tracks[0] || item.offsetWidth
    const left = item.getBoundingClientRect().left
    let span: number = w.span
    const onMove = (ev: PointerEvent) => {
      const n = Math.max(1, Math.min(tracks.length || 1, 3, Math.round((ev.clientX - left + gap) / (col + gap))))
      if (n === span) return
      span = n
      setLive({ id: w.id, span })
    }
    const onUp = () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
      window.removeEventListener('pointercancel', onUp)
      if (span !== w.span) setSpan(w.id, span)
      setLive(null)
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    window.addEventListener('pointercancel', onUp)
  }

  // /?edit=1 (Settings -> Widgets -> Customize the dashboard): opens straight in edit mode
  const [params, setParams] = useSearchParams()
  React.useEffect(() => {
    if (params.get('edit') !== '1') return
    setEdit(true)
    setParams((p) => (p.delete('edit'), p), { replace: true })
  }, [params, setParams])
  useRegisterCommands('dashboard', [{ id: 'dash:edit', title: t('dash.edit'), group: t('nav.dashboard'), icon: Pencil, perform: () => setEdit(true) }], [t])

  const actions = (
    <>
      <Tooltip content={wideScreen ? (feedPanel ? t('feed.hidePanel') : t('feed.showPanel')) : t('feed.title')}>
        <Button
          variant={panel ? 'secondary' : 'ghost'}
          size="sm"
          className="relative gap-1.5"
          onClick={() => (wideScreen ? setFeedPanel(!feedPanel) : navigate('/feed'))}
          aria-label={t('feed.title')}
          data-testid="feed-bell"
        >
          <Bell />
          <CountBadge count={unread} title={t('feed.unreadCount', { count: unread })} />
        </Button>
      </Tooltip>
      <Tooltip content={t('dash.refreshAll')}>
        <Button variant="ghost" size="icon-sm" onClick={() => refetch()} aria-label={t('dash.refreshAll')} disabled={isFetching}>
          {isFetching && !isLoading ? <Spinner /> : <RefreshCw />}
        </Button>
      </Tooltip>
      {edit ? (
        <Button size="sm" onClick={() => setEdit(false)} data-testid="dash-done">
          <Check /> {t('dashx.done')}
        </Button>
      ) : (
        <Button variant="outline" size="sm" onClick={() => setEdit(true)} disabled={!widgets.length} data-testid="dash-edit">
          <Pencil /> <span className="max-sm:hidden">{t('dash.edit')}</span>
        </Button>
      )}
    </>
  )

  return (
    <Page title={t('nav.dashboard')} actions={actions} width="wide">
      <div className="flex items-start gap-4">
      <div className="min-w-0 flex-1">
      {isLoading ? (
        <SkeletonGrid />
      ) : isError ? (
        <EmptyState icon={TriangleAlert} tone="error" title={t('dash.error')} action={<Button onClick={() => refetch()}>{t('common.retry')}</Button>} />
      ) : !visible.length && !edit ? (
        <EmptyState icon={LayoutDashboard} title={t('dash.empty')} description={t('dash.emptyDesc')} action={widgets.length ? <Button onClick={() => setEdit(true)}>{t('dash.edit')}</Button> : undefined} />
      ) : (
        <>
          {edit && <p className="mb-4 text-sm text-muted-foreground">{t('dash.editHint')}</p>}
          <div ref={gridRef} data-testid="dash-grid" className={cn('grid grid-flow-row-dense gap-4 md:grid-cols-2', panel ? '2xl:grid-cols-3' : 'xl:grid-cols-3')}>
            {visible.map((w, i) => (
              <div key={w.id} data-widget={w.id} className={cn('group/w relative min-w-0', spanCls(w.span, panel), live?.id === w.id && 'z-10')}>
                <ErrorBoundary variant="card" resetKey={w.card?.updated} className="h-full rounded-xl border bg-card">
                  <WidgetCard
                    w={w}
                    index={i}
                    fill
                    className={cn('transition-shadow', live?.id === w.id && 'shadow-pop ring-2 ring-primary/50')}
                    onHeadPointerDown={startMove(w.id)}
                    tools={edit ? <EditTools w={w} first={i === 0} last={i === visible.length - 1} onMove={(by) => moveBy(w.id, by)} onSpan={() => setSpan(w.id, (w.span % 3) + 1)} onHide={() => setHidden(w.id, true)} /> : undefined}
                  />
                </ErrorBoundary>
                {/* the right edge: pull to change the width (a mouse or a pen, where the grid has columns) */}
                <i
                  role="separator"
                  aria-orientation="vertical"
                  aria-label={t('dashx.resize')}
                  data-testid="widget-edge"
                  onPointerDown={startResize(w)}
                  className={cn(
                    'absolute inset-y-3 -right-2.5 z-10 w-4 cursor-ew-resize touch-none opacity-0 transition-opacity group-hover/w:opacity-100 max-md:hidden pointer-coarse:hidden',
                    'after:absolute after:inset-y-[35%] after:left-1/2 after:w-1 after:-translate-x-1/2 after:rounded-full after:bg-primary/60',
                    live?.id === w.id && live.span && 'opacity-100',
                  )}
                />
              </div>
            ))}
          </div>
          {edit && hiddenOnes.length > 0 && (
            <section className="mt-6 grid gap-2" aria-label={t('dashx.hidden')} data-testid="dash-hidden">
              <h2 className="text-[13px] font-medium text-muted-foreground">{t('dashx.hidden')}</h2>
              <ul className="flex flex-wrap gap-2">
                {hiddenOnes.map((w) => (
                  <li key={w.id}>
                    <Button variant="outline" size="sm" className="gap-2 font-normal" onClick={() => setHidden(w.id, false)} aria-label={`${t('dash.show')} ${w.title}`}>
                      <NamedIcon name={w.icon} className="size-4 text-muted-foreground" />
                      {w.title}
                      <Eye className="size-3.5 text-muted-foreground" />
                    </Button>
                  </li>
                ))}
              </ul>
            </section>
          )}
        </>
      )}
      </div>
      {panel && <FeedPanel className="sticky top-4 h-[calc(100dvh-7.5rem)] w-80 shrink-0" />}
      </div>
    </Page>
  )
}
