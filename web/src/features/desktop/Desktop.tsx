// The desktop of the Windows layout (Settings -> Appearance -> Layout): a bar at the top, a dock at the bottom, and
// every page of the app in a window between them. It is a layout, not another app: a window draws the very routes
// of the app shell (routes.tsx `pageRoutes`) at its own address, in the same React tree, with the same router, the
// same data cache and the same live stream as the sidebar layout. So opening a window loads nothing again, and
// nothing here knows the pages: the dock is the sidebar's own list (nav.ts), the status menu the sidebar's block.
//
// One address bar for several pages: it is the front window's. A window keeps the address its page was last drawn
// at; any navigation (a link in a window, the palette, a notification) changes the address bar, and the window of
// that address's app opens or comes to the front and takes it (paths.ts `appOf`: one window per app). Two things a
// page shares with the others are scoped per window: its second-level bar (PageList.tsx `ListScope`) and its
// keyboard shortcuts (shortcuts.ts `HotkeyScope`: the front window answers).
//
// Project spaces (focus.ts, the strip of the top bar): a filter. A project shows its topics as folders and the
// pages show that project only (its open sessions too: the others stay open, off the screen); the windows are the
// same in every space. The desktop itself (Surface.tsx) holds
// the folders and the widgets of the dashboard the user keeps there.
import * as React from 'react'
import { useLocation, useNavigate, useRoutes, type Location } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { AppWindow, Bell, BookOpen, Grip, Maximize2, Minimize2, Minus, PanelLeftOpen, X } from 'lucide-react'
import { CountDot, NamedIcon, Spinner, Tooltip } from '@/components/ui'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { HotkeyScope } from '@/commands/shortcuts'
import { useT, type TFn, type TKey } from '@/i18n'
import { pageRoutes } from '@/routes'
import { useUI } from '@/stores/ui'
import { cn } from '@/lib/utils'
import { useSettings, useWorkspace } from '@/lib/queries'
import { workspaceQuery } from '@/lib/queries/workspace'
import type { WorkspaceTree } from '@/lib/types'
import { pcVars } from '@/features/pcolor'
import { navTourId, useNavEntries, useSessionBadge, type NavItem } from '@/components/shell/nav'
import { AgentsNavExtra, HomeNavExtra, TeamNavExtra } from '@/components/shell/Sidebar'
import { ListScope, SecondBar, useClosedList } from '@/components/shell/PageList'
import { projectOfAddress, useFocusProject } from './focus'
import { appOf } from './paths'
import { InFront } from './on'
import { filesAt, Surface } from './Surface'
import { TopBar } from './TopBar'
import { chooseFocusProject, closeWindow } from './unsaved'
import { useAppsPanel } from '@/components/shell/dialog-stores'
import { subGroups } from '@/components/shell/appsLayout'
import { focused, MIN_H, MIN_W, useDesktop, type Rect, type Win } from './store'
import './desktop.css'

/** The address while no window is in front: any real path asked from here, `/` included, is then a change. */
const IDLE = '/#desktop'
/** Room kept for the dock under a window that fills the desktop. */
const DOCK_ROOM = 76

type App = { id: string; to: string; label: string; icon: React.ReactNode; item?: NavItem }

/** The apps of this install: the sidebar's entries (pages, pinned extension pages, Settings), then the pages that
 *  have no entry but can be open (Docs, the notifications feed, an extension page that is not pinned). */
function useApps(): { dock: App[]; byId: (id: string) => App } {
  const t = useT()
  const { pages, pins, end } = useNavEntries()
  return React.useMemo(() => {
    const ico = 'size-[22px]'
    const fromNav = (n: NavItem): App => ({ id: appOf(n.to), to: n.to, label: t(n.label), icon: <n.icon className={ico} strokeWidth={1.7} />, item: n })
    const dock: App[] = [...pages.map(fromNav), ...pins.map((p) => ({ id: appOf(p.to), to: p.to, label: p.name, icon: <NamedIcon name={p.icon} className={ico} strokeWidth={1.7} /> })), ...end.filter((n) => !pages.includes(n)).map(fromNav)]
    const known = new Map(dock.map((a) => [a.id, a]))
    const extra: Record<string, { label: TKey; icon: React.ReactNode }> = {
      '/docs': { label: 'nav.docs', icon: <BookOpen className={ico} strokeWidth={1.7} /> },
      '/feed': { label: 'feed.title', icon: <Bell className={ico} strokeWidth={1.7} /> },
    }
    const byId = (id: string): App => {
      const k = known.get(id)
      if (k) return k
      const e = extra[id]
      if (e) return { id, to: id, label: t(e.label), icon: e.icon }
      return { id, to: id, label: id.split('/').pop() || id, icon: <AppWindow className={ico} strokeWidth={1.7} /> }
    }
    return { dock, byId }
  }, [pages, pins, end, t])
}

/** The size of the room the windows live in. */
function useArea(ref: React.RefObject<HTMLDivElement | null>) {
  const [area, setArea] = React.useState({ w: window.innerWidth, h: window.innerHeight - 40 })
  React.useLayoutEffect(() => {
    const el = ref.current
    if (!el) return
    const read = () => setArea({ w: el.clientWidth, h: el.clientHeight })
    read()
    const ro = new ResizeObserver(read)
    ro.observe(el)
    return () => ro.disconnect()
  }, [ref])
  return area
}

/** Where a window is drawn: the whole desktop, a half of it, or its own rectangle kept reachable. */
function shown(w: Win, area: { w: number; h: number }): Rect {
  const h = Math.max(MIN_H, area.h - DOCK_ROOM)
  if (w.max) return { x: 0, y: 0, w: area.w, h }
  if (w.snap) return { x: w.snap === 'left' ? 0 : Math.round(area.w / 2), y: 0, w: Math.round(area.w / 2), h }
  const ww = Math.min(w.w, area.w)
  const hh = Math.min(w.h, area.h)
  return { x: Math.max(120 - ww, Math.min(w.x, area.w - 120)), y: Math.max(0, Math.min(w.y, area.h - 44)), w: ww, h: hh }
}

type Snap = { max: true } | { snap: 'left' | 'right' } | null

/** The page's list (Sessions, Agents, Team...) beside it, as in the sidebar layout: this window's own second-level
 *  bar. Closed, a thin rail brings it back (in the sidebar layout the page's sidebar entry does, on hover). */
function WindowList() {
  const t = useT()
  const closed = useClosedList()
  return (
    <>
      {closed && (
        <div className="mx-frame flex w-9 shrink-0 justify-center pt-2">
          <Tooltip content={t('shell.listKeep')} side="right">
            <button type="button" aria-label={t('shell.listKeep')} data-testid="window-list-open" onClick={() => useUI.getState().setSecondBarOpen(true)} className="flex size-7 items-center justify-center rounded-md text-muted-foreground outline-none hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring">
              <PanelLeftOpen className="size-4" strokeWidth={1.7} />
            </button>
          </Tooltip>
        </div>
      )}
      <div className="relative flex shrink-0">
        <SecondBar left={0} />
      </div>
    </>
  )
}

/** A window's page: the app's own routes at the window's address. In front, that is the address bar's location
 *  itself (its state and key too); behind, the last one it had, kept as it was so the page does not re-render when
 *  another window takes the address bar. */
const WindowPage = React.memo(function WindowPage({ path, front }: { path: string; front: boolean }) {
  const global = useLocation()
  const last = React.useRef<Location | string>(path)
  const mine = (l: Location | string) => (typeof l === 'string' ? l : l.pathname + l.search + l.hash)
  if (front && mine(global) === path) last.current = global
  else if (mine(last.current) !== path) last.current = path
  return useRoutes(pageRoutes, last.current)
})

function WindowView({ win, app, area, front, z, root, ghost, enter }: { win: Win; app: App; area: { w: number; h: number }; front: boolean; z: number; root: React.RefObject<HTMLDivElement | null>; ghost: (r: Rect | null) => void; enter?: number }) {
  const t = useT()
  // there when the desktop came on screen: it arrives after the dock, in its turn (kept for the window's life, so
  // its animation never changes name and plays once)
  const [arrive] = React.useState(enter)
  const el = React.useRef<HTMLDivElement>(null)
  const d = useDesktop
  const r = shown(win, area)
  const isFront = React.useRef(front)
  isFront.current = front
  const answers = React.useCallback(() => isFront.current, [])

  /** A drag of the title bar (move) or of an edge (resize): the element follows the pointer, the store takes the
   *  result at the end. */
  const drag = (e: React.PointerEvent, mode: 'move' | { dx: -1 | 0 | 1; dy: -1 | 0 | 1 }) => {
    if (e.button !== 0 || (e.target as Element).closest('[data-win-btn]')) return
    const node = el.current
    const host = root.current
    if (!node || !host) return
    e.preventDefault()
    d.getState().focus(win.id)
    const handle = e.currentTarget as HTMLElement
    handle.setPointerCapture(e.pointerId)
    const sx = e.clientX
    const sy = e.clientY
    let start = { ...r }
    let cur = { ...r }
    let moved = false
    let snap: Snap = null
    let raf = 0
    const fills = win.max || !!win.snap
    const paint = () => {
      raf = 0
      Object.assign(node.style, { left: `${cur.x}px`, top: `${cur.y}px`, width: `${cur.w}px`, height: `${cur.h}px` })
    }
    const onMove = (ev: PointerEvent) => {
      const dx = ev.clientX - sx
      const dy = ev.clientY - sy
      if (!moved) {
        if (Math.abs(dx) + Math.abs(dy) < 5) return
        moved = true
        host.dataset.busy = ''
        node.dataset.drag = ''
        if (mode === 'move' && fills) {
          // pulled out of a filled place: back to its own size, under the pointer
          const b = win.back || { x: 0, y: 0, w: Math.min(900, area.w - 80), h: Math.min(600, area.h - 120) }
          const box = host.getBoundingClientRect()
          const ratio = (sx - box.left - r.x) / r.w
          start = { x: Math.round(sx - box.left - b.w * ratio), y: r.y, w: b.w, h: b.h }
        }
      }
      if (mode === 'move') {
        cur = { ...start, x: start.x + dx, y: Math.max(0, start.y + dy) }
        const box = host.getBoundingClientRect()
        const px = ev.clientX - box.left
        const py = ev.clientY - box.top
        const h = area.h - DOCK_ROOM
        snap = py < 6 ? { max: true } : px < 12 ? { snap: 'left' } : px > area.w - 12 ? { snap: 'right' } : null
        ghost(!snap ? null : 'max' in snap ? { x: 0, y: 0, w: area.w, h } : { x: snap.snap === 'left' ? 0 : area.w / 2, y: 0, w: area.w / 2, h })
      } else {
        const w = Math.max(MIN_W, start.w + dx * mode.dx)
        const h = Math.max(MIN_H, start.h + dy * mode.dy)
        cur = { x: mode.dx < 0 ? start.x + start.w - w : start.x, y: mode.dy < 0 ? Math.max(0, start.y + start.h - h) : start.y, w, h: mode.dy < 0 ? start.y + start.h - Math.max(0, start.y + start.h - h) : h }
      }
      if (!raf) raf = requestAnimationFrame(paint)
    }
    const onUp = () => {
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', onUp)
      handle.removeEventListener('pointercancel', onUp)
      cancelAnimationFrame(raf)
      delete host.dataset.busy
      delete node.dataset.drag
      ghost(null)
      if (!moved) return
      const back = fills ? win.back : { x: win.x, y: win.y, w: win.w, h: win.h }
      if (mode === 'move' && snap) d.getState().place(win.id, 'max' in snap ? { max: true, snap: null, back } : { max: false, snap: snap.snap, back })
      else d.getState().place(win.id, { ...cur, max: false, snap: null, back: null })
      // the store may keep the same place (a filled window pulled out then dropped back): React then leaves the
      // style as the drag painted it, so the final place is painted here
      const now = d.getState().wins.find((w) => w.id === win.id)
      if (now) {
        const f = shown(now, area)
        Object.assign(node.style, { left: `${f.x}px`, top: `${f.y}px`, width: `${f.w}px`, height: `${f.h}px` })
      }
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', onUp)
    handle.addEventListener('pointercancel', onUp)
  }

  const edge = (dx: -1 | 0 | 1, dy: -1 | 0 | 1) => (e: React.PointerEvent) => drag(e, { dx, dy })
  const fills = win.max || !!win.snap
  const btn = 'flex size-7 items-center justify-center rounded-md text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring [&_svg]:size-3.5'
  return (
    <div
      ref={el}
      role="dialog"
      aria-label={app.label}
      data-testid="desk-window"
      data-win={win.id}
      data-front={front || undefined}
      data-min={win.min || undefined}
      data-fill={win.max || undefined}
      inert={win.min ? true : undefined}
      className="mx-win"
      data-arrive={arrive === undefined ? undefined : ''}
      style={{ left: r.x, top: r.y, width: r.w, height: r.h, zIndex: z, ...(arrive !== undefined && ({ '--arrive': arrive } as React.CSSProperties)) }}
      onPointerDownCapture={() => d.getState().focus(win.id)}
    >
      <div className="mx-win-bar" onPointerDown={(e) => drag(e, 'move')} onDoubleClick={(e) => !(e.target as Element).closest('[data-win-btn]') && d.getState().toggleMax(win.id)}>
        <span className="flex min-w-0 flex-1 items-center gap-2 text-[13px] font-medium [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-primary">
          {app.icon}
          <span className="truncate">{app.label}</span>
        </span>
        <span className="flex items-center gap-0.5" data-win-btn>
          <button type="button" className={btn} aria-label={t('desktop.minimize')} data-testid="win-min" onClick={() => d.getState().minimize(win.id)}>
            <Minus />
          </button>
          <button type="button" className={btn} aria-label={t(fills ? 'desktop.restore' : 'desktop.maximize')} data-testid="win-max" onClick={() => d.getState().toggleMax(win.id)}>
            {fills ? <Minimize2 /> : <Maximize2 />}
          </button>
          <button type="button" className={cn(btn, 'hover:bg-destructive hover:text-white')} aria-label={t('common.close')} data-testid="win-close" onClick={() => void closeWindow(win.id, t)}>
            <X />
          </button>
        </span>
      </div>
      <div className="mx-win-body">
        <ListScope>
          <HotkeyScope.Provider value={answers}>
            <WindowList />
            <div className="mx-content mx-win-page">
              <ErrorBoundary variant="page">
                <React.Suspense fallback={<div className="grid flex-1 place-items-center"><Spinner /></div>}>
                  <InFront.Provider value={front}><WindowPage path={win.path} front={front} /></InFront.Provider>
                </React.Suspense>
              </ErrorBoundary>
            </div>
          </HotkeyScope.Provider>
        </ListScope>
      </div>
      {!fills && (
        <>
          <i className="mx-win-edge inset-y-2 -right-1 w-2 cursor-ew-resize" onPointerDown={edge(1, 0)} />
          <i className="mx-win-edge inset-y-2 -left-1 w-2 cursor-ew-resize" onPointerDown={edge(-1, 0)} />
          <i className="mx-win-edge inset-x-2 -bottom-1 h-2 cursor-ns-resize" onPointerDown={edge(0, 1)} />
          <i className="mx-win-edge inset-x-2 -top-1 h-2 cursor-ns-resize" onPointerDown={edge(0, -1)} />
          <i className="mx-win-edge -right-1 -bottom-1 size-4 cursor-nwse-resize" onPointerDown={edge(1, 1)} />
          <i className="mx-win-edge -bottom-1 -left-1 size-4 cursor-nesw-resize" onPointerDown={edge(-1, 1)} />
          <i className="mx-win-edge -top-1 -right-1 size-4 cursor-nesw-resize" onPointerDown={edge(1, -1)} />
          <i className="mx-win-edge -top-1 -left-1 size-4 cursor-nwse-resize" onPointerDown={edge(-1, -1)} />
        </>
      )}
    </div>
  )
}

/** The counter dot of a dock entry: the sidebar's own (folded form). */
function DockExtra({ to }: { to: string }) {
  const badge = useSessionBadge()
  if (to === '/') return <HomeNavExtra collapsed />
  if (to === '/team') return <TeamNavExtra collapsed />
  if (to === '/agents') return <AgentsNavExtra collapsed />
  if (to === '/sessions' && (badge.unread || badge.running))
    return (
      <span className="absolute top-1 right-1 flex size-4 items-center justify-center">
        <CountDot tone={badge.unread ? (badge.errors ? 'error' : 'unread') : 'running'} />
      </span>
    )
  return null
}

function Dock({ apps, byId, area }: { apps: App[]; byId: (id: string) => App; area: { w: number; h: number } }) {
  const t = useT()
  const focus = useFocusProject()
  const { data: ws } = useWorkspace()
  const wins = useDesktop((s) => s.wins)
  const frontId = useDesktop((s) => focused(s)?.id)
  const appsOpen = useAppsPanel((s) => s.open)
  const openApps = useAppsPanel((s) => s.setOpen)
  const { data: settings } = useSettings()
  const groups = React.useMemo(() => subGroups(settings?.apps_layout), [settings?.apps_layout])
  // the open windows whose page has no entry (Docs, the feed, an extension page that is not pinned) come after
  const all = [...apps, ...wins.filter((w) => !apps.some((a) => a.id === w.id)).map((w) => byId(w.id))]
  // a group of the Apps panel is a stretch of its own, its title in the tooltips
  const kind = (a: App, i: number) => (i >= apps.length ? 'extra' : (groups.get(a.to)?.id ?? (!a.item ? 'pin' : a.item.to === '/settings' && settings?.sidebar_added?.includes('/settings') ? 'main' : a.item.group)))
  const click = (a: App) => {
    const s = useDesktop.getState()
    const w = s.wins.find((x) => x.id === a.id)
    // in a project's space, Files starts in the project's folder
    if (!w) {
      const p = a.id === '/files' && focus ? ws?.projects.find((x) => x.name === focus) : null
      s.open(p ? filesAt(ws?.root, p.path) : a.to, area)
    }
    else if (w.min || frontId !== a.id) s.focus(a.id)
    else s.minimize(a.id)
  }
  return (
    <nav aria-label={t('shell.navigation')} data-tour="nav" data-testid="desk-dock" className="mx-dock mx-glass">
      {/* first: the Apps panel, every page and extension (what is not in the dock too) */}
      <Tooltip content={t('nav.apps')} side="top">
        <button type="button" data-tour="nav-apps" data-testid="apps-row" aria-label={t('nav.apps')} aria-haspopup="dialog" data-front={appsOpen || undefined} className="mx-dock-btn" onClick={() => openApps(true)}>
          <Grip className="size-[22px]" strokeWidth={1.7} />
        </button>
      </Tooltip>
      <span className="mx-dock-sep" aria-hidden />
      {all.map((a, i) => {
        const w = wins.find((x) => x.id === a.id)
        // the pages, the pinned extension pages, Settings, then the windows without an entry: each group apart
        const sep = i > 0 && kind(a, i) !== kind(all[i - 1], i - 1)
        return (
          <React.Fragment key={a.id}>
            {sep && <span className="mx-dock-sep" aria-hidden />}
            <Tooltip content={groups.get(a.to) ? `${groups.get(a.to)!.title} · ${a.label}` : a.label} side="top">
              <button type="button" data-tour={a.item ? navTourId(a.item) : undefined} data-app={a.id} data-open={!!w || undefined} data-front={frontId === a.id || undefined} aria-label={a.label} className="mx-dock-btn" onClick={() => click(a)}>
                {a.icon}
                <DockExtra to={a.to} />
              </button>
            </Tooltip>
          </React.Fragment>
        )
      })}
    </nav>
  )
}

/** The space of a project, asked by an address (`at`, a session of that project): when a file not saved in the Files
 *  window would be lost, the question comes first; on yes the space comes on screen and the window of `at` takes it
 *  again (the new space sent it back to its list), on no `at` stays open in the current space. */
function spaceForAddress(there: string, tree: WorkspaceTree, at: string, t: TFn, area: () => { w: number; h: number }) {
  const r = chooseFocusProject(there, tree, t)
  if (typeof r === 'boolean') return
  void r.then((ok) => {
    if (ok && focused(useDesktop.getState())?.id === appOf(at)) useDesktop.getState().open(at, area())
  })
}

export function Desktop() {
  const t = useT()
  const tRef = React.useRef(t)
  tRef.current = t
  const loc = useLocation()
  const navigate = useNavigate()
  const room = React.useRef<HTMLDivElement>(null)
  const area = useArea(room)
  const areaRef = React.useRef(area)
  areaRef.current = area
  const wins = useDesktop((s) => s.wins)
  const order = useDesktop((s) => s.order)
  const front = useDesktop((s) => focused(s))
  const { dock, byId } = useApps()
  const [ghost, setGhost] = React.useState<Rect | null>(null)
  const full = loc.pathname + loc.search + loc.hash
  const qc = useQueryClient()
  const space = useDesktop((s) => s.space)
  const focus = useFocusProject()
  const { data: ws } = useWorkspace()
  const pendingSpace = React.useRef<{ full: string; there: string } | null>(null)
  const tint = focus ? pcVars(ws?.projects.find((p) => p.name === focus)?.color) : undefined

  // The address changed (a link in a window, the palette, a notification, the address the app was opened with): the
  // window of its app takes it, opening or coming to the front if it was not. Before the paint, so the front
  // window never shows a frame at its old address.
  React.useLayoutEffect(() => {
    if (full === IDLE) return
    // a session of another project, asked from a project's space: its own space comes on screen with it
    const here = useDesktop.getState().space
    const there = here ? projectOfAddress(full) : null
    const tree = there && there !== here ? qc.getQueryData<WorkspaceTree>(workspaceQuery().queryKey) : null
    if (there && tree?.projects.some((p) => p.name === there)) spaceForAddress(there, tree, full, tRef.current, () => areaRef.current)
    // the workspace not read yet (the app opened at this address): the space comes on screen once it is there
    pendingSpace.current = there && there !== here && !tree ? { full, there } : null
    const cur = focused(useDesktop.getState())
    if (cur?.path === full) return
    useDesktop.getState().open(full, areaRef.current)
  }, [full, qc])
  React.useEffect(() => {
    const p = pendingSpace.current
    if (!p || p.full !== full || !ws) return
    pendingSpace.current = null
    if (useDesktop.getState().space && ws.projects.some((x) => x.name === p.there)) spaceForAddress(p.there, ws, p.full, tRef.current, () => areaRef.current)
  }, [ws, full])
  // The address follows the front window (read after the effect above, which may just have opened one).
  const frontPath = front?.path
  React.useLayoutEffect(() => {
    const want = focused(useDesktop.getState())?.path ?? IDLE
    if (want !== window.location.pathname + window.location.search + window.location.hash) navigate(want, { replace: true })
  }, [frontPath, space, navigate])

  // The desktop comes on screen (the layout chosen, the app loaded): the top bar comes down, the dock rises, the
  // folders, the widgets and the windows already open arrive in turn (desktop.css "arrival"). Once. On the first
  // load it waits for the boot loader of index.html: it plays as the logo flies to the top bar (`mx-fade` on the
  // desktop: the loader gives it --bd, the flight's start, and everything inside counts from it).
  const [arriving, setArriving] = React.useState(true)
  React.useEffect(() => {
    let id = 0
    const end = () => (id = window.setTimeout(() => setArriving(false), 1400))
    if (window.mxBooted) end()
    else window.addEventListener('mxbooted', end, { once: true })
    return () => {
      window.removeEventListener('mxbooted', end)
      window.clearTimeout(id)
    }
  }, [])
  const shownWins = order.filter((id) => !wins.find((w) => w.id === id)?.min)

  return (
    <div className="mx-desk mx-fade" data-testid="desktop" data-arriving={arriving || undefined}>
      <TopBar area={area} />
      <div ref={room} className="mx-desk-room" data-space={focus || undefined} data-tint={tint ? '' : undefined} style={tint}>
        <Surface area={area} />
        {ghost && <div className="mx-desk-ghost" style={{ left: ghost.x + 6, top: ghost.y + 6, width: ghost.w - 12, height: ghost.h - 12 }} />}
        {wins.map((w) => (
          <WindowView key={w.id} win={w} app={byId(w.id)} area={area} front={front?.id === w.id} z={10 + order.indexOf(w.id)} root={room} ghost={setGhost} enter={arriving ? Math.max(0, shownWins.indexOf(w.id)) : undefined} />
        ))}
        <Dock apps={dock} byId={byId} area={area} />
      </div>
    </div>
  )
}
