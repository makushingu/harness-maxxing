// Feature page "Infra" (/infra, Settings -> Features -> infra_page): every site, database, bucket, domain and server -
// this server, the other servers read over SSH, Cloudflare, Hostinger - with its status, its links and where it lives.
// Read-only, except connecting / renaming the other servers (ServerConnect); other changes go through the chat ("Ask Claude"). The tab and the open resource are in the URL
// (?tab=sites&id=<resource id>), so a notification or a chat block can point to one.
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { AlertTriangle, Cloud, Eye, EyeOff, HelpCircle, LayoutGrid, Mail, Network, RefreshCw, Server, ServerCog, Settings2 } from 'lucide-react'
import { useInfra, useInfraRefresh, useSettings, useWorkspace } from '@/lib/queries'
import type { InfraKind, InfraResource, InfraView } from '@/lib/types'
import { errorMessage } from '@/lib/api'
import { fmtRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import { tDyn, useLang, useT } from '@/i18n'
import { Button, Dialog, DialogContent, DialogTitle, EmptyState, Select, Sensitive, Skeleton, useMask } from '@/components/ui'
import { Page } from '@/components/shell/Page'
import { PageList, type ListSearch } from '@/components/shell/PageList'
import { KIND_ICON, rememberServers, subtitle } from './shared'
import { PlaceIcon, PlaceName, PlaceTag, ResourceRow, TypeView, placeCounts } from './TypeView'
import { placeInfo, placeOf } from './places'
import { AddDomain, AddServer, ConnectVps } from './ServerConnect'
import { HowItWorks, ServerCard, SourcesPanel } from './Overview'
import { MailInfra } from './MailInfra'
import { ResourceDetail, useDetailHead } from './ResourceDetail'

type Tab = 'overview' | 'problems' | 'sites' | 'databases' | 'buckets' | 'docker' | 'domains' | 'servers' | 'mail'
type KindTab = Exclude<Tab, 'overview' | 'problems' | 'mail'>
const TAB_KINDS: Record<KindTab, InfraKind[]> = {
  sites: ['site', 'worker', 'pages'],
  databases: ['database'],
  buckets: ['bucket'],
  docker: ['app'],
  domains: ['domain'],
  servers: ['server'],
}
const TABS = Object.keys(TAB_KINDS) as KindTab[]
const tabOf = (k: InfraKind): KindTab => TABS.find((t) => TAB_KINDS[t].includes(k)) || 'sites'
const ORDER: Record<string, number> = { down: 0, warn: 1, unknown: 2, ok: 3 }

const TYPE_ICON: Record<'sites' | 'databases' | 'buckets' | 'docker' | 'domains', React.ComponentType<{ className?: string }>> = {
  sites: KIND_ICON.site,
  databases: KIND_ICON.database,
  buckets: KIND_ICON.bucket,
  docker: KIND_ICON.app,
  domains: KIND_ICON.domain,
}
const TYPES = ['sites', 'databases', 'buckets', 'docker', 'domains'] as const
const isProblem = (r: InfraResource) => r.status === 'down' || r.status === 'warn'

/** The page's list (the second-level sidebar; touch: the left drawer): the overview, what to look at,
 *  each type, then the places. */
function InfraNav({ tab, onTab, items, search }: { tab: Tab; onTab: (t: Tab) => void; items: InfraResource[]; search: ListSearch }) {
  const t = useT()
  const problems = items.filter(isProblem)
  const down = problems.filter((r) => r.status === 'down').length
  const servers = items.filter((r) => r.kind === 'server')
  const entries: { id: Tab; icon: React.ComponentType<{ className?: string }>; label: string; n?: number; bad?: number; warn?: number; section?: string }[] = [
    { id: 'overview', icon: LayoutGrid, label: t('infra.tab.overview') },
    { id: 'problems', icon: AlertTriangle, label: t('infra.problems'), bad: down, warn: problems.length - down },
    ...TYPES.map((x) => {
      const list = items.filter((r) => TAB_KINDS[x].includes(r.kind))
      const down = list.filter((r) => r.status === 'down').length
      const warn = list.filter((r) => r.status === 'warn').length
      return { id: x as Tab, icon: TYPE_ICON[x], label: t(`infra.tab.${x}`), n: list.length, bad: down, warn, section: x === 'sites' ? t('infra.nav.what') : undefined }
    }),
    { id: 'mail', icon: Mail, label: t('infra.mail.tab') },
    { id: 'servers', icon: ServerCog, label: t('infra.nav.places'), n: servers.length, bad: servers.filter((r) => r.status === 'down').length, section: t('infra.nav.where') },
  ]
  const pill = (n: number, cls: string) => <span className={cn('rounded-full px-1.5 text-[11px] leading-4 font-semibold tabular-nums', cls)}>{n}</span>
  return (
    <PageList id="infra" label={t('infra.title')} search={search}>
      <nav aria-label={t('infra.title')} className="min-h-0 flex-1 overflow-y-auto p-2" data-testid="infra-nav">
        <ul className="grid gap-0.5">
          {entries.map((e) => (
            <React.Fragment key={e.id}>
              {e.section && <li className="mt-4 mb-1 px-2.5 text-[11px] font-semibold tracking-wider text-muted-foreground/80 uppercase">{e.section}</li>}
              <li>
                <button
                  type="button"
                  onClick={() => onTab(e.id)}
                  aria-current={tab === e.id ? 'page' : undefined}
                  className={cn(
                    'relative flex h-9 w-full flex-col justify-center rounded-md px-2.5 text-sm max-md:text-[15px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground pointer-coarse:h-11',
                    tab === e.id && 'bg-accent font-medium text-foreground hover:bg-accent',
                  )}
                  data-testid={`infra-tab-${e.id}`}
                >
                  <span className="flex w-full items-center gap-2.5">
                    <e.icon className={cn('size-4 shrink-0', tab === e.id && 'text-primary')} />
                    <span className="flex-1 truncate text-left">{e.label}</span>
                    {/* one pill: the problems, red when one is down */}
                    {!!((e.bad || 0) + (e.warn || 0)) && pill((e.bad || 0) + (e.warn || 0), e.bad ? 'bg-destructive/15 text-destructive' : 'bg-warning/15 text-warning')}
                    {e.n != null && <span className="min-w-5 text-right text-xs tabular-nums text-muted-foreground">{e.n}</span>}
                  </span>
                </button>
              </li>
            </React.Fragment>
          ))}
        </ul>
      </nav>
    </PageList>
  )
}

function Problems({ v, items, byId, onOpen, limit }: { v: InfraView; items: InfraResource[]; byId: Map<string, InfraResource>; onOpen: (id: string) => void; limit?: number }) {
  const t = useT()
  const list = items.filter(isProblem).sort((a, b) => ORDER[a.status] - ORDER[b.status] || a.name.localeCompare(b.name))
  if (!list.length) return <p className="rounded-xl border border-dashed px-4 py-3 text-[13px] text-muted-foreground">{t('infra.noProblem')}</p>
  const shown = limit ? list.slice(0, limit) : list
  return (
    <ul className="divide-y overflow-hidden rounded-xl border bg-card">
      {shown.map((r) => (
        <li key={r.id} className="flex items-center gap-3 pr-3">
          <div className="min-w-0 flex-1">
            <ul>
              <ResourceRow r={r} byId={byId} v={v} onOpen={() => onOpen(r.id)} />
            </ul>
          </div>
          <PlaceTag p={placeInfo(placeOf(r, byId), v, t)} className="max-sm:hidden" />
        </li>
      ))}
    </ul>
  )
}

/** Overview: what to look at, then a table of each type by place (your servers, then hosted elsewhere). */
function Overview({ v, items, all, byId, onOpen, onPlace, onTab }: { v: InfraView; items: InfraResource[]; all: InfraResource[]; byId: Map<string, InfraResource>; onOpen: (id: string) => void; onPlace: (tab: Tab, at: string) => void; onTab: (t: Tab) => void }) {
  const t = useT()
  const counts = Object.fromEntries(TYPES.map((x) => [x, new Map(placeCounts(items.filter((r) => TAB_KINDS[x].includes(r.kind)), byId))])) as Record<(typeof TYPES)[number], Map<string, number>>
  const keys = [...new Set(TYPES.flatMap((x) => [...counts[x].keys()]))]
  const cols = placeCounts(items.filter((r) => r.kind !== 'server'), byId).map(([k]) => k).filter((k) => keys.includes(k)).map((k) => placeInfo(k, v, t))
  const own = cols.filter((p) => p.tier === 'own')
  const other = cols.filter((p) => p.tier !== 'own')
  const servers = new Map(items.filter((r) => r.kind === 'server').map((r) => [r.location, r]))
  const nProblems = items.filter(isProblem).length
  const mask = useMask()
  const grid = { gridTemplateColumns: `8.5rem repeat(${cols.length}, minmax(6.5rem, 1fr)) 4rem` }
  const meterOf = (k: string) => {
    const d = servers.get(k)?.details
    if (!d?.mem_total) return null
    const mem = Math.round(100 - (100 * d.mem_available) / d.mem_total)
    const disk = d.disk_total ? Math.round(100 - (100 * d.disk_free) / d.disk_total) : null
    return (
      <span className="grid text-[11px] leading-tight whitespace-nowrap text-muted-foreground">
        <span className={cn(mem >= 80 ? 'text-destructive' : mem >= 65 && 'text-warning')}>{t('infra.place.mem', { n: mem })}</span>
        {disk != null && <span className={cn(disk >= 80 ? 'text-destructive' : disk >= 65 && 'text-warning')}>{t('infra.place.disk', { n: disk })}</span>}
      </span>
    )
  }
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-5">
      <section className="grid grid-cols-[minmax(0,1fr)] gap-2">
        <div className="flex items-center gap-2">
          <h2 className="text-sm font-semibold">{t('infra.problems')}</h2>
          {nProblems > 4 && (
            <button type="button" onClick={() => onTab('problems')} className="ml-auto text-xs text-muted-foreground hover:text-foreground pointer-coarse:min-h-10">
              {t('infra.place.seeAll', { count: nProblems })}
            </button>
          )}
        </div>
        <Problems v={v} items={items} byId={byId} onOpen={onOpen} limit={4} />
      </section>
      <section className="grid grid-cols-[minmax(0,1fr)] gap-2">
        <h2 className="text-sm font-semibold">{t('infra.place.matrixTitle')}</h2>
        <div className="overflow-x-auto rounded-xl border bg-card" data-testid="infra-matrix">
          <div className="min-w-fit text-[13px]">
            <div className="grid text-[11px] font-semibold tracking-wider uppercase" style={grid}>
              <span />
              {own.length > 0 && (
                <span className="flex items-center justify-center gap-1.5 py-2 text-muted-foreground" style={{ gridColumn: `span ${own.length}` }}>
                  <Server className="size-3" /> {t('infra.place.own')}
                </span>
              )}
              {other.length > 0 && (
                <span className="flex items-center justify-center gap-1.5 border-l border-dashed py-2 text-muted-foreground" style={{ gridColumn: `span ${other.length}` }}>
                  <Cloud className="size-3" /> {t('infra.place.hosted')}
                </span>
              )}
              <span />
            </div>
            <div className="grid" style={grid}>
              <span />
              {cols.map((p, i) => (
                <div key={p.key} className={cn('flex flex-col items-center gap-1 px-1.5 pt-2.5 pb-2 text-center', p.tier !== 'own' && i === own.length && 'border-l border-dashed')}>
                  <PlaceIcon p={p} />
                  <span className="max-w-full truncate text-xs font-semibold">
                    <PlaceName p={p} />
                  </span>
                  {p.tier === 'own' ? meterOf(p.key) : <span className="text-[11px] text-muted-foreground">{p.tier === 'none' ? t('infra.place.noneShort') : (v.sources as Record<string, { connected?: boolean } | undefined>)[p.key]?.connected ? t('infra.place.apiShort') : t('infra.place.notRead')}</span>}
                </div>
              ))}
              <span className="flex items-end justify-center pb-2 text-xs text-muted-foreground">{t('infra.place.total')}</span>
            </div>
            {TYPES.map((x) => {
              const Icon = TYPE_ICON[x]
              const total = [...counts[x].values()].reduce((a, n) => a + n, 0)
              return (
                <div key={x} className="grid border-t" style={grid}>
                  <button type="button" onClick={() => onTab(x)} className="flex items-center gap-2 px-3.5 text-left font-medium hover:text-primary">
                    <Icon className="size-3.5 text-muted-foreground" /> {t(`infra.tab.${x}`)}
                  </button>
                  {cols.map((p, i) => {
                    const n = counts[x].get(p.key)
                    return (
                      <span key={p.key} className={cn('flex min-h-12 items-center justify-center', p.tier !== 'own' && i === own.length && 'border-l border-dashed')}>
                        {n ? (
                          <button
                            type="button"
                            onClick={() => onPlace(x, p.key)}
                            className="min-w-11 rounded-lg px-2.5 py-1 text-base pointer-coarse:min-h-10 font-semibold tabular-nums transition-colors hover:bg-accent"
                            title={`${t(`infra.tab.${x}`)} · ${p.sensitive ? mask(p.label) : p.label}`}
                          >
                            {n}
                          </button>
                        ) : (
                          <span className="text-muted-foreground/50">·</span>
                        )}
                      </span>
                    )
                  })}
                  <button type="button" onClick={() => onTab(x)} className="flex items-center justify-center font-semibold text-muted-foreground tabular-nums hover:text-foreground">
                    {total}
                  </button>
                </div>
              )
            })}
          </div>
        </div>
      </section>
      <SourcesPanel v={v} all={all} onServers={() => onTab('servers')} />
    </div>
  )
}

export default function InfraPage() {
  const t = useT()
  const lang = useLang()
  const mask = useMask()
  const { data: settings } = useSettings()
  const on = !!settings?.infra_page
  const { data: v, isLoading, error } = useInfra(on)
  const refresh = useInfraRefresh()
  const { data: ws } = useWorkspace()
  const [params, setParams] = useSearchParams()
  const openId = params.get('id')
  const asked = params.get('tab') as Tab | null
  const tab: Tab = (asked && ([...TABS, 'overview', 'problems', 'mail'] as string[]).includes(asked) ? asked : null) || (openId ? tabOf((v?.resources.find((r) => r.id === openId)?.kind || 'site') as InfraKind) : 'overview')
  const [q, setQ] = React.useState('')
  const [project, setProject] = React.useState('_all')
  const [showHidden, setShowHidden] = React.useState(false)
  const set = (next: { tab?: Tab; id?: string | null; at?: string | null }) => {
    const p = new URLSearchParams(params)
    if (next.tab) p.set('tab', next.tab)
    if (next.at === null) p.delete('at')
    else if (next.at) p.set('at', next.at)
    if (next.id === null) p.delete('id')
    else if (next.id) p.set('id', next.id)
    setParams(p)
  }
  const autoStarted = React.useRef(false)
  React.useEffect(() => {
    if (on && v && !v.generated_at && !v.refreshing && !autoStarted.current) {
      autoStarted.current = true
      refresh.mutate()
    }
  }, [on, v, refresh])

  rememberServers(v?.servers)
  const [help, setHelp] = React.useState(false)
  const all = v?.resources || []
  const byId = React.useMemo(() => new Map(all.map((r) => [r.id, r])), [all])
  const projects = [...new Set([...(ws?.projects || []).map((p) => p.name), ...all.map((r) => r.project).filter(Boolean)])].sort() as string[]
  const needle = q.trim().toLowerCase()
  const visible = all.filter(
    (r) =>
      (showHidden || (!r.hidden && !r.details.system)) &&
      (project === '_all' || r.project === project) &&
      (!needle || `${r.name} ${r.urls.join(' ')} ${r.location} ${r.project || ''} ${r.note} ${subtitle(r, t)}`.toLowerCase().includes(needle)),
  )
  const open = openId ? byId.get(openId) : undefined
  const kindTab = (TABS as string[]).includes(tab) ? (tab as KindTab) : null
  const tabItems = kindTab ? visible.filter((r) => TAB_KINDS[kindTab].includes(r.kind)) : []

  // the page's title is the entry picked in the list (its name is in the list's head), like every page with a list
  const heading = tab === 'servers' ? t('infra.nav.places') : tab === 'problems' ? t('infra.problems') : tab === 'mail' ? t('infra.mail.tab') : t(`infra.tab.${tab}`)
  const detail = useDetailHead(open, v, () => set({ id: null }), t('infra.backTo', { name: heading }))

  if (settings && !on)
    return (
      <Page title={t('infra.title')} description={t('infra.desc')}>
        <EmptyState
          icon={Network}
          title={t('infra.off')}
          description={t('infra.offDesc')}
          action={
            <Button asChild>
              <Link to="/settings/features">
                <Settings2 /> {t('infra.turnOn')}
              </Link>
            </Button>
          }
        />
      </Page>
    )

  return (
    <Page
      title={detail ? detail.title : kindTab && v ? `${heading} · ${tabItems.length}` : heading}
      sensitiveTitle={detail?.sensitiveTitle}
      leading={detail?.leading}
      description={detail ? detail.description : v?.generated_at ? <span title={v.took_ms ? `${(v.took_ms / 1000).toFixed(1)} s` : ''}>{t('infra.updated', { when: fmtRelative(v.generated_at, lang) })} · {t('infra.every', { count: v.refresh_min || 15 })}</span> : t('infra.desc')}
      width="wide"
      actions={
        detail ? (
          detail.actions
        ) : (
        <>
          {tab !== 'mail' && (
            <>
              <Select
                value={project}
                onValueChange={setProject}
                options={[{ value: '_all', label: t('infra.allProjects') }, ...projects.map((p) => ({ value: p, label: mask(p) }))]}
                className="h-8 w-auto min-w-32 max-sm:hidden"
                aria-label={t('infra.project')}
              />
              <Button variant="ghost" size="icon-sm" onClick={() => setShowHidden((x) => !x)} aria-pressed={showHidden} aria-label={t('infra.showHidden')} title={t('infra.showHidden')}>
                {showHidden ? <Eye /> : <EyeOff />}
              </Button>
            </>
          )}
          <Button variant="ghost" size="icon-sm" onClick={() => setHelp(true)} aria-label={t('infra.how.title')} title={t('infra.how.title')} data-testid="infra-help">
            <HelpCircle />
          </Button>
          <Button variant="ghost" size="icon-sm" loading={refresh.isPending || !!v?.refreshing} onClick={() => refresh.mutate()} aria-label={v?.refreshing ? t('infra.refreshing') : t('infra.refresh')} title={v?.refreshing ? t('infra.refreshing') : t('infra.refresh')} data-testid="infra-refresh">
            <RefreshCw />
          </Button>
          {tab === 'domains' ? <AddDomain /> : <AddServer />}
        </>
        )
      }
    >
      {isLoading ? (
        <div className="grid gap-2">
          {[0, 1, 2, 3].map((i) => (
            <Skeleton key={i} className="h-16 rounded-xl" />
          ))}
        </div>
      ) : error ? (
        <p className="text-sm text-destructive">{errorMessage(error)}</p>
      ) : v && !v.generated_at ? (
        <EmptyState icon={Network} title={t('infra.firstRun')} description={t('infra.firstRunDesc')} />
      ) : v ? (
        <div className="flex min-w-0 flex-col gap-3">
          <InfraNav tab={tab} onTab={(x) => set({ tab: x, id: null, at: null })} items={visible} search={{ value: q, onChange: setQ, placeholder: t('infra.search') }} />
          <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] content-start gap-4">
            {v.error && (
              <p className="flex items-center gap-2 text-[13px] text-destructive">
                <AlertTriangle className="size-4" /> <Sensitive length={20}>{v.error}</Sensitive>
              </p>
            )}
            {open ? (
              <ResourceDetail key={open.id} r={open} v={v} byId={byId} onOpen={(id) => set({ id, tab: tabOf(byId.get(id)!.kind) })} projects={projects} />
            ) : tab === 'overview' ? (
              <Overview v={v} items={visible} all={all} byId={byId} onOpen={(id) => set({ id })} onPlace={(x, at) => set({ tab: x, at })} onTab={(x) => set({ tab: x, at: null })} />
            ) : tab === 'mail' ? (
              <MailInfra />
            ) : tab === 'problems' ? (
              <Problems v={v} items={visible} byId={byId} onOpen={(id) => set({ id })} />
            ) : !tabItems.length ? (
              <EmptyState
                icon={KIND_ICON[TAB_KINDS[tab as KindTab][0]]}
                title={t('infra.empty')}
                description={tDyn(t, `infra.emptyHint.${tab}`, '')}
                action={tab === 'domains' ? <AddDomain /> : undefined}
                compact
              />
            ) : tab === 'servers' ? (
              <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
                <ul className="grid grid-cols-[minmax(0,1fr)] gap-3 lg:grid-cols-2">
                  {tabItems
                    .slice()
                    .sort((a, b) => Number(!!b.details.this) - Number(!!a.details.this) || Number(!!a.details.not_connected) - Number(!!b.details.not_connected) || a.name.localeCompare(b.name))
                    .map((r) => (
                      <ServerCard key={r.id} r={r} all={all} onOpen={() => set({ id: r.id })} onConnect={r.details.not_connected ? <ConnectVps r={r} compact /> : undefined} />
                    ))}
                </ul>
                <SourcesPanel v={v} all={all} onServers={() => set({ tab: 'servers' })} />
              </div>
            ) : (
              <TypeView
                items={tabItems}
                v={v}
                byId={byId}
                at={params.get('at')}
                onAt={(at) => set({ at })}
                onOpen={(id) => set({ id })}
              />
            )}
          </div>
        </div>
      ) : null}
      {/* the help of the page, on demand only (it no longer shows by itself): how Infra works + the note of the tab open */}
      <Dialog open={help} onOpenChange={setHelp}>
        <DialogContent className="md:max-w-3xl">
          <DialogTitle>{t('infra.how.title')}</DialogTitle>
          <HowItWorks extra={tab === 'servers' ? t('infra.srv.tabHint') : tab === 'domains' ? t('infra.dom.tabHint') : tab === 'overview' ? t('infra.place.matrixHint') : undefined} />
        </DialogContent>
      </Dialog>
    </Page>
  )
}
