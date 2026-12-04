import * as React from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router'
import { Blocks, ChevronRight, Grip, PanelLeftClose, PanelLeftOpen, Search } from 'lucide-react'
import { SECOND_W, SIDEBAR_W, useUI } from '@/stores/ui'
import { sideMax } from './barWidths'
import { useViewportWidth } from './useViewportWidth'
import { useIsTablet } from '@/stores/media'
import { useAgentsAttention, useFeed, useOrderPins, useSaveSettings, useSettings, useTeam } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { openPalette } from '@/commands/registry'
import { Button, CountBadge, CountDot, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuTrigger, KeepTooltipShape, Kbd, MOD, NamedIcon, Tooltip } from '@/components/ui'
import { iconBtn, navRow, navTourId, useBadgeOn, useNavEntries, useSessionBadge, type NavItem, type PinnedPage } from './nav'
import { armEntryPeek, entryPeek, SecondBar, useClosedList } from './PageList'
import { Logo } from './Logo'
import { ResizeEdge } from './ResizeEdge'
import { ActiveMark } from './ActiveMark'
import { StatusBlock } from './HealthIndicator'
import { HelpMenu } from './HelpMenu'
import { UpdateIndicator } from './UpdateIndicator'
import { useDragOrder } from './dragOrder'
import { useAppsPanel } from './dialog-stores'
import { reslot, subGroups } from './appsLayout'
import { searchNow } from './TouchNav'
import { useShowSessions } from '@/features/notify/showSessions'
import { usePrefetchLink } from '@/pages/pageData'

/** Team entry: its unread count (a chat goes into a bubble from the Team page: "Open in a bubble"). */
export function TeamNavExtra({ collapsed }: { collapsed: boolean }) {
  const { data } = useTeam()
  const on = useBadgeOn('/team')
  const unread = (on && data?.chats.reduce((n, c) => n + (c.muted ? 0 : c.unread), 0)) || 0
  if (collapsed) return unread ? <span className={FOLDED_DOT}><CountDot tone="unread" /></span> : null
  return <CountBadge count={unread} />
}

/** Agents entry: new results + approvals waiting, summed over the agents. */
export function AgentsNavExtra({ collapsed }: { collapsed: boolean }) {
  const t = useT()
  const attention = useAgentsAttention()
  const n = useBadgeOn('/agents') ? attention : 0
  if (collapsed) return n ? <span className={FOLDED_DOT}><CountDot tone="unread" /></span> : null
  return (
    <span className="empty:hidden">
      <CountBadge count={n} title={t('nav.agentsUnread', { count: n })} />
    </span>
  )
}

/** Home entry: the unread notifications (the dashboard holds their panel, its bell opens /feed), red when one of them
 *  is an error. */
export function HomeNavExtra({ collapsed }: { collapsed: boolean }) {
  const t = useT()
  const { data } = useFeed()
  const on = useBadgeOn('/')
  const unread = on ? (data?.unread ?? 0) : 0
  const tone = data?.unread_errors ? 'error' : 'unread'
  const title = (data?.unread_errors ? `${t('sessions.state.error')} - ` : '') + t('feed.unreadCount', { count: unread })
  if (collapsed) return unread ? <span className={FOLDED_DOT} title={title}><CountDot tone={tone} /></span> : null
  return (
    <span className="empty:hidden" data-testid="home-feed-count">
      <CountBadge count={unread} tone={tone} title={title} />
    </span>
  )
}

/** Folded bar: where a counter dot sits on a 44 px icon row (top-right corner of the icon). */
const FOLDED_DOT = 'absolute top-1 right-1 flex size-4 items-center justify-center'
/** The active page's marker on the bar's left edge (the folded rows sit 10 px from it, the unfolded ones 12 px). */
const activeMark = (collapsed: boolean) => cn('absolute top-2 bottom-2 w-[3px] rounded-r-full bg-primary', collapsed ? '-left-2.5 top-2.5 bottom-2.5' : '-left-3')

/** 'up' / 'down' / 'both' while rows of the scroller are out of sight on that side, '' when it all fits. */
function useScrollEdges(ref: React.RefObject<HTMLElement | null>): string {
  const [edges, setEdges] = React.useState('')
  React.useEffect(() => {
    const el = ref.current
    if (!el) return
    const check = () => {
      const up = el.scrollTop > 1
      const down = el.scrollTop + el.clientHeight < el.scrollHeight - 1
      setEdges(up && down ? 'both' : up ? 'up' : down ? 'down' : '')
    }
    check()
    el.addEventListener('scroll', check, { passive: true })
    const ro = new ResizeObserver(check)
    ro.observe(el)
    if (el.firstElementChild) ro.observe(el.firstElementChild)
    return () => {
      el.removeEventListener('scroll', check)
      ro.disconnect()
    }
  }, [ref])
  return edges
}

/** Width of the folded icon bar. */
const FOLDED_W = 64

/** The Extensions section, after the pages: its title folds / unfolds the extension pages pinned in Settings -> Pages
 *  (kept per browser), dragged into the order you like; folded bar: a menu beside it. Which pages: Settings -> Pages. Its own component, so the
 *  memoized sidebar does not re-render on every URL change for its active mark. */
function ExtFolder({ pins, collapsed, drawer, idx }: { pins: PinnedPage[]; collapsed: boolean; drawer?: boolean; idx: number }) {
  const t = useT()
  const navigate = useNavigate()
  const prefetchLink = usePrefetchLink()
  const open = useUI((s) => s.extFolderOpen)
  const setOpen = useUI((s) => s.setExtFolderOpen)
  const onExt = useLocation().pathname.toLowerCase().startsWith('/x/')       // routes ignore the case: /X/foo too
  const orderPins = useOrderPins()
  const { data: s } = useSettings()
  const saveSettings = useSaveSettings()
  const drag = useDragOrder(
    pins.map((p) => p.id),
    (ids) => {
      orderPins.mutate(ids)
      // the Apps panel keeps the same order (its layout is what the sidebar follows)
      if (s?.apps_layout?.length) saveSettings.mutate({ apps_layout: reslot(s.apps_layout, ids.map((id) => `/x/${id}`)) })
    },
    'ext',
  )
  const groups = React.useMemo(() => subGroups(s?.apps_layout), [s?.apps_layout])
  const label = t('ext.hubTitle')
  if (collapsed)
    return (
      <>
      <GroupHead title={label} collapsed />
      <DropdownMenu>
        <Tooltip content={label} side="right">
          <DropdownMenuTrigger asChild>
            <button type="button" data-tour="nav-extensions" aria-label={label} style={{ '--i': idx } as React.CSSProperties} className={cn('mx-boot-item', navRow(true, onExt))}>
              {onExt && <ActiveMark className={activeMark(true)} collapsed />}
              <Blocks className={cn('size-[18px] shrink-0', onExt && 'text-primary')} />
            </button>
          </DropdownMenuTrigger>
        </Tooltip>
        <DropdownMenuContent side="right" align="start" className="min-w-52">
          {pins.map((p, i) => {
            const g = groups.get(p.to)
            return (
              <React.Fragment key={p.id}>
                {g && g !== groups.get(pins[i - 1]?.to) && <DropdownMenuLabel>{g.title}</DropdownMenuLabel>}
                <DropdownMenuItem onSelect={() => navigate(p.to)}>
                  <NamedIcon name={p.icon} /> {p.name}
                </DropdownMenuItem>
              </React.Fragment>
            )
          })}
        </DropdownMenuContent>
      </DropdownMenu>
      </>
    )
  return (
    <>
      {/* a section title like the groups of the Apps panel; a click folds / unfolds its list */}
      <button
        type="button"
        data-tour="nav-extensions"
        data-testid="ext-folder"
        data-nav-group
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        style={{ '--i': idx } as React.CSSProperties}
        className={cn(
          'mx-boot-item group/ext flex w-full items-center gap-1 rounded-md px-3 pt-3 pb-1 text-left text-[11px] font-medium tracking-wide uppercase transition-colors hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
          !open && onExt ? 'text-primary' : 'text-muted-foreground/80',
        )}
      >
        <span className="flex-1 truncate">{label}</span>
        <ChevronRight className={cn('size-3.5 shrink-0 opacity-60 transition-transform group-hover/ext:opacity-100', open && 'rotate-90')} />
      </button>
      {open && (
        <div className="grid gap-0.5" data-testid="ext-folder-list">
          {drag.order.map((id, i) => {
            const p = pins.find((x) => x.id === id)
            if (!p) return null
            const g = groups.get(p.to)
            const head = g && g !== groups.get(`/x/${drag.order[i - 1]}`)
            return (
              <React.Fragment key={p.id}>
              {head && <GroupHead title={g.title} collapsed={false} sub />}
              <NavLink
                to={p.to}
                {...prefetchLink(p.to)}
                {...(drawer ? {} : drag.props(p.id))}
                data-ext={p.id}
                className={({ isActive }) => navRow(false, isActive)}
              >
                {({ isActive }) => (
                  <>
                    {isActive && <ActiveMark className={activeMark(false)} collapsed={false} />}
                    <NamedIcon name={p.icon} className={cn('size-[18px] shrink-0', isActive && 'text-primary')} />
                    <span className="flex-1 truncate">{p.name}</span>
                  </>
                )}
              </NavLink>
              </React.Fragment>
            )
          })}
        </div>
      )}
    </>
  )
}

/** The title of an Apps panel group above its first app in the sidebar (a short line on the folded bar). */
function GroupHead({ title, collapsed, sub }: { title: string; collapsed: boolean; sub?: boolean }) {
  if (collapsed) return <div aria-hidden className="mx-auto my-1.5 h-px w-5 shrink-0 bg-sidebar-border" data-nav-group />
  return (
    <div data-nav-group className={cn('truncate px-3 pt-3 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground/80 uppercase', sub && 'pt-2 normal-case tracking-normal text-muted-foreground/70')} title={title}>
      {title}
    </div>
  )
}

/** Unfolded sidebar: the Apps button, first icon of the last line (Apps, theme, presentation, Help, Settings). */
function AppsButton() {
  const t = useT()
  const open = useAppsPanel((s) => s.open)
  const setOpen = useAppsPanel((s) => s.setOpen)
  return (
    <Tooltip content={t('nav.apps')} side="top">
      <button type="button" data-tour="nav-apps" data-testid="apps-row" aria-label={t('nav.apps')} aria-haspopup="dialog" onClick={() => setOpen(true)} className={iconBtn(open)}>
        <Grip />
      </button>
    </Tooltip>
  )
}

/** The Apps row of the folded bar, above Help and Settings: opens the Apps panel (every page and extension, pinned or not). */
function AppsRow({ collapsed, idx }: { collapsed: boolean; idx: number }) {
  const t = useT()
  const open = useAppsPanel((s) => s.open)
  const setOpen = useAppsPanel((s) => s.setOpen)
  const label = t('nav.apps')
  return (
    <Tooltip content={collapsed ? label : null} side="right">
      <button
        type="button"
        data-tour="nav-apps"
        data-testid="apps-row"
        aria-label={collapsed ? label : undefined}
        aria-haspopup="dialog"
        onClick={() => setOpen(true)}
        style={{ '--i': idx } as React.CSSProperties}
        className={cn('mx-boot-item', navRow(collapsed, open))}
      >
        <Grip className="size-[18px] shrink-0" />
        {!collapsed && <span className="flex-1 truncate text-left">{label}</span>}
      </button>
    </Tooltip>
  )
}

/** Memoized: the shell re-renders on every URL change (a session switched in the Sessions page's tabs too), and the
 *  bar has nothing to redo then (its links follow the URL by themselves). */
export const Sidebar = React.memo(function Sidebar({ drawer }: { /** touch layout: the menu level of the left drawer (TouchNav.tsx) - always unfolded, no pin, resize, drag or second bar */ drawer?: boolean }) {
  const prefetchLink = usePrefetchLink()
  const t = useT()
  const { pages, pins, end } = useNavEntries()
  const userCollapsed = useUI((s) => s.sidebarCollapsed)
  const toggle = useUI((s) => s.toggleSidebar)
  const tablet = useIsTablet()
  // Folded (the default): an icon bar. Pinned: the labelled sidebar. Only the pin changes it.
  const pinned = drawer || (!tablet && !userCollapsed)
  const collapsed = !pinned
  const badge = useSessionBadge()
  const showSessions = useShowSessions()
  // the width dragged, narrower when the window is too small to leave the page its room (barWidths.ts)
  const maxW = sideMax(useViewportWidth(), SIDEBAR_W, SECOND_W)
  const width = Math.min(useUI((s) => s.sidebarWidth) ?? SIDEBAR_W.default, maxW)
  const setWidth = useUI((s) => s.setSidebarWidth)
  const barW = pinned ? width : FOLDED_W
  const slot = React.useRef<HTMLDivElement>(null)
  const saveSettings = useSaveSettings()
  const { data: settings } = useSettings()
  const groups = React.useMemo(() => subGroups(settings?.apps_layout), [settings?.apps_layout])

  // the page open has a list and the second-level sidebar is closed: resting on its entry shows the list over the page
  const closedList = useClosedList()
  const noPeek = drawer ? null : closedList
  const navItem = (item: NavItem, idx: number, drag?: object) => {
    const label = t(item.label)
    const list = item.to.slice(1)
    const peek = noPeek === list
    // Unfolded: the counters stay mounted so they can animate out when they reach 0.
    const showBadge = item.to === '/sessions' && (!collapsed || badge.unread > 0 || badge.running > 0)
    return (
      // folded: a tooltip, but not over the page's own list showing
      <Tooltip key={item.to} content={collapsed && !peek ? label : null} side="right">
        <NavLink
          to={item.to}
          {...prefetchLink(item.to)}
          {...(drawer ? {} : drag)}
          end={item.end}
          data-tour={navTourId(item)}
          {...(peek ? entryPeek : { onClick: (e: React.MouseEvent) => armEntryPeek(list, e) })}
          data-list-entry={peek || undefined}
          aria-label={collapsed ? label : undefined}
          style={{ '--i': idx } as React.CSSProperties}
          className={({ isActive }) => cn('mx-boot-item', navRow(collapsed, isActive))}
        >
          {({ isActive }) => (
            <>
              {isActive && <ActiveMark className={activeMark(collapsed)} collapsed={collapsed} />}
              <item.icon className={cn('size-[18px] shrink-0', isActive && 'text-primary')} strokeWidth={isActive ? 2 : 1.7} />
              {!collapsed && <span className="flex-1 truncate">{label}</span>}
              {item.to === '/' && <HomeNavExtra collapsed={collapsed} />}
              {item.to === '/team' && <TeamNavExtra collapsed={collapsed} />}
              {item.to === '/agents' && <AgentsNavExtra collapsed={collapsed} />}
              {showBadge &&
                (collapsed ? (
                  badge.unread ? (
                    <span data-badge onClick={showSessions('unread')} title={(badge.errors ? `${t('sessions.state.error')} - ` : '') + t('sessions.showUnread', { count: badge.unread })} className={cn(FOLDED_DOT, 'cursor-pointer')}>
                      <CountDot tone={badge.errors ? 'error' : 'unread'} />
                    </span>
                  ) : (
                    <span data-badge onClick={showSessions('running')} title={t('sessions.showRunning', { count: badge.running })} className={cn(FOLDED_DOT, 'cursor-pointer')}>
                      <CountDot tone="running" />
                    </span>
                  )
                ) : (
                  <span className="flex items-center gap-1">
                    <span data-badge onClick={showSessions('running')} className="cursor-pointer rounded-full transition-transform empty:hidden hover:scale-110">
                      <CountBadge count={badge.running} tone="running" title={t('sessions.showRunning', { count: badge.running })} />
                    </span>
                    <span data-badge onClick={showSessions('unread')} className="cursor-pointer rounded-full transition-transform empty:hidden hover:scale-110">
                      <CountBadge count={badge.unread} tone={badge.errors ? 'error' : 'unread'} title={(badge.errors ? `${t('sessions.state.error')} - ` : '') + t('sessions.showUnread', { count: badge.unread })} />
                    </span>
                  </span>
                ))}
            </>
          )}
        </NavLink>
      </Tooltip>
    )
  }
  // Dragging saves the order of the pages in `sidebar_order` (the extension pages keep theirs, in their folder).
  const drag = useDragOrder(
    pages.map((p) => p.to),
    (order) => saveSettings.mutate({ sidebar_order: order, ...(settings?.apps_layout?.length ? { apps_layout: reslot(settings.apps_layout, order) } : {}) }),
    'nav',
  )
  // rows hidden above or below in a short window: the list fades on that edge, so it shows it scrolls
  const navScroll = React.useRef<HTMLDivElement>(null)
  const more = useScrollEdges(navScroll)
  const block = (cls?: string) => cn('grid gap-0.5 px-3 py-2', collapsed && 'px-2.5', cls)
  const pinLabel = pinned ? t('shell.collapse') : t('shell.pin')

  return (
    <div className={drawer ? 'flex min-h-0 min-w-0 flex-1' : 'mx-boot-side relative z-30 flex shrink-0'}>
      <div ref={slot} className={drawer ? 'flex min-h-0 min-w-0 flex-1' : 'relative flex shrink-0'} style={drawer ? undefined : { width: barW }}>
        <aside
          data-testid="sidebar"
          data-unfold={pinned ? 'pinned' : 'folded'}
          data-side-expanded={collapsed ? 'false' : 'true'}
          className={cn('mx-side relative flex min-h-0 w-full flex-col overflow-x-clip overflow-y-auto overscroll-contain [scrollbar-width:none] mx-frame pt-[var(--safe-top)] pl-[var(--safe-left)]', drawer && 'pt-0 pl-0')}
          aria-label={t('shell.navigation')}
        >
          <KeepTooltipShape.Provider value>
            {/* First row: the logo (a link to the dashboard), and the pin button when pinned or wide enough. */}
            <div className="flex shrink-0 items-center gap-1.5 px-3 pt-2">
              <NavLink
                to="/"
                data-side-logo="folded"
                className={cn(
                  'flex h-11 items-center rounded-md px-1.5 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring',
                  collapsed ? 'w-10 flex-none' : 'min-w-0 flex-1',
                )}
                aria-label="Harness Maxxing"
              >
                <Logo collapsed={collapsed} boot />
              </NavLink>
              {!collapsed && !drawer && (
                <Tooltip content={<>{pinLabel} <Kbd className="border-background/20 bg-background/15 text-background">{MOD} \</Kbd></>} side="right">
                  <Button variant="ghost" size="icon-sm" data-testid="sidebar-pin" aria-pressed={pinned} className="size-8 shrink-0 text-muted-foreground" onClick={toggle} aria-label={pinLabel}>
                    <PanelLeftClose strokeWidth={1.7} />
                  </Button>
                </Tooltip>
              )}
            </div>
            {/* Folded: a search icon (Ctrl K); pinned: the search field. The notifications count sits on Home. */}
            <div data-boot-rv className={cn('flex items-center gap-1.5 px-3 pt-2', collapsed && 'px-2.5')}>
              {collapsed && (
                <Tooltip content={<>{t('palette.search')} <Kbd className="border-background/20 bg-background/15 text-background">{MOD} K</Kbd></>} side="right">
                  <button type="button" onClick={drawer ? searchNow : openPalette} data-tour="palette" aria-label={t('palette.open')} className={navRow(true)}>
                    <Search className="size-[18px] shrink-0" strokeWidth={1.7} />
                  </button>
                </Tooltip>
              )}
              {!collapsed && (
                <button
                  type="button"
                  onClick={drawer ? searchNow : openPalette}
                  data-tour="palette"
                  className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-md border bg-fill-1 px-2.5 text-sm text-muted-foreground shadow-xs transition hover:border-ring/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none dark:bg-input/20"
                  aria-label={t('palette.open')}
                >
                  <Search className="size-4 shrink-0" strokeWidth={1.7} />
                  <span className="flex-1 truncate text-left">{t('palette.search')}</span>
                  {!drawer && <Kbd>{MOD} K</Kbd>}
                </button>
              )}
            </div>

            {/* The pages, then the Extensions folder (drag to reorder; one scroll when the window is short). */}
            <div ref={navScroll} data-tour="nav" data-more={more || undefined} className="mx-nav-scroll min-h-[76px] overflow-y-auto overscroll-contain [scrollbar-width:none]">
              <nav aria-label={t('shell.navigation')} className={block()}>
                {drag.order.map((to, idx) => {
                  const page = pages.find((x) => x.to === to)
                  if (!page) return null // switched off in another tab during a drag
                  // a group of the Apps panel: its title above its first page
                  const g = groups.get(to)
                  const head = g && g !== groups.get(drag.order[idx - 1])
                  return (
                    <React.Fragment key={to}>
                      {head && <GroupHead title={g.title} collapsed={collapsed} />}
                      {navItem(page, idx, drag.props(to))}
                    </React.Fragment>
                  )
                })}
                {pins.length > 0 && <ExtFolder pins={pins} collapsed={collapsed} drawer={drawer} idx={pages.length} />}
              </nav>
            </div>

            <div className="flex-1" />

            <div className={block('border-t border-sidebar-border has-[>div:only-child:empty]:hidden')}>
              {/* folded: a 44 px target and a bigger icon, like the rows (UpdateIndicator keeps its own small look) */}
              <div className={cn('empty:hidden', '[&_svg]:[stroke-width:1.7]', collapsed && '[&>*]:h-11 [@media(max-height:820px)]:[&>*]:h-9 [&_svg]:size-[18px] [&>*>span:first-child]:size-5')}>
                <UpdateIndicator collapsed={collapsed} />
              </div>
              {/* unfolded, Settings and Help are icons of the last line (StatusBlock `lead` / `tail`) */}
              {collapsed && <AppsRow collapsed idx={pages.length + 1} />}
              {collapsed && <HelpMenu collapsed />}
              {collapsed && end.map((item) => navItem(item, pages.length + 1))}
              {/* folded: the way to pin the bar (pinned, the button sits beside the logo) */}
              {collapsed && !tablet && (
                <Tooltip content={<>{pinLabel} <Kbd className="border-background/20 bg-background/15 text-background">{MOD} \</Kbd></>} side="right">
                  <button type="button" data-testid="sidebar-pin" aria-label={pinLabel} aria-pressed={false} onClick={toggle} className={navRow(true)}>
                    <PanelLeftOpen className="size-[18px] shrink-0" />
                  </button>
                </Tooltip>
              )}
            </div>

            <StatusBlock
              collapsed={collapsed}
              lead={!collapsed && <AppsButton />}
              tail={
                !collapsed && (
                  <>
                    <HelpMenu collapsed={false} compact />
                    {end.map((item) => (
                  <Tooltip key={item.to} content={t(item.label)} side="top">
                    <NavLink to={item.to} end={item.end} data-tour={navTourId(item)} aria-label={t(item.label)} className={({ isActive }) => iconBtn(isActive)}>
                      <item.icon />
                    </NavLink>
                  </Tooltip>
                    ))}
                  </>
                )
              }
            />
          </KeepTooltipShape.Provider>
        </aside>
        {pinned && !drawer && <ResizeEdge side={slot} min={SIDEBAR_W.min} max={maxW} onWidth={setWidth} />}
      </div>
      {/* the second-level sidebar: the list of the page open (components/shell/PageList.tsx) */}
      {!drawer && <SecondBar left={barW} />}
    </div>
  )
})
