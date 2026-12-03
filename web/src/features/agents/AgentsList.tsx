// The left column of the Agents page (like the contact list of a chat app): every agent (face, name, topic, status dot,
// unread count) grouped by project, its groups first (layout.tsx: order and colour, drag and drop, the "..." menu). On
// top: `nav` (OfficeLink), the state filter chips (with counts, empty ones hidden), Mark all as read while something
// listed is unread, and the ?topic= chip. No search field (Ctrl K finds agents and groups). On a phone it is the whole
// page at /agents (an agent then opens full screen); on a desktop, the page's left column.
import { useFocusProject } from '@/features/desktop/focus'
import * as React from 'react'
import { Link, useLocation, useMatch, useSearchParams } from 'react-router'
import { Bot, CheckCheck, ChevronRight, LayoutGrid, Plus, TriangleAlert, UsersRound, X } from 'lucide-react'
import { ListChips, ListEntry } from '@/components/shell/PageList'
import { useT, type TFn } from '@/i18n'
import { agentRoute, groupRoute, useAgentGroups, useAgents, useMarkAllSeen, useWorkspace } from '@/lib/queries'
import type { Agent, AgentGroup } from '@/lib/types'
import { errorMessage } from '@/lib/api'
import { cn } from '@/lib/utils'
import { rise, useListIntro } from '@/lib/presence'
import { Button, CountBadge, EmptyState, Sensitive, Skeleton, StatusDot, useMask, type DotTone } from '@/components/ui'
import { useCompact } from '@/stores/media'
import { AgentAvatarIcon, OUTFIT } from './Avatar'
import { DropBar, ProjectMenu, useAgentsLayout, useReorder, type AgentsLayoutApi } from './layout'
import { SilentMark, useAgentMenu } from './AgentMenu'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { pcGroup } from '@/features/pcolor'
import { useFold } from '@/pages/sessions/fold'

export type AgentState = 'waiting' | 'unread' | 'running' | 'failed' | 'active' | 'off'
/** Its last run failed and that was not marked as read. */
export const failedUnseen = (a: Agent) => a.last_run?.kind === 'result' && a.last_run.ok === false && !a.failed_seen
/** One state per agent, the most pressing first. */
export function agentState(a: Agent): AgentState {
  if ((a.waiting || 0) > 0) return 'waiting'
  if ((a.thread_unread || 0) > 0) return 'unread'
  if ((a.running_now || 0) > 0) return 'running'
  if (!a.enabled) return 'off'
  if (failedUnseen(a)) return 'failed'
  return 'active'
}

/** The state filter: waiting for you, to read, running, active (failed included), off. */
type StateFilter = 'waiting' | 'unread' | 'running' | 'active' | 'off'
const STATE_GROUPS: { id: StateFilter; tone: DotTone; label: (t: TFn) => string; has: (s: AgentState) => boolean }[] = [
  { id: 'waiting', tone: 'warn', label: (t) => t('agents.side.waiting'), has: (s) => s === 'waiting' },
  { id: 'unread', tone: 'unread', label: (t) => t('agents.side.toRead'), has: (s) => s === 'unread' },
  { id: 'running', tone: 'running', label: (t) => t('agents.side.running'), has: (s) => s === 'running' },
  { id: 'active', tone: 'ok', label: (t) => t('agents.side.active'), has: (s) => s === 'active' || s === 'failed' },
  { id: 'off', tone: 'idle', label: (t) => t('agents.side.off'), has: (s) => s === 'off' },
]

/** Most recent activity first (its last result or skip), then by name. */
const byActivity = (a: Agent, b: Agent) => (b.last_run?.at || b.created || 0) - (a.last_run?.at || a.created || 0) || a.display_name.localeCompare(b.display_name)

/** The way back to the Office (every agent at its desk), whichever agent or run is open: a nav entry of its own, with
 *  New agent (`onNew`) beside it. */
export function OfficeLink({ onNew }: { onNew?: () => void }) {
  const t = useT()
  const touch = useCompact()
  const { pathname } = useLocation()
  const office = !touch && /^\/agents(\/office)?\/?$/.test(pathname)
  // the first entry of the list, like Overview in Infra and Tasks; New agent is the page's button (touch: here too,
  // the drawer hides the page's header)
  return (
    <div className="flex shrink-0 items-center gap-1 px-2 pt-2">
      <ListEntry icon={LayoutGrid} label={t('agents.side.office')} to={touch ? '/agents/office' : '/agents'} active={office} testid="agents-office" />
      {onNew && touch && (
        <Button variant="ghost" size="icon" onClick={onNew} aria-label={t('agents.new')} title={t('agents.new')} data-testid="agent-new-list">
          <Plus />
        </Button>
      )}
    </div>
  )
}

/** `empty`: shown instead of the short "No agent yet" when there is no agent at all; `nav`: entries above the filter. */
export function AgentsList({ empty, nav, query = '', className }: { empty?: React.ReactNode; nav?: React.ReactNode; query?: string; className?: string }) {
  const t = useT()
  const mask = useMask()
  const { data, isLoading, error, refetch } = useAgents()
  const { data: ws } = useWorkspace()
  const { data: allGroups } = useAgentGroups()
  const [params, setParams] = useSearchParams()
  const [filter, setFilter] = React.useState<StateFilter | null>(null)
  // ?topic=<project>/<topic>: only the agents of that topic (the link from a topic's menu in Sessions).
  const onAgents = useLocation().pathname.startsWith('/agents')
  const topic = (onAgents && params.get('topic')) || ''
  // a project in focus (the project space of the Windows layout): its agents and its groups only
  const focus = useFocusProject()

  const q = query.trim().toLowerCase()
  // The topic chip narrows first; the state chips count what is left.
  const matching = React.useMemo(() => {
    const all = data?.agents || []
    return all
      .filter((a) => !topic || `${a.project}/${a.topic}` === topic)
      .filter((a) => !focus || a.project === focus)
      .filter((a) => !q || [a.display_name, a.name, a.project, a.topic].some((x) => x?.toLowerCase().includes(q)))
      .sort(byActivity)
  }, [data, topic, focus, q])
  const counts = React.useMemo(() => {
    const c = {} as Record<StateFilter, number>
    for (const g of STATE_GROUPS) c[g.id] = matching.filter((a) => g.has(agentState(a))).length
    return c
  }, [matching])
  const shown = React.useMemo(() => {
    const g = STATE_GROUPS.find((x) => x.id === filter)
    return g ? matching.filter((a) => g.has(agentState(a))) : matching
  }, [matching, filter])

  // The groups follow the same narrowing: the topic (one of their members is in it), then the chips.
  const matchingRooms = React.useMemo(
    () =>
      (allGroups || [])
        .filter((x) => !topic || x.members.some((m) => m.path.startsWith(`projects/${topic.replace('/', '/topics/')}/`)))
        .filter((x) => !focus || x.project === focus)
        .filter((x) => !q || [x.display_name, x.name, x.project].some((y) => y?.toLowerCase().includes(q))),
    [allGroups, topic, focus, q],
  )
  const rooms = React.useMemo(() => {
    const g = filter === null || filter === 'unread' || filter === 'running' ? matchingRooms : []
    return g
      .filter((x) => (filter === 'unread' ? x.unread > 0 : filter === 'running' ? x.busy : true))
      .sort((a, b) => (b.last_at || b.created) - (a.last_at || a.created))
  }, [matchingRooms, filter])
  const markAll = useMarkAllSeen()
  const unread = {
    agents: matching.filter((a) => a.thread_unread || a.alerts || failedUnseen(a)).map((a) => a.path), // failed runs and alerts too
    groups: matchingRooms.filter((g) => g.unread).map((g) => g.path),
  }

  const layout = useAgentsLayout()
  // first visit: the projects and their rows rise in, staggered (as the Sessions tree)
  const intro = useListIntro('agents', !!data)
  let n = 0
  const groups = React.useMemo(() => {
    const byProject = layout.group(shown)
    // A project whose agents are all filtered out still shows its groups (in the layout order, else at the end).
    const extra = [...new Set(rooms.map((r) => r.project))].filter((p) => !byProject.some((x) => x.project === p))
    const rank = (p: string) => (layout.projects.includes(p) ? layout.projects.indexOf(p) : 1e9)
    const all = [...byProject, ...extra.map((p) => ({ project: p, agents: [] as Agent[] }))].sort((a, b) => rank(a.project) - rank(b.project))
    return all.map(({ project: p, agents }) => ({
      id: p,
      label: mask(p, 8),
      emoji: ws?.projects.find((x) => x.name === p)?.emoji || '',
      color: ws?.projects.find((x) => x.name === p)?.color || '',
      agents,
      rooms: rooms.filter((r) => r.project === p),
    }))
  }, [shown, rooms, ws, mask, layout])
  const shownProjects = groups.map((g) => g.id)

  return (
    // Short screen (a phone sideways): the Office entry and the chips scroll away with the list, which
    // would keep about two rows otherwise.
    <div className={cn('flex min-h-0 flex-col [@media(max-height:500px)]:overflow-y-auto', className)} data-testid="agents-list">
      {nav}
      <div className="grid shrink-0 gap-2 px-3 pt-2 pb-1.5">
        <div className="flex min-w-0 items-center gap-1">
          <ListChips<StateFilter | 'all'>
            label={t('agents.side.filter')}
            value={filter ?? 'all'}
            onChange={(k) => setFilter(k === 'all' || k === filter ? null : k)}
            items={[
              { key: 'all', label: t('agents.side.all') },
              ...STATE_GROUPS.filter((g) => counts[g.id] > 0 || filter === g.id).map((g) => ({
                key: g.id,
                label: g.label(t),
                count: counts[g.id],
                dot: <StatusDot tone={g.tone} pulse={g.id === 'waiting' || g.id === 'running'} className="size-1.5 shrink-0" />,
                testid: `agents-filter-${g.id}`,
              })),
            ]}
            className="min-w-0 flex-1"
          />
          {unread.agents.length + unread.groups.length > 0 && (
            <Button variant="ghost" size="icon-sm" className="shrink-0" onClick={() => markAll.mutate(unread)} disabled={markAll.isPending}
              aria-label={t('agents.side.markAllRead')} title={t('agents.side.markAllRead')} data-testid="agents-mark-all-read">
              <CheckCheck />
            </Button>
          )}
        </div>
        {topic && (
          <span className="flex min-w-0 items-center gap-1 self-start rounded-full bg-secondary py-0.5 pr-0.5 pl-2.5 text-xs">
            <span className="truncate">
              {t('agents.side.onlyTopic')} <Sensitive length={8}>{topic.replace('/', ' · ')}</Sensitive>
            </span>
            <button
              type="button"
              onClick={() => setParams((p) => (p.delete('topic'), p), { replace: true })}
              className="relative grid size-5 place-items-center rounded-full text-muted-foreground hover:bg-accent hover:text-foreground before:absolute before:-inset-2.5 before:content-['']"
              aria-label={t('agents.side.allTopics')}
            >
              <X className="size-3" />
            </button>
          </span>
        )}
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3 [@media(max-height:500px)]:flex-none [@media(max-height:500px)]:overflow-visible" role="list">
        {isLoading ? (
          <div className="grid gap-1 px-1">
            {[0, 1, 2, 3].map((i) => (
              <Skeleton key={i} className="h-12 rounded-lg" />
            ))}
          </div>
        ) : error ? (
          <EmptyState
            compact
            tone="error"
            title={t('agents.loadError')}
            description={errorMessage(error)}
            action={
              <Button variant="outline" size="sm" onClick={() => refetch()}>
                {t('common.retry')}
              </Button>
            }
          />
        ) : !groups.length && empty && !data?.agents.length ? (
          empty
        ) : !groups.length ? (
          <EmptyState compact icon={Bot} title={topic || filter || q ? t('agents.side.noMatch') : t('agents.emptyTitle')} />
        ) : (
          groups.map((g, i) => (
            <Group
              key={g.id}
              rise={rise(intro, n++)}
              project={g.id}
              label={g.label}
              index={i}
              layout={layout}
              among={shownProjects}
              color={g.color}
              narrowing={!!(filter || q || topic)}
              unread={g.agents.reduce((n, a) => n + (a.thread_unread || 0), 0) + g.rooms.reduce((n, r) => n + r.unread, 0)}
              head={
                <>
                  {g.emoji && (
                    <span className="shrink-0 text-[14px] leading-none" aria-hidden>
                      {g.emoji}
                    </span>
                  )}
                  <span className="mx-cap truncate">{g.label}</span>
                  <span className="text-xs font-normal tabular-nums opacity-70">{g.agents.length}</span>
                </>
              }
            >
              {g.rooms.map((r) => (
                <GroupRow key={r.path} group={r} rise={rise(intro, n++)} />
              ))}
              {g.agents.map((a, j) => (
                <AgentRow key={a.path} agent={a} index={j} layout={layout} rise={rise(intro, n++)} />
              ))}
            </Group>
          ))
        )}
      </div>
    </div>
  )
}

type Rise = ReturnType<typeof rise>

/** Folded projects of the Agents list (this browser). */
const useAgentsFold = create<{ folded: Record<string, boolean>; toggle: (p: string) => void }>()(
  persist((set) => ({ folded: {}, toggle: (p) => set((s) => ({ folded: { ...s.folded, [p]: !s.folded[p] } })) }), {
    name: 'mx-agents-fold',
    partialize: (s) => ({ folded: s.folded }),
  }),
)

/** A project, built like a project of the sessions tree: a card in the project's color (features/pcolor), its header
 *  (fold chevron, emoji, name and count, "..." menu; dragged to move the project), then its groups and agents. */
function Group({ project, label, color, unread, narrowing, index, layout, among, head, children, rise: r }: { project: string; label: string; color: string; unread: number; narrowing: boolean; index: number; layout: AgentsLayoutApi; among: string[]; head: React.ReactNode; children: React.ReactNode; rise: Rise }) {
  const t = useT()
  const dnd = useReorder({ kind: 'project', id: project, project, index }, (p) => layout.moveProject(p, project))
  // a filter or a search shows every match unfolded
  const folded = useAgentsFold((s) => !!s.folded[project])   // always called: a hook behind `narrowing ||` crashed the page (React #311) when a filter chip changed it
  const open = narrowing || !folded
  const toggle = useAgentsFold((s) => s.toggle)
  const [shown, foldRef] = useFold(open)
  const pc = pcGroup(color)
  return (
    <section
      {...dnd.target}
      {...pc}
      aria-label={label}
      aria-expanded={open}
      className={cn('relative mt-1 first:mt-0', dnd.dragging && 'opacity-50', r.className)}
      style={{ ...r.style, ...pc.style }}
    >
      <DropBar side={dnd.side} />
      <h3
        {...dnd.source}
        data-pc-lvl="p"
        className={cn('group/head relative flex h-8 items-center gap-1 rounded-md pr-1 hover:bg-muted max-md:h-12', dnd.on && 'cursor-grab active:cursor-grabbing')}
        title={dnd.on ? t('agents.layout.dragProject') : undefined}
        data-testid="agents-group"
        data-project={project}
      >
        <button
          type="button"
          onClick={() => !narrowing && toggle(project)}
          aria-expanded={open}
          className="flex min-w-0 flex-1 items-center gap-1.5 self-stretch rounded-md pl-1.5 text-left text-sm font-semibold outline-none focus-visible:ring-2 focus-visible:ring-ring max-md:gap-2 max-md:text-[15px]"
          data-testid="agents-group-fold"
        >
          <ChevronRight className={cn('size-3.5 shrink-0 text-muted-foreground transition-transform duration-150', open && 'rotate-90')} />
          {!pc.style && <span aria-hidden className="size-2 shrink-0 rounded-full" style={{ backgroundColor: OUTFIT[layout.colorOf(project)] }} data-testid="agents-project-dot" />}
          {head}
          {!open && unread > 0 && <CountBadge count={unread} className="ml-auto" />}
        </button>
        <ProjectMenu project={project} layout={layout} among={among} className="opacity-0 group-hover/head:opacity-100 focus-visible:opacity-100 data-[state=open]:opacity-100 max-md:opacity-100 pointer-coarse:opacity-100" />
      </h3>
      {shown && (
        <div ref={foldRef} className="pl-1">
          {children}
        </div>
      )}
    </section>
  )
}

const DOT: Record<AgentState, { tone: DotTone; pulse?: boolean }> = {
  waiting: { tone: 'warn', pulse: true }, unread: { tone: 'unread' }, running: { tone: 'running', pulse: true },
  failed: { tone: 'error' }, active: { tone: 'ok' }, off: { tone: 'idle' },
}
/** A row of the list (a group or an agent), its link keeping the list's ?topic= on the Agents page. */
const ROW = 'relative flex min-h-12 items-center gap-2.5 rounded-lg px-2 py-1.5 outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring max-md:min-h-14'
const useRowTo = (pathname: string) => {
  const location = useLocation()
  return { pathname, search: location.pathname.startsWith('/agents') ? location.search : '' }
}

/** A group of the project: its emoji, its name, its members' faces (stacked), "X is writing…" while one speaks. */
function GroupRow({ group: g, rise: r }: { group: AgentGroup; rise: Rise }) {
  const t = useT()
  const to = groupRoute(g)
  const link = useRowTo(to)
  const active = !!useMatch({ path: to })
  const speaker = g.members.find((m) => m.path === g.speaking)
  const unread = g.unread > 0
  return (
    <Link
      role="listitem"
      to={link}
      aria-current={active ? 'page' : undefined}
      className={cn(ROW, active && 'bg-accent hover:bg-accent', r.className)}
      style={r.style}
      data-testid="groups-row"
      data-path={g.path}
    >
      <span className="relative shrink-0">
        <GroupFace group={g} size={32} />
        {g.busy && (
          <span className="absolute -right-0.5 -bottom-0.5 grid size-3 place-items-center rounded-full bg-background">
            <StatusDot tone="running" pulse className="size-2" label={t('groups.busy')} />
          </span>
        )}
      </span>
      <span className="grid min-w-0 flex-1">
        <span className={cn('truncate text-sm max-md:text-[15px]', unread ? 'font-semibold' : 'font-medium')}>
          <Sensitive length={8}>{g.display_name}</Sensitive>
        </span>
        {speaker ? (
          <span className="truncate text-xs text-primary">{t('groups.writing', { name: speaker.display_name })}</span>
        ) : (
          <span className="flex min-w-0 items-center gap-1.5 text-xs text-muted-foreground">
            <MemberStack members={g.members} />
            <span className="truncate">{t('groups.members', { count: g.members.length })}</span>
          </span>
        )}
      </span>
      <span className="flex shrink-0 items-center gap-1 empty:hidden">
        <CountBadge count={g.unread} title={t('groups.unread')} />
      </span>
    </Link>
  )
}

/** The face of a group: its emoji on a tile (the size of an agent's face), else its members' initial look. */
export function GroupFace({ group: g, size = 32 }: { group: Pick<AgentGroup, 'emoji' | 'display_name'>; size?: number }) {
  return (
    <span className="grid shrink-0 place-items-center rounded-lg bg-muted" style={{ width: size, height: size, fontSize: Math.round(size * 0.55) }} aria-hidden>
      {g.emoji || <UsersRound className="size-1/2 text-muted-foreground" />}
    </span>
  )
}

/** The faces of the members, overlapping (4 at most, then nothing: the count says the rest). */
function MemberStack({ members, size = 16 }: { members: AgentGroup['members']; size?: number }) {
  return (
    <span className="flex shrink-0 -space-x-1" aria-hidden>
      {members.slice(0, 4).map((m) => (
        <span key={m.path} className={cn('rounded-[5px] bg-background ring-1 ring-background', (m.paused || !m.exists) && 'opacity-50')}>
          <AgentAvatarIcon avatar={m.avatar} size={size} />
        </span>
      ))}
    </span>
  )
}

function AgentRow({ agent: a, index, layout, rise: r }: { agent: Agent; index: number; layout: AgentsLayoutApi; rise: Rise }) {
  const t = useT()
  const dnd = useReorder({ kind: 'agent', id: a.path, project: a.project, index }, (path) => layout.moveAgent(path, a))
  const to = agentRoute(a)
  const link = useRowTo(to)
  // The open agent (its conversation or one of its runs) is highlighted.
  const active = !!useMatch({ path: `${to}/*` })
  const state = agentState(a)
  const dot = DOT[state]
  const unread = a.thread_unread || 0
  const ctx = useAgentMenu(a)
  return (
    <Link
      role="listitem"
      to={link}
      aria-current={active ? 'page' : undefined}
      {...dnd.props}
      {...ctx.props}
      className={cn(ROW, active && 'bg-accent hover:bg-accent', dnd.dragging && 'opacity-50', r.className)}
      style={r.style}
      data-testid="agents-row"
      data-rail-agent
      data-state={state}
      data-path={a.path}
    >
      <DropBar side={dnd.side} />
      <span className={cn('relative shrink-0', state === 'off' && 'opacity-60')}>
        <AgentAvatarIcon avatar={a.avatar} size={32} mood={state === 'off' ? 'sleep' : 'idle'} />
        <span className="absolute -right-0.5 -bottom-0.5 grid size-3 place-items-center rounded-full bg-background">
          <StatusDot tone={dot.tone} pulse={dot.pulse} className="size-2" label={t(`agents.side.state.${state}` as 'agents.side.state.active')} />
        </span>
      </span>
      <span className="grid min-w-0 flex-1">
        <span className="flex min-w-0 items-center gap-1">
          <span className={cn('truncate text-sm max-md:text-[15px]', unread > 0 || state === 'waiting' ? 'font-semibold' : 'font-medium', state === 'off' && 'text-muted-foreground')}>
            <Sensitive length={8}>{a.display_name}</Sensitive>
          </span>
          <SilentMark agent={a} />
        </span>
        <span className="mx-cap truncate text-xs text-muted-foreground">
          <Sensitive length={10}>{a.topic}</Sensitive>
        </span>
      </span>
      <span className="flex shrink-0 items-center gap-1 empty:hidden">
        {!!a.alerts && (
          <span className="inline-flex h-5 items-center gap-0.5 rounded-full bg-destructive/12 px-1.5 text-[11px] font-semibold text-destructive tabular-nums"
            title={t('agents.list.alerts', { count: a.alerts })} aria-label={t('agents.list.alerts', { count: a.alerts })} data-testid="agents-row-alerts">
            <TriangleAlert className="size-3" strokeWidth={2.5} />
            {a.alerts}
          </span>
        )}
        <CountBadge count={unread} title={t('agents.list.unread', { count: unread })} />
      </span>
      {ctx.menu}
    </Link>
  )
}
