// Touch layout (phones, tablets - html[data-compact]): the tab bar at the bottom of every screen. It takes the place of
// the first-level sidebar (the menu): Jarvis, Sessions and Agents (each when switched on), then Apps, which opens the
// Apps panel (every page, Home and Settings included). The second level stays where it was: the ☰ at the top left
// opens the list of the page (the sessions on the Sessions page). A tap on the tab of the page already open opens that
// list, like the ☰. Hidden while the on-screen keyboard is up (globals.css .mx-tabbar, lib/mobile-viewport.ts), so the
// message box sits right above the keys.
import * as React from 'react'
import { useLocation, useNavigate } from 'react-router'
import { Bot, Grip, MessagesSquare } from 'lucide-react'
import { useAgentsAttention, useHealth, useSettings } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { useT, type TKey } from '@/i18n'
import { CountBadge, CountDot } from '@/components/ui'
import { JarvisIcon } from './JarvisIcon'
import { useBadgeOn, useSessionBadge } from './nav'
import { useAppsPanel } from './dialog-stores'
import { pageListId } from './PageList'
import { healthTone } from './HealthIndicator'
import { usePendingUpdate } from './UpdateIndicator'
import { useTouchNav } from './TouchNav'

const under = (path: string, to: string) => path === to || path.startsWith(to + '/')

const tabClass =
  'relative flex h-[52px] min-w-0 flex-1 flex-col items-center justify-center gap-0.5 pt-1.5 pb-1 text-[11px] font-medium text-muted-foreground outline-none transition-colors active:text-foreground focus-visible:text-foreground [&>svg]:size-[22px] [&>svg]:[stroke-width:1.7]'

function Tab({ label, icon: Icon, active, onClick, badge, testid }: { label: TKey; icon: React.ElementType; active?: boolean; onClick: () => void; badge?: React.ReactNode; testid: string }) {
  const t = useT()
  return (
    <button type="button" onClick={onClick} aria-current={active ? 'page' : undefined} data-testid={testid} data-tour={testid} className={cn(tabClass, active && 'text-foreground [&>svg]:text-primary [&>svg]:[stroke-width:2]')}>
      <Icon />
      <span className="max-w-full truncate">{t(label)}</span>
      {badge && <span className="absolute top-0.5 left-1/2 ml-2">{badge}</span>}
    </button>
  )
}

export function TouchTabBar({ shell }: { shell?: boolean }) {
  const t = useT()
  const { pathname } = useLocation()
  const navigate = useNavigate()
  const { data: s } = useSettings()
  const appsOpen = useAppsPanel((x) => x.open)
  const setApps = useAppsPanel((x) => x.setOpen)
  const { unread, running, errors } = useSessionBadge()
  const attention = useAgentsAttention()
  const agentsBadge = useBadgeOn('/agents') ? attention : 0
  // an update waits or the server needs attention: a dot on Apps (Settings and Home are in the panel)
  const pending = usePendingUpdate()
  const { data: h } = useHealth()
  const tone = healthTone(h)
  const alert = pending ? 'bg-primary' : tone === 'error' ? 'bg-destructive' : tone === 'warn' ? 'bg-warning' : null
  // the page already open: its tab opens its list (the drawer's second level), else the tab opens the page
  const go = (to: string) => () => {
    setApps(false)
    if (!under(pathname, to)) return navigate(to)
    if (to === '/sessions') useTouchNav.getState().setPanel('sessions')
    else if (pageListId()) useTouchNav.getState().setPanel('list')
  }
  const jarvis = !!s?.jarvis_feature
  const agents = s ? !!s.agents_page : true
  return (
    <nav aria-label={t('shell.navigation')} data-testid="touch-tabbar" data-tour="touch-tabbar" data-shell={shell || undefined} className="mx-tabbar flex shrink-0 items-stretch border-t border-border bg-background/95 pr-[var(--safe-right)] pb-[var(--mx-safe-bar)] pl-[var(--safe-left)]">
      {jarvis && <Tab testid="tab-jarvis" label="nav.jarvis" icon={JarvisIcon} active={!appsOpen && under(pathname, '/jarvis')} onClick={go('/jarvis')} />}
      <Tab
        testid="tab-sessions"
        label="nav.sessions"
        icon={MessagesSquare}
        active={!appsOpen && under(pathname, '/sessions')}
        onClick={go('/sessions')}
        badge={unread > 0 ? <CountBadge count={unread} tone={errors ? 'error' : 'unread'} className="ring-2 ring-background" /> : running > 0 ? <CountDot tone="running" /> : null}
      />
      {agents && (
        <Tab testid="tab-agents" label="nav.agents" icon={Bot} active={!appsOpen && under(pathname, '/agents')} onClick={go('/agents')} badge={agentsBadge > 0 ? <CountBadge count={agentsBadge} className="ring-2 ring-background" /> : null} />
      )}
      <Tab testid="tab-apps" label="nav.apps" icon={Grip} active={appsOpen} onClick={() => setApps(!appsOpen)} badge={alert ? <span aria-hidden className={cn('block size-2 rounded-full ring-2 ring-background', alert)} /> : null} />
    </nav>
  )
}
