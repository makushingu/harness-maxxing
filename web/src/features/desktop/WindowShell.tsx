// What the app does differently when it is a window of the desktop (frame.ts: this document is framed by the
// Windows layout). Nothing for the pages: only the shell around them (components/shell/AppShell.tsx).
import * as React from 'react'
import { useBlocker, useLocation, useNavigate } from 'react-router'
import { PanelLeftOpen } from 'lucide-react'
import { Tooltip } from '@/components/ui'
import { SecondBar, useClosedList } from '@/components/shell/PageList'
import { useT } from '@/i18n'
import { useUI } from '@/stores/ui'
import { appOf, type Host } from './frame'

/** The window's side of the bridge:
 *  - a link to a page of another app (a notification, a widget, a shortcut) is not followed here: the desktop opens
 *    that app's window (the sign-in page too: the whole tab goes there);
 *  - the desktop is told where this window's page is, and when the window is used (it comes to the front);
 *  - the desktop can send a path here (`window.__mxNavigate`). */
export function WindowBridge({ win }: { win: { id: string; host: Host } }) {
  const { id, host } = win
  const loc = useLocation()
  const navigate = useNavigate()
  const path = loc.pathname + loc.search + loc.hash

  const blocker = useBlocker(({ nextLocation }) => appOf(nextLocation.pathname) !== id)
  React.useEffect(() => {
    if (blocker.state !== 'blocked') return
    const to = blocker.location
    blocker.reset()
    host.open(to.pathname + to.search + to.hash)
  }, [blocker, host])

  React.useEffect(() => {
    if (appOf(path) === id) host.located(id, path)
  }, [host, id, path])

  React.useEffect(() => {
    document.documentElement.dataset.framed = ''
    window.__mxNavigate = (to) => void navigate(to)
    const front = () => host.focus(id)
    window.addEventListener('pointerdown', front, true)
    window.addEventListener('focus', front)
    return () => {
      delete window.__mxNavigate
      window.removeEventListener('pointerdown', front, true)
      window.removeEventListener('focus', front)
    }
  }, [host, id, navigate])
  return null
}

/** The page's list (Sessions, Agents, Team...) beside it, as in the sidebar layout: the same second-level bar,
 *  with no main sidebar before it. Closed, a thin rail brings it back (the sidebar entry that shows it on hover is
 *  the desktop's dock, out of this frame). */
export function WindowList() {
  const t = useT()
  const closed = useClosedList()
  return (
    <>
      {closed && (
        <div className="mx-frame flex w-9 shrink-0 justify-center border-r border-sidebar-border pt-2">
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
