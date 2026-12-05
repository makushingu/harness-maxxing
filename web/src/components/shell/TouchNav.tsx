// Touch layout (phones, tablets - html[data-compact], stores/media.ts): no sidebar. The tab bar at the bottom
// (TouchTabBar.tsx) is the menu; the ☰ at the top left of a page that has a list opens that list in a drawer on the
// left (what its second-level sidebar holds on a computer, PageList.tsx; the sessions on the Sessions page).
import * as React from 'react'
import { create } from 'zustand'
import { useLocation } from 'react-router'
import { Menu } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT, withGroups } from '@/i18n'
import { openPalette } from '@/commands/registry'
import { Drawer, DrawerContent, DrawerTitle } from '@/components/ui/drawer'
import { isStandalone } from '@/pwa'
import { useGuideOn, useTour } from '@/tour/store'
import { ListSlot, pageListId, usePageListId } from './PageList'

/** What the drawer shows: 'list' the page's list, 'sessions' the sessions (Sessions page); null: closed. */
type Panel = 'sessions' | 'list' | null
export const useTouchNav = create<{ panel: Panel; setPanel: (p: Panel) => void }>((set) => ({ panel: null, setPanel: (panel) => set({ panel }) }))

const topButton =
  'relative flex size-11 shrink-0 items-center justify-center rounded-xl text-foreground outline-none transition-colors hover:bg-accent active:bg-accent focus-visible:ring-2 focus-visible:ring-ring [&_svg]:size-[22px]'

const onSessions = (path: string) => path === '/sessions' || path.startsWith('/sessions/')
/** The level the ☰ opens: the list of the page open (the menu is the tab bar, TouchTabBar.tsx); null without one. */
const levelHere = (): Panel => (onSessions(location.pathname) ? 'sessions' : pageListId() ? 'list' : null)
const openTouchMenu = () => useTouchNav.getState().setPanel(levelHere())

/** ☰ - the page's list (the drawer). Shown only on a page that has one; the counters live on the tab bar. */
function MenuButton({ className }: { className?: string }) {
  const t = useT()
  const { pathname } = useLocation()
  const list = usePageListId()
  if (!onSessions(pathname) && !list) return null
  return (
    <button type="button" className={cn(topButton, '-ml-1', className)} aria-label={t('shell.openApp')} onClick={openTouchMenu} data-tour="touch-sessions" data-testid="touch-menu-button">
      <Menu />
    </button>
  )
}
/** ☰ of the Sessions screens. */
export const TouchSessionsButton = MenuButton
/** ☰ of every other page (Page.tsx). */
export const TouchListButton = MenuButton

let keepOnce = false
/** The next navigation leaves the page's list open (a step inside the list, not a pick). */
export const keepPageListOpen = () => {
  keepOnce = true
}

/** Opens the page's list (touch: its level of the drawer), from a button of the page (an empty state's "Open the list"). */
export const openPageList = () => useTouchNav.getState().setPanel('list')

/** Closes the drawer and opens the search (the palette). */
export const searchNow = () => {
  useTouchNav.getState().setPanel(null)
  openPalette()
}

const SessionsPanel = React.lazy(withGroups(['files'], () => import('@/pages/sessions/SessionsPanel')))

/** The drawer and its edge gesture. Mounted by AppShell in the touch layout. */
export function TouchDrawers() {
  const t = useT()
  const panel = useTouchNav((s) => s.panel)
  const setPanel = useTouchNav((s) => s.setPanel)
  const location = useLocation()
  // During a showcase or the guide their cards sit above the drawer: no focus trap, a tap on a card does not close it.
  const showing = useTour((s) => s.active)
  const guiding = useGuideOn((s) => s.on)
  const tour = showing || guiding
  const keep = (e: Event) => tour && e.preventDefault()
  // Any navigation closes the drawer (a session picked in the list), but a step inside the page's list (a folder of
  // Files, a mailbox: keepPageListOpen) keeps it.
  React.useEffect(() => {
    const keepIt = keepOnce && useTouchNav.getState().panel === 'list'
    keepOnce = false
    if (!keepIt) setPanel(null)
  }, [location.pathname, location.search, setPanel])
  useEdgeOpen()
  const open = panel !== null
  return (
    <Drawer open={open} onOpenChange={(o) => setPanel(o ? levelHere() : null)} modal={!tour}>
      <DrawerContent side="left" aria-describedby={undefined} data-testid="touch-drawer" data-level={panel || undefined} onInteractOutside={keep}>
        <DrawerTitle className="sr-only">{t('shell.navigation')}</DrawerTitle>
        <div className="flex min-h-0 flex-1 flex-col" data-testid={panel === 'sessions' ? 'touch-sessions' : 'touch-list'}>
          {panel === 'sessions' ? (
            <React.Suspense fallback={null}>
              <SessionsPanel />
            </React.Suspense>
          ) : (
            // the page's list comes in here (PageList)
            <ListSlot className="flex min-h-0 flex-1 flex-col" />
          )}
        </div>
      </DrawerContent>
    </Drawer>
  )
}

/** Installed app (no browser gesture to protect): a swipe from the left edge opens the drawer (as the ☰). In a browser
 *  tab the edges keep the browser's back / forward gestures. */
function useEdgeOpen() {
  React.useEffect(() => {
    if (!isStandalone()) return
    const EDGE = 24
    let armed = false
    let x0 = 0
    let y0 = 0
    const start = (e: TouchEvent) => {
      armed = false
      if (e.touches.length !== 1 || useTouchNav.getState().panel || document.querySelector('[role="dialog"]:not([data-touch-layer])')) return
      const x = e.touches[0].clientX
      armed = x <= EDGE
      x0 = x
      y0 = e.touches[0].clientY
    }
    const move = (e: TouchEvent) => {
      if (!armed) return
      const dx = e.touches[0].clientX - x0
      const dy = e.touches[0].clientY - y0
      if (Math.abs(dy) > Math.abs(dx) && Math.abs(dy) > 10) {
        armed = false
        return
      }
      if (dx > 40) {
        openTouchMenu()
        if (navigator.vibrate) navigator.vibrate(8)
        armed = false
      }
    }
    document.addEventListener('touchstart', start, { passive: true })
    document.addEventListener('touchmove', move, { passive: true })
    return () => {
      document.removeEventListener('touchstart', start)
      document.removeEventListener('touchmove', move)
    }
  }, [])
}
