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
import { ThemeTrialBar } from './ThemeTrialBar'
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
import { TouchTabBar } from './TouchTabBar'
import { useCompact } from '@/stores/media'
import { useMobileViewport } from '@/lib/mobile-viewport'
import { useAppsPanel, useFeedbackDialog, useScreenshotTool, useShortcutsDialog } from './dialog-stores'
import { useNav } from './nav'
import { RouteProgress } from './RouteProgress'
import { useBootReadyWhenIdle } from '@/lib/bootLoader'
import { useDesktopOn } from '@/features/desktop/on'
import { setFocusProject } from '@/features/desktop/focus'
import { useDesktop } from '@/features/desktop/store'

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
const ScreenshotTool = React.lazy(withGroups(['shot'], () => import('./ScreenshotTool').then((m) => ({ default: m.ScreenshotTool }))))
const FeedbackDialog = React.lazy(withGroups(['feedback'], () => import('./FeedbackDialog').then((m) => ({ default: m.FeedbackDialog }))))

const AppsPanel = React.lazy(withGroups(['apps'], () => import('./AppsPanel').then((m) => ({ default: m.AppsPanel }))))

/** The Apps panel: its code (and words) load once the browser is idle after the first screen (or at the first opening,
 *  whichever comes first) and it stays mounted, so opening it is instant. */
function AppsHost() {
  const open = useAppsPanel((s) => s.open)
  const [ever, setEver] = React.useState(open)
  React.useEffect(() => {
    if (open) setEver(true)
  }, [open])
  React.useEffect(() => {
    const w = window as Window & { requestIdleCallback?: (cb: () => void, o?: { timeout: number }) => number; cancelIdleCallback?: (h: number) => void }
    const later = () => setEver(true)
    if (w.requestIdleCallback) {
      const h = w.requestIdleCallback(later, { timeout: 4000 })
      return () => w.cancelIdleCallback?.(h)
    }
    const h = window.setTimeout(later, 1500)
    return () => window.clearTimeout(h)
  }, [])
  return ever ? (
    <React.Suspense fallback={null}>
      <AppsPanel />
    </React.Suspense>
  ) : null
}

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

/** The Screenshot tool: its code (modern-screenshot is loaded by it on the first capture) only while it is on screen. */
function ScreenshotHost() {
  const open = useScreenshotTool((s) => s.open)
  return open ? (
    <React.Suspense fallback={null}>
      <ScreenshotTool />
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
  useHotkey('mod+k', () => setPalette(!useCommandStore.getState().open), { allowInInput: true, repeat: false })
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

export function AppShell() {
  const bus = useGlobalBus(true)
  useSyncLanguage()
  useShareLook()
  useThemeSync()
  useBootReadyWhenIdle()
  usePrefetch()
  useDoneNotifier()
  const main = React.useRef<HTMLElement>(null)
  useScrollReset(main)
  useMobileViewport()
  const touch = useCompact()
  const goSessions = useTouchHome(touch)
  const teamBubbles = useTeamBubbles(touch)
  const teamOn = useTeamOn()
  // the Windows layout: every page in a window of a desktop, instead of the sidebar and one page
  const desktop = useDesktopOn()
  // the project filter (features/desktop/focus.ts) exists on the desktop only: leaving the Windows layout (the
  // setting, a window made narrow) goes back to every project, and its Sessions window forgets the session it named
  React.useEffect(() => {
    if (!desktop) {
      setFocusProject(null)
      useDesktop.getState().rest()
    }
  }, [desktop])
  return (
    <div className="mx-shell flex h-dvh w-full overflow-hidden">
      <RouteProgress />
      <ConnectionBanner status={bus} />
      <a href="#main" className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-[100] focus:rounded-md focus:bg-popover focus:px-3 focus:py-2 focus:shadow-pop">
        Skip to content
      </a>
      <ThemeTrialBar />
      {!touch && !desktop && <Sidebar />}
      {desktop ? (
        <React.Suspense fallback={null}>
          <Desktop />
        </React.Suspense>
      ) : (
      // touch: the page above the tab bar (TouchTabBar), which takes the bottom safe area in place of the page
      <div className="flex min-w-0 flex-1 flex-col">
      <main
        style={touch ? ({ '--safe-bottom-ui': '0px' } as React.CSSProperties) : undefined}
        id="main"
        ref={main}
        tabIndex={-1}
        className="mx-content relative flex min-w-0 flex-1 flex-col overflow-y-auto pr-[var(--safe-right)] outline-none [scrollbar-gutter:stable] max-md:pb-[var(--safe-bottom-ui)] max-md:pl-[var(--safe-left)]"
      >
        {goSessions ? <Navigate to="/sessions" replace /> : <Outlet />}
      </main>
      {touch && <TouchTabBar shell />}
      </div>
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
      <WhenIdle>
        <CommandPalette />
        <ShortcutsDialog />
        <FeedbackHost />
        <ScreenshotHost />
        <AppsHost />
        <InstallDialog />
        <WhatsNew />
        <TourHost />
        <GuideHost />
      </WhenIdle>
    </div>
  )
}
