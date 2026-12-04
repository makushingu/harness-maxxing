// The page of one resource of Infra (?id=<resource id>): it takes the place of the list, in the page, with the
// same blocks for every type - Details (addresses and their checks, then the facts of the type), Manage (what can be
// done on it here: a Docker app, a server, a domain), then on the side Linked to, Organize (project, hide, note)
// and Ask Claude. The header holds the name, the status and the links that leave Harness.
import * as React from 'react'
import { Link, useNavigate } from 'react-router'
import { ArrowLeft, ArrowUpRight, FolderGit2, Link2, ListChecks, MessageSquarePlus, Tags, Wrench } from 'lucide-react'
import { useCreateSession, useInfraAnnotate, useWorkspace } from '@/lib/queries'
import type { InfraResource, InfraView } from '@/lib/types'
import { errorMessage } from '@/lib/api'
import { fmtBytes, fmtRelative } from '@/lib/format'
import { tDyn, useLang, useT, type TFn } from '@/i18n'
import { Badge, Button, Card, Input, Select, Sensitive, StatusDot, Switch, Textarea, useMask, usePresentation } from '@/components/ui'
import { KIND_ICON, STATUS_TONE, locationLabel, providerName, statusText } from './shared'
import { PlaceName } from './TypeView'
import { placeInfo } from './places'
import { ConnectVps, RemoveDomain, ServerSettings } from './ServerConnect'
import { AppPanel } from './AppPanel'

function KV({ k, children }: { k: React.ReactNode; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{k}</dt>
      <dd className="min-w-0 break-words">{children}</dd>
    </>
  )
}

function Details({ r, t, lang }: { r: InfraResource; t: TFn; lang: string }) {
  const d = r.details
  const rows: [React.ReactNode, React.ReactNode][] = []
  const add = (k: React.ReactNode, v: React.ReactNode) => v !== undefined && v !== null && v !== '' && rows.push([k, v])
  if (r.kind === 'site') {
    add(t('infra.d.type'), tDyn(t, `infra.siteKind.${d.kind}`, d.kind))
    add(t('infra.d.target'), (d.upstreams || []).join(', ') || d.root || d.redirect)
    for (const s of d.services || [])
      add(
        t('infra.d.service'),
        <span className="font-mono text-xs">
          :{s.port} {s.unit || (s.container ? `docker ${s.container}` : s.process)}
          {s.cwd && <span className="block text-muted-foreground">{s.cwd}</span>}
        </span>,
      )
    if (d.cert?.expires) add(t('infra.d.cert'), t('infra.certLeft', { count: d.cert.days_left, issuer: d.cert.issuer || '' }))
    if (d.dns?.length) add('DNS', d.dns.map((x: { type: string; content: string }) => `${x.type} ${x.content}`).join(', '))
  }
  if (r.kind === 'database' || r.kind === 'bucket') {
    add(t('infra.d.engine'), d.engine)
    add(t('infra.d.size'), d.size != null ? fmtBytes(d.size) : d.bytes != null ? fmtBytes(d.bytes) : null)
    add(t('infra.d.owner'), d.owner)
    add(t('infra.d.container'), d.container)
    add(t('infra.d.port'), d.port)
    add(t('infra.d.path'), d.path && <span className="font-mono text-xs">{d.path}</span>)
    add(t('infra.d.endpoint'), d.s3_endpoint)
    if (d.backup) add(t('infra.d.backup'), d.backup.ok ? fmtRelative(d.backup.at, lang) : <span className="text-destructive">{d.backup.error}</span>)
  }
  if (r.kind === 'domain') {
    add(t('infra.d.registrar'), providerName(d.registrar, t))
    add(t('infra.d.expires'), d.expires ? `${new Date(d.expires * 1000).toLocaleDateString(lang)}${d.auto_renew ? ` · ${t('infra.autoRenew')}` : ''}` : null)
    add('DNS', providerName(d.dns, t))
    add(t('infra.d.ns'), (d.name_servers || []).join(', '))
    add(t('infra.d.hostedBy'), providerName(d.hosted_by, t))
    if (d.unused_zone) add(t('infra.d.unusedZone'), <span className="text-muted-foreground">{t('infra.unusedZone', { name: providerName(d.unused_zone, t) })}</span>)
    if (d.www_hosted_by && d.www_hosted_by !== d.hosted_by) add(<>www.<Sensitive>{r.name}</Sensitive></>, providerName(d.www_hosted_by, t))
    if (d.dns_error) add('DNS', <span className="text-warning">{tDyn(t, `infra.why.${d.dns_error}`, d.dns_error)}</span>)
    if (d.records?.length)
      add(
        t('infra.d.records'),
        <span className="grid gap-0.5 font-mono text-[11px]">
          {d.records.slice(0, 40).map((x: { type: string; name: string; content: string }, i: number) => (
            <span key={i}>
              {x.type} {x.name} → {x.content}
            </span>
          ))}
        </span>,
      )
  }
  if (r.kind === 'server') {
    add(t('infra.d.host'), d.host || d.hostname)
    add('IP', (d.ips || []).join(', '))
    add(t('infra.d.os'), d.os)
    add('CPU', d.cpus)
    add(t('infra.d.memory'), d.mem_total ? `${fmtBytes(d.mem_available)} / ${fmtBytes(d.mem_total)}` : null)
    add(t('infra.d.disk'), d.disk_total ? `${fmtBytes(d.disk_free)} / ${fmtBytes(d.disk_total)}` : null)
    add(t('infra.d.load'), d.load?.join(' '))
    add(t('infra.d.web'), (d.web_servers || []).join(', '))
    if (d.hostinger) add('Hostinger', `${d.hostinger.plan || ''} · ${d.hostinger.state || ''}`)
    if (d.not_connected) add('SSH', <span className="text-warning">{t('infra.notConnected')}</span>)
  }
  if (r.kind === 'app') {
    add(t('infra.d.folder'), d.compose_dir && <span className="font-mono text-xs">{d.compose_dir}</span>)
    for (const c of d.containers || [])
      add(
        c.service || t('infra.d.container'),
        <span className="grid text-xs">
          <span className="font-mono">{c.image}</span>
          <span className="text-muted-foreground">
            {[c.status, c.mem && `RAM ${c.mem}`, c.cpu_pct && `CPU ${c.cpu_pct}`].filter(Boolean).join(' · ')}
          </span>
        </span>,
      )
  }
  if (r.kind === 'worker') add(t('infra.d.routes'), (d.routes || []).join(', '))
  if (r.kind === 'pages') {
    add(t('infra.d.deployed'), d.deployed ? fmtRelative(d.deployed, lang) : null)
    add(t('infra.d.framework'), d.framework)
    add(t('infra.d.team'), d.team)
  }
  if (d.platform && r.kind === 'database') add(t('infra.d.region'), d.region)
  if (!rows.length) return null
  return (
    <dl className="grid grid-cols-[110px_minmax(0,1fr)] gap-x-3 sm:grid-cols-[150px_minmax(0,1fr)] gap-y-1.5 text-[13px]">
      {rows.map(([k, v], i) => (
        <KV key={i} k={k}>
          <Sensitive length={12}>{v}</Sensitive>
        </KV>
      ))}
    </dl>
  )
}

/** One block of the page: a card with a titled head, the same for every type. */
function Block({ icon: Icon, title, children, testid }: { icon: React.ComponentType<{ className?: string }>; title: React.ReactNode; children: React.ReactNode; testid?: string }) {
  return (
    <Card className="min-w-0" data-testid={testid}>
      <h2 className="flex items-center gap-2 border-b px-4 py-2.5 text-[13px] font-medium">
        <Icon className="size-4 text-muted-foreground" /> {title}
      </h2>
      <div className="grid min-w-0 gap-3 p-4">{children}</div>
    </Card>
  )
}

function AskClaude({ r }: { r: InfraResource }) {
  const mask = useMask()
  const t = useT()
  const navigate = useNavigate()
  const { data: ws } = useWorkspace()
  const create = useCreateSession()
  const [q, setQ] = React.useState('')
  const topics = (ws?.projects || []).flatMap((p) => p.topics.map((tp) => ({ project: p.name, path: tp.path, label: `${p.name}/${tp.name}` })))
  const fallback = topics.find((tp) => tp.path.endsWith('/topics/inbox'))?.path || topics[0]?.path || ''
  const [topic, setTopic] = React.useState(() => topics.find((tp) => tp.project === r.project)?.path || fallback)
  React.useEffect(() => {
    if (!topic && fallback) setTopic(topics.find((tp) => tp.project === r.project)?.path || fallback)
  }, [topic, fallback, topics, r.project])
  const send = () => {
    const ctx = [
      `Infra resource \`${r.id}\` (${r.kind} "${r.name}", ${locationLabel(r.location, t)}${r.urls[0] ? `, ${r.urls[0]}` : ''}).`,
      `Status: ${r.status}${r.status_detail ? ` (${r.status_detail})` : ''}. Details: \`maxxing infra list --json\` (skill maxxing-infra).`,
      '',
      q.trim(),
    ].join('\n')
    create.mutate({ path: topic, title: `${r.name}`.slice(0, 60), message: ctx }, { onSuccess: (s) => navigate(`/sessions/${s.id}`) })
  }
  return (
    <>
      <Textarea value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('infra.askPlaceholder')} rows={3} />
      <div className="flex flex-wrap items-center gap-2">
        <Select value={topic || undefined} onValueChange={setTopic} options={topics.map((tp) => ({ value: tp.path, label: mask(tp.label) }))} className="h-8 w-auto max-w-56 text-xs" aria-label={t('infra.askTopic')} />
        <Button size="sm" className="ml-auto" disabled={!q.trim() || !topic} loading={create.isPending} onClick={send}>
          {t('infra.askSend')}
        </Button>
      </div>
      {create.error && <p className="text-xs text-destructive">{errorMessage(create.error)}</p>}
    </>
  )
}

/** The status line under the name: status, place, type. */
function StatusLine({ r, v }: { r: InfraResource; v: InfraView }) {
  const t = useT()
  return (
    <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1">
      <StatusDot tone={STATUS_TONE[r.status]} />
      <span>{statusText(r, t)}</span>
      <span>·</span>
      <PlaceName p={placeInfo(r.location, v, t)} />
      <span>·</span>
      <span>{tDyn(t, `infra.kind.${r.kind}`, r.kind)}</span>
      {r.declared && <Badge variant="muted">{t('infra.declared')}</Badge>}
    </span>
  )
}

/** What the page header shows while a resource is open: back, its name, its status, the links that leave Harness. */
export function useDetailHead(r: InfraResource | undefined, v: InfraView | undefined, back: () => void, backLabel: string) {
  const t = useT()
  const mask = useMask()
  const hide = usePresentation()
  if (!r || !v) return null
  const d = r.details
  const repos = [d.repo, ...(d.services || []).map((s: { repo?: unknown }) => s.repo)].filter(Boolean) as { git: string | null; github: string | null; path?: string }[]
  const dashboard = d.dashboard || d.hostinger_dashboard
  const Icon = KIND_ICON[r.kind]
  return {
    leading: (
      <Button variant="ghost" size="icon-sm" onClick={back} aria-label={backLabel} title={backLabel} className="-ml-1" data-testid="infra-back">
        <ArrowLeft />
      </Button>
    ),
    title: (
      <span className="flex min-w-0 items-center gap-2">
        <Icon className="size-4 shrink-0 text-primary" />
        <span className="truncate">
          <Sensitive length={14}>{r.name}</Sensitive>
        </span>
      </span>
    ),
    sensitiveTitle: hide ? mask(r.name) : r.name,
    description: <StatusLine r={r} v={v} />,
    actions: (
      <>
        {repos.map((rp, i) =>
          rp.git ? (
            <Button key={i} variant="outline" size="sm" asChild className="max-sm:hidden">
              <Link to={`/git?repo=${encodeURIComponent(rp.git)}`}>
                <FolderGit2 /> {mask(rp.github || rp.path?.split('/').pop() || '')}
              </Link>
            </Button>
          ) : null,
        )}
        {dashboard && (
          <Button variant="outline" size="sm" asChild className="max-sm:hidden">
            <a href={dashboard} target="_blank" rel="noopener noreferrer">
              {d.platform ? providerName(d.platform, t) : d.hostinger_dashboard && !d.dashboard ? 'Hostinger' : 'Cloudflare'} <ArrowUpRight />
            </a>
          </Button>
        )}
        {r.urls[0] && !hide && (
          <Button size="sm" asChild data-testid="infra-open-url">
            <a href={r.urls[0]} target="_blank" rel="noopener noreferrer">
              {t('infra.openSite')} <ArrowUpRight />
            </a>
          </Button>
        )}
      </>
    ),
  }
}

/** The body of the page of a resource. */
export function ResourceDetail({ r, v, byId, onOpen, projects }: { r: InfraResource; v: InfraView; byId: Map<string, InfraResource>; onOpen: (id: string) => void; projects: string[] }) {
  const t = useT()
  const hide = usePresentation()
  const mask = useMask()
  const lang = useLang()
  const annotate = useInfraAnnotate()
  const [note, setNote] = React.useState(r.note)
  React.useEffect(() => setNote(r.note), [r.id, r.note])
  const root = React.useRef<HTMLDivElement>(null)
  // another resource opened from "Linked to": back to the top of the page
  React.useEffect(() => {
    let el = root.current?.parentElement
    while (el && !(el.scrollHeight > el.clientHeight && /auto|scroll/.test(getComputedStyle(el).overflowY))) el = el.parentElement
    el?.scrollTo({ top: 0 })
  }, [r.id])
  const d = r.details
  const links = r.links.map((id) => byId.get(id)).filter(Boolean) as InfraResource[]
  const repos = [d.repo, ...(d.services || []).map((s: { repo?: unknown }) => s.repo)].filter((x: { git?: string } | undefined) => x?.git) as { git: string; github: string | null; path?: string }[]
  const dashboard = d.dashboard || d.hostinger_dashboard
  const manage =
    r.kind === 'app' ? (
      <AppPanel r={r} />
    ) : r.kind === 'server' && (d.not_connected || (d.server && r.location !== 'local')) ? (
      <>
        {d.not_connected && <ConnectVps r={r} />}
        {d.server && r.location !== 'local' && <ServerSettings r={r} />}
      </>
    ) : r.kind === 'domain' && d.added ? (
      <RemoveDomain name={r.name} />
    ) : null
  // a plain function (no hooks): null when the type has no facts to show
  const facts = Details({ r, t, lang })
  return (
    <div ref={root} className="grid min-w-0 grid-cols-[minmax(0,1fr)] items-start gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(280px,360px)]" data-testid="infra-detail">
      <p className="text-[13px] text-muted-foreground md:hidden lg:col-span-2">
        <StatusLine r={r} v={v} />
      </p>
      {r.missing && <p className="rounded-lg border border-destructive/40 bg-destructive/10 p-2.5 text-[13px] lg:col-span-2">{t('infra.missingHint')}</p>}
      <div className="grid min-w-0 gap-4">
        <Block icon={ListChecks} title={t('infra.sec.details')}>
          {r.urls.length > 0 && !hide && (
            <ul className="grid gap-1">
              {r.urls.map((u) => {
                const c = (d.checks || []).find((x: { url: string }) => x.url === u)
                return (
                  <li key={u}>
                    <a href={u} target="_blank" rel="noopener noreferrer" className="inline-flex max-w-full items-center gap-1.5 text-sm text-primary hover:underline pointer-coarse:min-h-10">
                      {c && <StatusDot tone={STATUS_TONE[c.status as 'ok']} />}
                      <span className="truncate">{u}</span> <ArrowUpRight className="size-3.5 shrink-0" />
                      {c?.code && (
                        <span className="shrink-0 text-xs text-muted-foreground">
                          {c.code} · {c.ms} ms
                        </span>
                      )}
                    </a>
                  </li>
                )
              })}
            </ul>
          )}
          {facts}
          {/* on a phone the header has no room for these: they come back here */}
          {(repos.length > 0 || dashboard) && (
            <div className="flex flex-wrap gap-2 sm:hidden">
              {repos.map((rp, i) => (
                <Button key={i} variant="outline" size="sm" asChild>
                  <Link to={`/git?repo=${encodeURIComponent(rp.git)}`}>
                    <FolderGit2 /> {mask(rp.github || rp.path?.split('/').pop() || '')}
                  </Link>
                </Button>
              ))}
              {dashboard && (
                <Button variant="outline" size="sm" asChild>
                  <a href={dashboard} target="_blank" rel="noopener noreferrer">
                    {d.platform ? providerName(d.platform, t) : d.hostinger_dashboard && !d.dashboard ? 'Hostinger' : 'Cloudflare'} <ArrowUpRight />
                  </a>
                </Button>
              )}
            </div>
          )}
          {!facts && !(r.urls.length > 0 && !hide) && <p className="text-[13px] text-muted-foreground">{t('infra.sec.nothing')}</p>}
        </Block>
        {manage && (
          <Block icon={Wrench} title={t('infra.sec.manage')} testid="infra-manage">
            {manage}
          </Block>
        )}
      </div>
      <div className="grid min-w-0 gap-4">
        {links.length > 0 && (
          <Block icon={Link2} title={t('infra.linked')}>
            <ul className="-mx-1.5 -my-1 grid gap-0.5">
              {links.map((l) => {
                const LIcon = KIND_ICON[l.kind]
                return (
                  <li key={l.id}>
                    <button type="button" onClick={() => onOpen(l.id)} className="flex w-full items-center gap-2 rounded-md px-1.5 py-1.5 text-left text-[13px] hover:bg-muted pointer-coarse:min-h-10">
                      <StatusDot tone={STATUS_TONE[l.status]} />
                      <LIcon className="size-3.5 shrink-0 text-muted-foreground" />
                      <span className="truncate">
                        <Sensitive length={12}>{l.name}</Sensitive>
                      </span>
                      <span className="ml-auto shrink-0 text-xs text-muted-foreground">
                        <PlaceName p={placeInfo(l.location, v, t)} />
                      </span>
                    </button>
                  </li>
                )
              })}
            </ul>
          </Block>
        )}
        <Block icon={Tags} title={t('infra.sec.organize')}>
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-xs text-muted-foreground">{t('infra.project')}</span>
            <Select
              value={r.project || '_none'}
              onValueChange={(x) => annotate.mutate({ id: r.id, project: x === '_none' ? '' : x })}
              options={[{ value: '_none', label: t('infra.noProject') }, ...projects.map((p) => ({ value: p, label: mask(p) }))]}
              className="h-8 w-auto min-w-36 text-xs pointer-coarse:h-10"
              aria-label={t('infra.project')}
            />
            <label className="ml-auto flex items-center gap-2 text-xs text-muted-foreground">
              {t('infra.hide')}
              <Switch checked={r.hidden} onCheckedChange={(x) => annotate.mutate({ id: r.id, hidden: x })} />
            </label>
          </div>
          <Input
            value={hide ? mask(note) : note}
            readOnly={hide}
            onChange={(e) => setNote(e.target.value)}
            onBlur={() => note !== r.note && annotate.mutate({ id: r.id, note })}
            placeholder={t('infra.notePlaceholder')}
            className="h-8 text-xs"
          />
          <p className="font-mono text-[11px] break-all text-muted-foreground">
            <Sensitive length={20}>{r.id}</Sensitive>
          </p>
        </Block>
        <Block icon={MessageSquarePlus} title={t('infra.ask')}>
          <AskClaude key={r.id} r={r} />
        </Block>
      </div>
    </div>
  )
}
