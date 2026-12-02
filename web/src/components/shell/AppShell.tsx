import * as React from 'react'
import { store as lsStore } from '@/lib/utils'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { loadFileViewer, warmFileViewer } from '@/features/files/viewerLoad'
import { FILE_HREF, useFileViewer } from '@/features/files/viewerStore'
import { useMyBrowserOpen } from '@/features/browser/open'
import { Navigate, Outlet, useLocation, useNavigate } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import { useThemeSync } from '@/features/themes/useThemeSync'
import { useGlobalBus } from '@/lib/sse'
import { api } from '@/lib/api'
import { startIdlePrefetch } from '@/lib/prefetchIdle'
import { ConnectionBanner } from './ConnectionBanner'
import { useAuthState, useSettings } from '@/lib/queries'
import { useDoneNotifier } from '@/features/notify/useDoneNotifier'
import { checkVersion, useWhatsNew } from '@/features/whatsnew/store'
import { useUI } from '@/stores/ui'
import { useTeamUI } from '@/features/team/store'
import { withGroups } from '@/i18n'
import { useHotkey } from '@/commands/shortcuts'
import { useCommandStore } from '@/commands/registry'
import { Sidebar } from './Sidebar'
import { TouchDrawers } from './TouchNav'
import { useCompact } from '@/stores/media'
import { useMobileViewport } from '@/lib/mobile-viewport'
import { useFeedbackDialog, useShortcutsDialog } from './dialog-stores'
import { useNav } from './nav'
import { RouteProgress } from './RouteProgress'
import { useBootReadyWhenIdle } from '@/lib/bootLoader'
import { framed } from '@/features/desktop/frame'
import { useDesktopOn } from '@/features/desktop/on'
import { WindowBridge, WindowList } from '@/features/desktop/WindowShell'

// Rarely-used overlays are separate chunks: they are fetched when the browser is idle (or at first use),
// not before the first paint.
const CommandPalette = React.lazy(() => import('./CommandPalette').then((m) => ({ default: m.CommandPalette })))
const ShortcutsDialog = React.lazy(() => import('./ShortcutsDialog').then((m) => ({ default: m.ShortcutsDialog })))
const TourHost = React.lazy(withGroups(['tour'], () => import('@/tour/Tour').then((m) => ({ default: m.TourHost }))))
const GuideHost = React.lazy(withGroups(['tour'], () => import('@/guide/Guide').then((m) => ({ default: m.GuideHost }))))
const InstallDialog = React.lazy(() => import('@/pwa/InstallDialog').then((m) => ({ default: m.InstallDialog })))

/** Mounts its children once the browser is idle (or after 2.5 s), so they never compete with the first paint. */
function WhenIdle({ children }: { children: React.ReactNode }) {
  const [ready, setReady] = React.useState(false)
  React.useEffect(() => {
    const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number; cancelIdleCallback?: (h: number) => void }
    if (w.requestIdleCallback) {
      const h = w.requestIdleCallback(() => setReady(true), { timeout: 2500 })
      return () => w.cancelIdleCallback?.(h)
    }
    const h = setTimeout(() => setReady(true), 1200)
    return () => clearTimeout(h)
  }, [])
  return ready ? <React.Suspense fallback={null}>{children}</React.Suspense> : null
}

/** Once the boot loader is gone and the browser idle: warm the sidebar pages and the Sessions page's first screen
 *  (lib/prefetchIdle.ts). Needs a fast connection. */
function usePrefetch() {
  const qc = useQueryClient()
  React.useEffect(() => startIdlePrefetch(qc), [qc])
}

const WhatsNewDialog = React.lazy(withGroups(['show'], () => import('@/features/whatsnew/WhatsNewDialog')))
const MyBrowserWindow = React.lazy(withGroups(['browser'], () => import('@/features/browser/MyBrowserWindow').then((m) => ({ default: m.MyBrowserWindow }))))
const TeamLive = React.lazy(() => import('@/features/team/Live').then((m) => ({ default: m.TeamLive })))
const TeamBubbles = React.lazy(withGroups(['team'], () => import('@/features/team/TeamBubbles').then((m) => ({ default: m.TeamBubbles }))))
/** The desktop of the Windows layout (Settings -> Appearance -> Layout): loaded only by who picked it. */
const Desktop = React.lazy(withGroups(['desktop'], () => import('@/features/desktop/Desktop').then((m) => ({ default: m.Desktop }))))
const FeedbackDialog = React.lazy(withGroups(['feedback'], () => import('./FeedbackDialog').then((m) => ({ default: m.FeedbackDialog }))))

/** The Feedback dialog: its code (and words) load the first time it is opened, then it stays mounted for its animations. */
function FeedbackHost() {
  const open = useFeedbackDialog((s) => s.open)
  const [ever, setEver] = React.useState(open)
  React.useEffect(() => {
    if (open) setEver(true)
  }, [open])
  return ever ? (
    <React.Suspense fallback={null}>
      <FeedbackDialog />
    </React.Suspense>
  ) : null
}

/** The file viewer: its code loads the first time a file is opened, or as soon as the pointer reaches a file of a
 *  conversation. Mounted without Suspense: React keeps a fallback it has shown for 300 ms, even an empty one. */
/** The person's browser window (openMyBrowser): its code loads the first time it is asked for. */
function MyBrowserHost() {
  const open = useMyBrowserOpen()
  const asked = React.useRef(false)
  if (open) asked.current = true
  if (!asked.current) return null
  return (
    <React.Suspense fallback={null}>
      <MyBrowserWindow />
    </React.Suspense>
  )
}

function FileViewer() {
  const open = useFileViewer((s) => s.open)
  const [Host, setHost] = React.useState<React.ComponentType | null>(null)
  React.useEffect(() => {
    if (!open || Host) return
    let live = true
    loadFileViewer().then(
      (m) => live && setHost(() => m.default),
      (e) =>
        live &&
        setHost(() => () => {
          throw e // the boundary below says the viewer could not load
        }),
    )
    return () => {
      live = false
    }
  }, [open, Host])
  React.useEffect(() => {
    if (Host) return
    const warm = (e: Event) => {
      if (e.target instanceof Element && e.target.closest(`[data-mx-file], a[href^="${FILE_HREF}"]`)) warmFileViewer()
    }
    document.addEventListener('pointerover', warm, { passive: true })
    return () => document.removeEventListener('pointerover', warm)
  }, [Host])
  return Host ? (
    <ErrorBoundary className="fixed bottom-4 left-1/2 z-50 -translate-x-1/2 bg-popover">
      <Host />
    </ErrorBoundary>
  ) : null
}

/** "What's new" after an update: decided from the running version, the dialog (Markdown) loads only when shown. */
function WhatsNew() {
  const { data } = useAuthState()
  const open = useWhatsNew((s) => s.open)
  const [loaded, setLoaded] = React.useState(false)
  React.useEffect(() => checkVersion(data?.version), [data?.version])
  React.useEffect(() => {
    if (open) setLoaded(true)
  }, [open])
  return loaded ? (
    <React.Suspense fallback={null}>
      <WhatsNewDialog />
    </React.Suspense>
  ) : null
}

/** The look chosen here (theme, accent, tint) goes to the server: the sign-in page and new browsers show it. */
function useShareLook() {
  const { data: auth } = useAuthState()
  const serverLook = auth?.look
  React.useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    const send = () => {
      const { theme, accent, tint, lookChosen } = useUI.getState()
      if (lookChosen) void api.put('/api/settings/look', { theme, accent, tint }).catch(() => {})
    }
    // Once, if the server never got one (servers updated to this version keep the look of the first browser).
    if (serverLook === null) send()
    const unsub = useUI.subscribe((s, prev) => {
      if (s.theme === prev.theme && s.accent === prev.accent && s.tint === prev.tint) return
      clearTimeout(timer)
      timer = setTimeout(send, 600)
    })
    return () => {
      clearTimeout(timer)
      unsub()
    }
  }, [serverLook])
}

/** Keeps the local language in sync with the server settings (source of truth once signed in). */
function useSyncLanguage() {
  const { data } = useSettings()
  const setLanguage = useUI((s) => s.setLanguage)
  React.useEffect(() => {
    if (data?.language) setLanguage(data.language)
  }, [data?.language, setLanguage])
  // "Presentation mode by default": applied once per browser, the first time settings are read.
  React.useEffect(() => {
    if (!data || lsStore.get('mx-presentation-init')) return
    lsStore.set('mx-presentation-init', '1')
    if (data.presentation_default) useUI.getState().setPresentation(true)
  }, [data])
}

function GlobalHotkeys() {
  const navigate = useNavigate()
  const setPalette = useCommandStore((s) => s.setOpen)
  const toggleSidebar = useUI((s) => s.toggleSidebar)
  const setShortcuts = useShortcutsDialog((s) => s.setOpen)
  const nav = useNav()
  // in a window of the desktop (features/desktop), the palette is the desktop's
  const win = framed()
  useHotkey('mod+k', () => (win ? win.host.palette() : setPalette(!useCommandStore.getState().open)), { allowInInput: true, repeat: false })
  useHotkey('mod+\\', toggleSidebar, { allowInInput: true, repeat: false })
  useHotkey('?', () => setShortcuts(true))
  useHotkey('shift+p', () => useUI.getState().setPresentation(!useUI.getState().presentation), { repeat: false })
  return (
    <>
      {nav.map((n) => (
        <NavHotkey key={n.to} combo={`g ${n.key}`} onFire={() => navigate(n.to)} />
      ))}
    </>
  )
}
function NavHotkey({ combo, onFire }: { combo: string; onFire: () => void }) {
  useHotkey(combo, onFire)
  return null
}

/** Touch layout: the app opened on `/` goes straight to the last session (Settings -> General -> When the app opens),
 *  before the dashboard is drawn. Only the first screen of a load: the dashboard stays one tap away in the app menu. */
function useTouchHome(touch: boolean): boolean {
  const { pathname, search } = useLocation()
  const [entry] = React.useState(() => touch && pathname === '/' && !search && useUI.getState().touchHome === 'session')
  const left = React.useRef(false)
  if (pathname !== '/') left.current = true
  return entry && !left.current
}

/** Scroll the main region to top on page change (not on search-param changes). */
function useScrollReset(ref: React.RefObject<HTMLElement | null>) {
  const { pathname } = useLocation()
  React.useLayoutEffect(() => {
    ref.current?.scrollTo({ top: 0 })
  }, [pathname, ref])
}

/** Team (Settings -> Features -> team_page), desktop only: the Messenger-style bubbles on every page but /team. */
function useTeamBubbles(touch: boolean) {
  const { data: s } = useSettings()
  const { pathname } = useLocation()
  const on = useUI((u) => u.teamBubbles)
  const hidden = useTeamUI((u) => u.hidden)
  return on && !hidden && !touch && !!s?.team_page && !pathname.startsWith('/team')
}

/** Team on: presence for the contacts and notifications of new messages, on every page and device. */
function useTeamOn() {
  const { data: s } = useSettings()
  return !!s?.team_page
}

/** What one document per browser tab does, not every window of the desktop (features/desktop: each window is the
 *  app in a frame): sharing the look with the server, warming the other pages, the "turn finished" notifications. */
function TabOnly() {
  useShareLook()
  usePrefetch()
  useDoneNotifier()
  return null
}

export function AppShell() {
  const bus = useGlobalBus(true)
  useSyncLanguage()
  useThemeSync()
  useBootReadyWhenIdle()
  // a window of the desktop (this document is framed by it), or the desktop itself (the Windows layout)
  const win = framed()
  const desktop = useDesktopOn()
  const main = React.useRef<HTMLElement>(null)
  useScrollReset(main)
  useMobileViewport()
  const touch = useCompact()
  const goSessions = useTouchHome(touch)
  const teamBubbles = useTeamBubbles(touch) && !win
  const teamOn = useTeamOn() && !win
  return (
    <div className="mx-shell flex h-dvh w-full overflow-hidden">
      <RouteProgress />
      <ConnectionBanner status={bus} />
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[100] focus:rounded-md focus:bg-popover focus:px-3 focus:py-2 focus:shadow-pop">
        Skip to content
      </a>
      {!win && <TabOnly />}
      {win && <WindowBridge win={win} />}
      {!touch && !win && !desktop && <Sidebar />}
      {!touch && win && <WindowList />}
      {desktop ? (
        <React.Suspense fallback={null}>
          <Desktop />
        </React.Suspense>
      ) : (
      <main
        id="main"
        ref={main}
        tabIndex={-1}
        className="mx-content relative flex min-w-0 flex-1 flex-col overflow-y-auto pr-[var(--safe-right)] outline-none [scrollbar-gutter:stable] max-md:pb-[var(--safe-bottom-ui)] max-md:pl-[var(--safe-left)]"
      >
        {goSessions ? <Navigate to="/sessions" replace /> : <Outlet />}
      </main>
      )}
      {teamBubbles && (
        <React.Suspense fallback={null}>
          <TeamBubbles />
        </React.Suspense>
      )}
      {teamOn && (
        <React.Suspense fallback={null}>
          <TeamLive />
        </React.Suspense>
      )}
      {touch && <TouchDrawers />}
      <GlobalHotkeys />
      <FileViewer />
      <MyBrowserHost />
      {/* a window of the desktop leaves these to the desktop: one palette, one tour, one "What's new" */}
      {!win && (
      <WhenIdle>
        <CommandPalette />
        <ShortcutsDialog />
        <FeedbackHost />
        <InstallDialog />
        <WhatsNew />
        <TourHost />
        <GuideHost />
      </WhenIdle>
      )}
    </div>
  )
}
