// The Harness Browser in a window that looks like a browser (LiveView), the same everywhere: "Watch" above a session's
// composer, the "!" of the Office, a topic's / an agent's browser settings. Full screen on a phone. Closing the window
// only hides it: the browser keeps running (it is stopped from its status bar or the Browser page). It shows one
// navigator: the agent's when `context` is an agent folder, else the session's (`session`), unless `nav` says which;
// in the profile that navigator uses (the folder's settings, unless `profile` says which). `start`: a stopped profile
// starts when the window opens.
import * as React from 'react'
import { useT } from '@/i18n'
import { useBrowserNavigator, useBrowserOwner, useBrowserStatus } from '@/lib/queries'
import { Dialog, DialogContent, DialogDescription, DialogTitle, Skeleton } from '@/components/ui'
import { navOf } from './profiles'

const LiveView = React.lazy(() => import('./LiveView').then((m) => ({ default: m.LiveView })))
const VncView = React.lazy(() => import('./VncView').then((m) => ({ default: m.VncView })))

export function BrowserWindow({ open, onOpenChange, who, start, session, context, profile, nav }: {
  open: boolean
  onOpenChange: (v: boolean) => void
  who?: string
  start?: boolean
  session?: string
  context?: string
  profile?: string
  nav?: string
}) {
  const t = useT()
  const asked = nav || navOf(session, context)
  const person = asked === 'me' && !nav
  const { data: st } = useBrowserStatus(open)
  const known = person ? undefined : st?.navigators.find((n) => n.id === asked)?.profile
  const owner = useBrowserOwner(context || '', open && !profile && !known && !!context)
  const pid = profile || known || owner.data?.profile || (context ? undefined : 'main')
  // a topic's browser, opened by the person: their browser, put on that profile (its tabs follow, asleep)
  const me = st?.navigators.find((n) => n.id === 'me')
  const move = useBrowserNavigator()
  const moved = React.useRef('')
  React.useEffect(() => {
    // asked once per opening: closed, or refused, it is asked again (the person's browser may have moved meanwhile)
    if (!open) moved.current = ''
    if (!open || !person || !pid || !me || me.profile === pid || moved.current === pid) return
    moved.current = pid
    move.mutate({ profile: pid }, { onError: () => (moved.current = '') })
  }, [open, person, pid, me, move])
  const id = person ? (me && me.profile === pid ? 'me' : undefined) : asked
  const livePid = pid
  // a profile shown on a virtual screen: its noVNC page, unless the person asked for the Harness live view of it
  const vnc = !!pid && st?.profiles.find((p) => p.id === pid)?.shown === 'vnc'
  const [harness, setHarness] = React.useState(false)
  // "Maximized": the window takes the whole page of Harness (nothing of the app behind it). Kept on this device.
  const [max, setMax] = React.useState(() => {
    try {
      return window.localStorage.getItem('mx-browser-max') === '1'
    } catch {
      return false
    }
  })
  const toggleMax = () =>
    setMax((v) => {
      try {
        window.localStorage.setItem('mx-browser-max', v ? '0' : '1')
      } catch {
        /* private mode */
      }
      return !v
    })
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        hideClose
        onOpenAutoFocus={(e) => e.preventDefault()}
        className={"gap-0 overflow-hidden p-0 md:p-0 max-md:inset-0 max-md:max-h-none max-md:rounded-none max-md:pt-(--safe-top) max-md:pb-(--safe-bottom) md:max-h-none md:max-w-none [&>div[aria-hidden]:first-child]:hidden " + (max && vnc && !harness ? 'md:inset-0 md:top-0 md:left-0 md:h-dvh md:w-screen md:translate-x-0 md:translate-y-0 md:rounded-none md:border-0' : 'md:h-[min(92dvh,1200px)] md:w-[min(96vw,1800px)]')}
        data-testid="browser-window"
      >
        <DialogTitle className="sr-only">{who ? t('browser.topicTitle', { name: who }) : t('browser.name')}</DialogTitle>
        <DialogDescription className="sr-only">{t('browser.dialogDesc')}</DialogDescription>
        <React.Suspense fallback={<Skeleton className="m-4 h-80" />}>
          {livePid && id && vnc && !harness ? (
            <VncView profile={livePid} nav={id} who={who} onMinimize={() => onOpenChange(false)} onHarness={() => setHarness(true)} maximized={max} onMaximize={toggleMax} className="h-full" />
          ) : livePid && id && st ? (
            <>
              <LiveView profile={livePid} nav={id} session={session} who={who} start={start} onMinimize={() => onOpenChange(false)} className="h-full" />
              {vnc && (
                <button type="button" onClick={() => setHarness(false)} className="absolute bottom-3 left-3 z-10 rounded-full border bg-background/90 px-3 py-1 text-[12px] shadow-sm hover:bg-accent" data-testid="browser-vnc-back">
                  {t('browser.vnc.back')}
                </button>
              )}
            </>
          ) : (
            <Skeleton className="m-4 h-80" />
          )}
        </React.Suspense>
      </DialogContent>
    </Dialog>
  )
}
