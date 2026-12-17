// The mail server (/mail/server): mailboxes on the user's own domain, hosted on this machine. Not installed: one form
// (the domain), and why this machine cannot host it when it cannot. Installed, five sections (?tab=): My mail server
// (does mail arrive, does it leave), Domains (and their DNS), Mailboxes (each with the settings of a mail
// app), Aliases & forwards, Settings (queue, certificate, a readable log). Server: server/maxxing/api/mailserver.py.
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  ArrowDownLeft, ArrowLeft, ArrowUpRight, AtSign, Ban, ChevronDown, Clock, Eye, Globe, Inbox, KeyRound, Mail, MoreHorizontal, Plus,
  RefreshCw, Server, Settings2, Trash2, TriangleAlert,
} from 'lucide-react'
import {
  Badge, Button, CopyButton, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, EmptyState, FormField, Input,
  Skeleton, Spinner, confirm,
} from '@/components/ui'
import { toast } from '@/components/ui/toast'
import { PageHeader } from '@/components/shell/Page'
import { api, errorMessage, seg } from '@/lib/api'
import { fmtDate, fmtRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import { BoxForm, DomainRecords, Dot, K, useBoxes, useCheck, useStatus, type Box, type Domain, type Shown, type Status } from './parts'

type Alias = { source: string; targets: string[] }
type Section = 'server' | 'domains' | 'boxes' | 'aliases' | 'settings'
const SECTIONS: Section[] = ['server', 'domains', 'boxes', 'aliases', 'settings']
type MailEvent = { at: string; kind: 'received' | 'sent' | 'waiting' | 'failed' | 'refused'; from: string; to: string; detail: string }

/** What is wrong with receiving, the worst first: the services, no public address, a port nobody answers on. */
function receivingProblem(s: Status): 'down' | 'private' | 'ports' | null {
  if (Object.values(s.services).some((up) => !up)) return 'down'
  if (s.receiving.public === false) return 'private'
  if (s.receiving.ports && Object.values(s.receiving.ports).some((up) => !up)) return 'ports'
  return null
}

const sendingProblem = (s: Status) => s.sending.mode === 'blocked' || (s.sending.mode === 'direct' && s.sending.ptr?.ok === false)

export default function MailServerPage() {
  const t = useT()
  const st = useStatus()
  const s = st.data
  const [params, setParams] = useSearchParams()
  const tab = params.get('tab') as Section
  const section: Section = SECTIONS.includes(tab) ? tab : 'server'
  const setSection = (id: Section) => setParams(id === 'server' ? {} : { tab: id }, { replace: true })
  const down = s?.installed ? Object.entries(s.services).filter(([, up]) => !up).map(([k]) => k) : []
  const header = (
    <PageHeader
      leading={<Button variant="ghost" size="icon" asChild aria-label={t('mail.srv.back')}><Link to="/mail"><ArrowLeft /></Link></Button>}
      title={t('mail.srv.title')}
      description={s?.installed ? s.host : t('mail.srv.desc')}
      actions={s?.installed && (down.length ? <Badge variant="destructive">{t('mail.srv.down', { list: down.join(', ') })}</Badge> : <Badge variant="secondary">{t('mail.srv.running')}</Badge>)}
    />
  )
  const shell = (body: React.ReactNode) => <div className="flex min-h-0 flex-1 flex-col">{header}{body}</div>
  if (st.isLoading) return shell(<div className="mx-fade grid gap-2 p-6"><Skeleton className="h-8 w-1/3" /><Skeleton className="h-48" /></div>)
  if (st.error || !s) return shell(<EmptyState tone="error" title={t('mail.srv.error')} description={errorMessage(st.error)} action={<Button variant="outline" onClick={() => st.refetch()}>{t('common.retry')}</Button>} />)
  if (!s.installed) return shell(<div className="min-h-0 flex-1 overflow-y-auto"><Install reason={s.reason || (s.unsupported ? 'not_debian' : '')} isPublic={s.public !== false} unfinished={!!s.unfinished} /></div>)
  const items: { id: Section; icon: typeof Mail; label: string; alert?: boolean }[] = [
    { id: 'server', icon: Server, label: t('mail.srv.nav.server'), alert: !!receivingProblem(s) || sendingProblem(s) },
    { id: 'domains', icon: Globe, label: t('mail.srv.nav.domains'), alert: s.domains.some((d) => d.ok === false) },
    { id: 'boxes', icon: Inbox, label: t('mail.srv.nav.boxes') },
    { id: 'aliases', icon: AtSign, label: t('mail.srv.nav.aliases') },
    { id: 'settings', icon: Settings2, label: t('mail.srv.nav.settings') },
  ]
  return shell(
    <div className="flex min-h-0 flex-1 max-md:flex-col">
      <nav className="flex shrink-0 gap-1 overflow-x-auto border-b p-2 md:w-56 md:flex-col md:border-r md:border-b-0" aria-label={t('mail.srv.title')}>
        {items.map((i) => (
          <button
            key={i.id}
            type="button"
            onClick={() => setSection(i.id)}
            aria-current={section === i.id || undefined}
            className={cn(
              'flex h-9 shrink-0 items-center gap-2.5 rounded-md px-2.5 text-left text-[13px] transition-colors',
              section === i.id ? 'bg-accent font-medium text-accent-foreground' : 'text-muted-foreground hover:bg-muted hover:text-foreground',
            )}
            data-testid={`mailsrv-nav-${i.id}`}
          >
            <i.icon className="size-4 shrink-0" /> <span className="flex-1 whitespace-nowrap">{i.label}</span>
            {i.alert && <span className="size-1.5 shrink-0 rounded-full bg-amber-500" title={t('mail.srv.dot.bad')} />}
          </button>
        ))}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 md:p-6">
        {/* a new tab: its blocks rise in one after the other */}
        <div key={section} className="mx-rise-kids mx-auto grid max-w-3xl grid-cols-[minmax(0,1fr)] gap-6">
          {section === 'server' && <Overview s={s} go={setSection} />}
          {section === 'domains' && <Domains s={s} />}
          {section === 'boxes' && <Boxes s={s} />}
          {section === 'aliases' && <Aliases domain={s.domains[0]?.name || 'example.com'} />}
          {section === 'settings' && <SettingsSection s={s} />}
        </div>
      </div>
    </div>,
  )
}

/** Not installed yet: one form, the domain; or why this machine cannot host a mail server. */
function Install({ reason, isPublic, unfinished }: { reason: string; isPublic: boolean; unfinished: boolean }) {
  const t = useT()
  const qc = useQueryClient()
  const [domain, setDomain] = React.useState('')
  const m = useMutation({
    mutationFn: () => api.post<Status>('/api/mailserver/install', { domain: domain.trim() }),
    onSuccess: (s) => qc.setQueryData(K, s),
    onError: (e) => toast.error(errorMessage(e)),
  })
  const d = domain.trim().toLowerCase()
  return (
    <div className="mx-rise-kids mx-auto grid w-full max-w-xl gap-6 p-4 md:p-10">
      <div className="grid gap-2">
        <span className="flex size-10 items-center justify-center rounded-xl bg-primary/10 text-primary"><Server className="size-5" /></span>
        <h2 className="text-xl font-semibold tracking-tight">{t('mail.srv.install.title')}</h2>
        <p className="text-sm text-muted-foreground">{t('mail.srv.install.desc')}</p>
      </div>
      {reason ? (
        <Notice tone="bad" testid="mailsrv-unsupported" title={t('mail.srv.install.cannot')} why={t(reason === 'not_root' ? 'mail.srv.install.notRoot' : 'mail.srv.install.unsupported')}>
          <p className="text-[13px] text-muted-foreground">{t('mail.srv.install.instead')} <Link to="/mail" className="text-primary hover:underline">{t('mail.srv.connect')}</Link></p>
        </Notice>
      ) : (
        <>
          {!isPublic && <Notice testid="mailsrv-private" title={t('mail.srv.recv.private')} why={t('mail.srv.recv.privateWhy')} />}
          <form className="grid gap-4 rounded-lg border bg-card p-5" onSubmit={(e) => { e.preventDefault(); if (d) m.mutate() }}>
            <FormField label={t('mail.srv.install.domain')} hint={t('mail.srv.install.domainHint', { host: `mail.${d || 'example.com'}` })}>
              <Input value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="example.com" autoFocus disabled={m.isPending} data-testid="mailsrv-domain" />
            </FormField>
            <div className="flex flex-wrap items-center gap-3">
              <Button type="submit" variant={isPublic ? 'default' : 'outline'} disabled={!d || m.isPending} data-testid="mailsrv-install">
                {m.isPending ? <Spinner /> : <Server />} {m.isPending ? t('mail.srv.install.running') : t(isPublic ? 'mail.srv.install.go' : 'mail.srv.install.anyway')}
              </Button>
              {!m.isPending && <span className="text-xs text-muted-foreground">{t(unfinished ? 'mail.srv.install.unfinished' : 'mail.srv.install.what')}</span>}
            </div>
          </form>
        </>
      )}
    </div>
  )
}

function Head({ title, desc, action }: { title: string; desc?: string; action?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-3">
      <div className="grid gap-1">
        <h2 className="text-base font-semibold tracking-tight">{title}</h2>
        {desc && <p className="text-sm text-muted-foreground">{desc}</p>}
      </div>
      {action}
    </div>
  )
}

function Card({ children, className }: { children: React.ReactNode; className?: string }) {
  return <div className={cn('rounded-lg border bg-card', className)}>{children}</div>
}

/** Something that needs the user: what, why in one sentence, and the way to do it. */
function Notice({ title, why, tone = 'warn', children, testid }: { title: string; why: string; tone?: 'warn' | 'bad' | 'info'; children?: React.ReactNode; testid: string }) {
  return (
    <section className={cn('grid grid-cols-[minmax(0,1fr)] gap-3 rounded-lg border p-4', tone === 'bad' ? 'border-destructive/40 bg-destructive/5' : tone === 'info' ? 'bg-card' : 'border-amber-500/40 bg-amber-500/5')} data-testid={testid}>
      <div className="grid gap-1">
        <h3 className="font-medium">{title}</h3>
        <p className="text-[13px] text-muted-foreground">{why}</p>
      </div>
      {children}
    </section>
  )
}

/** The headline of a card: a dot, what is true, one sentence under it. */
function State({ ok, title, desc, action }: { ok: boolean | null; title: string; desc: React.ReactNode; action?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-3">
      <span className="flex min-w-0 flex-1 items-baseline gap-2.5">
        <Dot ok={ok} />
        <span className="min-w-0">
          <span className="block font-medium">{title}</span>
          <span className="block text-[13px] text-muted-foreground">{desc}</span>
        </span>
      </span>
      {action}
    </div>
  )
}

// ---- my mail server: does mail arrive, does it leave -----------------------------------------------------------------

function Overview({ s, go }: { s: Status; go: (id: Section) => void }) {
  const t = useT()
  const lang = useLang()
  const check = useCheck()
  const checked = s.sending.checked || s.receiving.checked
  return (
    <>
      <Head title={t('mail.srv.nav.server')} desc={t('mail.srv.over.desc', { host: s.host })}
        action={(
          <span className="flex items-center gap-2.5">
            {checked && !check.isPending && <span className="text-xs text-muted-foreground">{t('mail.srv.checked', { when: fmtRelative(checked, lang) })}</span>}
            <Button variant="outline" size="sm" onClick={() => check.mutate()} disabled={check.isPending} data-testid="mailsrv-check-all">{check.isPending ? <Spinner /> : <RefreshCw />} {t('mail.srv.over.check')}</Button>
          </span>
        )} />
      <div className="grid grid-cols-[minmax(0,1fr)] gap-4 lg:grid-cols-2">
        <Receiving s={s} />
        <Sending s={s} />
      </div>
      <Advice s={s} go={go} />
    </>
  )
}

/** One of the two summaries: a title, the headline, the facts under it. */
function Summary({ title, testid, children }: { title: string; testid: string; children: React.ReactNode }) {
  return (
    <section className="grid grid-cols-[minmax(0,1fr)] content-start gap-2" data-testid={testid}>
      <h3 className="text-sm font-semibold">{title}</h3>
      <Card className="grid content-start gap-3 p-3.5 text-sm">{children}</Card>
    </section>
  )
}

function Facts({ rows }: { rows: [string, React.ReactNode][] }) {
  return (
    <dl className="grid gap-x-4 gap-y-1.5 border-t pt-3 text-[13px] sm:grid-cols-[8.5rem_minmax(0,1fr)]">
      {rows.map(([k, v]) => <React.Fragment key={k}><dt className="text-muted-foreground">{k}</dt><dd className="min-w-0">{v}</dd></React.Fragment>)}
    </dl>
  )
}

function Receiving({ s }: { s: Status }) {
  const t = useT()
  const lang = useLang()
  const r = s.receiving
  const problem = receivingProblem(s)
  const down = Object.entries(s.services).filter(([, up]) => !up).map(([k]) => k)
  const closed = Object.entries(r.ports || {}).filter(([, up]) => !up).map(([p]) => p)
  const last = r.last && Date.parse(r.last.at) / 1000
  const head = problem === 'down' ? { title: t('mail.srv.todo.down', { list: down.join(', ') }), desc: t('mail.srv.recv.downDesc') }
    : problem === 'private' ? { title: t('mail.srv.recv.private'), desc: t('mail.srv.recv.privateDesc') }
    : problem === 'ports' ? { title: t('mail.srv.recv.closed', { list: closed.join(', ') }), desc: t('mail.srv.recv.closedDesc') }
    : last ? { title: t('mail.srv.recv.ok'), desc: t('mail.srv.recv.last', { from: r.last!.from, when: fmtRelative(last, lang) }) }
    : r.checked ? { title: t('mail.srv.recv.ready'), desc: t('mail.srv.recv.none') }
    : { title: t('mail.srv.notChecked'), desc: t('mail.srv.over.press') }
  return (
    <Summary title={t('mail.srv.recv.title')} testid="mailsrv-receiving">
      <State ok={problem ? false : last ? true : null} title={head.title} desc={head.desc} />
      <Facts rows={[
        [t('mail.srv.recv.address'), <span className="font-mono">{s.ip || t('mail.srv.recv.noAddress')}</span>],
        [t('mail.srv.recv.ports'), (
          <span className="grid gap-1">
            {(['25', '587', '993'] as const).map((p) => (
              <span key={p} className="flex items-baseline gap-1.5"><Dot ok={r.ports ? !!r.ports[p] : null} /> <span className="font-mono">{p}</span> <span className="text-muted-foreground">{t(`mail.srv.recv.port${p}`)}</span></span>
            ))}
          </span>
        )],
        [t('mail.srv.nav.domains'), <span className="grid gap-1">{s.domains.map((d) => <span key={d.name} className="flex min-w-0 items-baseline gap-1.5"><Dot ok={d.ok} /> <span className="truncate">{d.name}</span></span>)}</span>],
      ]} />
    </Summary>
  )
}

function Sending({ s }: { s: Status }) {
  const t = useT()
  const { mode, ptr, outbound25 } = s.sending
  const head = mode === 'blocked' ? { ok: false, title: t('mail.srv.send.blocked'), desc: t('mail.srv.send.blockedDesc') }
    : ptr?.ok === false ? { ok: false, title: t('mail.srv.send.direct'), desc: t('mail.srv.send.ptrMissing') }
    // the reverse DNS could not be read (ptr.ok null): not said to be set
    : outbound25 && ptr?.ok === true ? { ok: true, title: t('mail.srv.send.direct'), desc: t('mail.srv.send.directOk') }
    : { ok: null, title: t('mail.srv.notChecked'), desc: t('mail.srv.over.press') }
  return (
    <Summary title={t('mail.srv.send.title')} testid="mailsrv-sending">
      <State ok={head.ok} title={head.title} desc={head.desc} />
      <Facts rows={[
        [t('mail.srv.send.port25'), <span className="flex items-baseline gap-1.5"><Dot ok={outbound25} /> {outbound25 == null ? t('mail.srv.notChecked') : t(outbound25 ? 'mail.srv.send.open' : 'mail.srv.send.closed')}</span>],
        [t('mail.srv.send.ptr'), <span className="flex min-w-0 items-baseline gap-1.5"><Dot ok={ptr ? ptr.ok : null} /> <span className="min-w-0 break-all">{!ptr || ptr.ok === null ? t('mail.srv.notChecked') : ptr.ok ? s.host : ptr.found || t('mail.srv.send.ptrUnset')}</span></span>],
        [t('mail.srv.queue.title'), t('mail.srv.send.queue', { count: s.queue })],
      ]} />
    </Summary>
  )
}

/** Under the two summaries: what to do, the most blocking first. Nothing to do is said too. */
function Advice({ s, go }: { s: Status; go: (id: Section) => void }) {
  const t = useT()
  const check = useCheck()
  const r = s.receiving
  const problem = receivingProblem(s)
  const { mode, ptr } = s.sending
  const pending = s.domains.filter((d) => d.ok !== true)
  const qc = useQueryClient()
  const refresh = useMutation({
    mutationFn: () => api.post<Status>('/api/mailserver/refresh'),
    onSuccess: (n) => qc.setQueryData(K, n),
    onError: (e) => toast.error(errorMessage(e)),
  })
  const test = <Button variant="outline" size="sm" onClick={() => check.mutate()} disabled={check.isPending} data-testid="mailsrv-check-sending">{check.isPending ? <Spinner /> : <RefreshCw />} {t('mail.srv.send.test')}</Button>
  const items: React.ReactNode[] = []
  if (s.needs_refresh) {
    items.push(
      <Notice key="refresh" testid="mailsrv-todo-refresh" title={t('mail.srv.reco.refresh')} why={t('mail.srv.reco.refreshWhy')}>
        <div><Button size="sm" variant="outline" onClick={() => refresh.mutate()} disabled={refresh.isPending} data-testid="mailsrv-refresh">{refresh.isPending ? <Spinner /> : <RefreshCw />} {t('mail.srv.reco.refreshGo')}</Button></div>
      </Notice>,
    )
  }
  if (problem === 'down') items.push(<Notice key="down" tone="bad" testid="mailsrv-todo-down" title={t('mail.srv.reco.down')} why={t('mail.srv.todo.downWhy')}><div><Button size="sm" variant="outline" onClick={() => go('settings')}>{t('mail.srv.recv.openLog')}</Button></div></Notice>)
  if (problem === 'private') items.push(<Notice key="private" tone="bad" testid="mailsrv-private" title={t('mail.srv.reco.private')} why={t('mail.srv.recv.privateWhy')} />)
  if (problem === 'ports') items.push(<Notice key="ports" tone="bad" testid="mailsrv-ports" title={t('mail.srv.reco.ports')} why={t('mail.srv.recv.closedWhy')}><div><Button size="sm" variant="outline" onClick={() => go('settings')}>{t('mail.srv.recv.openLog')}</Button></div></Notice>)
  for (const d of pending) {
    items.push(
      <Notice key={d.name} testid="mailsrv-todo-dns" title={t('mail.srv.reco.dns', { domain: d.name })} why={t(d.ok === null ? 'mail.srv.reco.dnsUnknown' : 'mail.srv.reco.dnsWhy', { domain: d.name })}>
        <div><Button size="sm" variant="outline" onClick={() => go('domains')} data-testid="mailsrv-go-domains">{t('mail.srv.recv.connectDomain')}</Button></div>
      </Notice>,
    )
  }
  if (mode === 'blocked') {
    items.push(
      <Notice key="send" testid="mailsrv-todo-send" title={t('mail.srv.todo.blocked')} why={t('mail.srv.todo.blockedWhy')}>
        <div className="grid content-start gap-2.5 rounded-lg border bg-card p-3.5" data-testid="mailsrv-ask-host">
          <p className="text-sm font-medium">{t('mail.srv.send.askTitle')}</p>
          <p className="text-[13px] text-muted-foreground">{t('mail.srv.send.askDesc')}</p>
          <div>{test}</div>
        </div>
      </Notice>,
    )
  }
  if (mode === 'direct' && ptr?.ok === false) items.push(<Notice key="ptr" testid="mailsrv-todo-ptr" title={t('mail.srv.todo.ptr')} why={t('mail.srv.todo.ptrWhy', { ip: s.ip || '?', host: s.host })}><div>{test}</div></Notice>)
  if (!problem && r.checked && !r.last) items.push(<Notice key="try" tone="info" testid="mailsrv-todo-try" title={t('mail.srv.reco.try')} why={`${t('mail.srv.recv.try')} ${t('mail.srv.recv.firewall')}`} />)
  return (
    <section className="grid grid-cols-[minmax(0,1fr)] gap-3" data-testid="mailsrv-advice">
      <h3 className="text-sm font-semibold">{t('mail.srv.reco.title')}</h3>
      {items.length ? items : <p className="rounded-lg border border-dashed p-4 text-center text-[13px] text-muted-foreground" data-testid="mailsrv-advice-none">{t('mail.srv.reco.none')}</p>}
    </section>
  )
}

// ---- mailboxes: each one opens on the settings of a mail app --------------------------------------------------------

function Boxes({ s }: { s: Status }) {
  const t = useT()
  const boxes = useBoxes()
  const [adding, setAdding] = React.useState(false)
  const [open, setOpen] = React.useState<string | null>(null)
  const [shown, setShown] = React.useState<Shown | null>(null)      // the password just made or asked for
  const domains = s.domains.map((d) => d.name)
  const created = (c: Shown) => { setShown(c); setOpen(c.address) }
  return (
    <>
      <Head title={t('mail.srv.nav.boxes')} desc={t('mail.srv.box.desc')} action={!adding && <Button onClick={() => setAdding(true)} data-testid="mailsrv-box-new"><Plus /> {t('mail.srv.box.new')}</Button>} />
      {adding && <BoxForm domains={domains} onShown={created} onCancel={() => setAdding(false)} />}
      {boxes.isLoading ? <Skeleton className="h-24" /> : boxes.error && !boxes.data ? (
        <EmptyState tone="error" title={t('mail.srv.error')} description={errorMessage(boxes.error)} action={<Button variant="outline" onClick={() => boxes.refetch()}>{t('common.retry')}</Button>} />
      ) : !boxes.data?.length ? (
        !adding && <EmptyState icon={Inbox} title={t('mail.srv.box.none')} description={t('mail.srv.box.noneDesc')} action={<Button onClick={() => setAdding(true)}><Plus /> {t('mail.srv.box.new')}</Button>} />
      ) : (
        <Card className="divide-y">
          {boxes.data.map((b: Box) => {
            const isOpen = open === b.address
            return (
              <div key={b.address} data-testid="mailsrv-box">
                <button type="button" onClick={() => setOpen(isOpen ? null : b.address)} aria-expanded={isOpen} className="flex w-full items-center gap-3 px-3 py-2.5 text-left">
                  <span className="flex size-8 shrink-0 items-center justify-center rounded-full bg-muted text-xs font-semibold uppercase">{(b.name || b.address)[0]}</span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">{b.address}</span>
                    <span className="block truncate text-xs text-muted-foreground">{[b.name, t('mail.srv.box.used', { mb: b.used_mb })].filter(Boolean).join(' · ')}</span>
                  </span>
                  <span className="hidden text-xs text-muted-foreground sm:block">{t('mail.srv.conn.title')}</span>
                  <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-200', isOpen && 'rotate-180')} />
                </button>
                {isOpen && <div className="mx-unfold"><BoxSettings address={b.address} host={s.host} password={shown?.address === b.address ? shown.password : ''} onPassword={(password) => setShown({ address: b.address, password })} onGone={() => setOpen(null)} /></div>}
              </div>
            )
          })}
        </Card>
      )}
    </>
  )
}

/** What a mail app asks for, for this mailbox: user name, password, the two servers. And its two actions. */
function BoxSettings({ address, host, password, onPassword, onGone }: { address: string; host: string; password: string; onPassword: (p: string) => void; onGone: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const url = `/api/mailserver/mailboxes/${seg(address)}`
  const del = useMutation({
    mutationFn: () => api.del(url, { query: { purge: true } }),
    onSuccess: () => { onGone(); qc.invalidateQueries({ queryKey: K }); qc.invalidateQueries({ queryKey: ['mail'] }) },
    onError: (e) => toast.error(errorMessage(e)),
  })
  const reveal = async () => {
    try { onPassword((await api.get<{ password: string }>(`${url}/password`)).password) } catch (e) { toast.error(errorMessage(e)) }
  }
  const reset = async () => {
    if (!(await confirm({ title: t('mail.srv.box.resetQ', { address }), description: t('mail.srv.box.resetDesc'), confirmText: t('mail.srv.box.reset') }))) return
    try { onPassword((await api.post<{ password: string }>(`${url}/password`, {})).password) } catch (e) { toast.error(errorMessage(e)) }
  }
  const remove = async () => {
    if (await confirm({ title: t('mail.srv.box.removeQ', { address }), description: t('mail.srv.box.removeDesc'), destructive: true, confirmText: t('common.delete'), typeToConfirm: address })) del.mutate()
  }
  const value = (v: string, testid?: string) => (
    <span className="flex min-w-0 items-center gap-1"><code className="min-w-0 truncate rounded bg-muted px-1.5 py-0.5 font-mono text-xs" data-testid={testid}>{v}</code><CopyButton text={v} className="size-6 shrink-0" /></span>
  )
  return (
    <div className="grid gap-3 border-t bg-sunken px-3 py-3.5 text-[13px]" data-testid="mailsrv-box-settings" data-capture-private>
      <p className="text-muted-foreground">{t('mail.srv.conn.desc')}</p>
      <dl className="grid items-center gap-x-4 gap-y-2 sm:grid-cols-[9rem_minmax(0,1fr)]">
        <dt className="text-muted-foreground">{t('mail.srv.conn.user')}</dt>
        <dd>{value(address)}</dd>
        <dt className="text-muted-foreground">{t('mail.srv.box.password')}</dt>
        <dd>{password ? value(password, 'mailsrv-pw') : <Button variant="outline" size="sm" onClick={reveal} data-testid="mailsrv-pw-show"><Eye /> {t('mail.srv.box.showPw')}</Button>}</dd>
        <dt className="text-muted-foreground">{t('mail.srv.conn.imap')}</dt>
        <dd className="flex flex-wrap items-center gap-x-2">{value(host)}<span className="text-muted-foreground">{t('mail.srv.conn.port', { port: 993 })} · SSL/TLS</span></dd>
        <dt className="text-muted-foreground">{t('mail.srv.conn.smtp')}</dt>
        <dd className="flex flex-wrap items-center gap-x-2">{value(host)}<span className="text-muted-foreground">{t('mail.srv.conn.port', { port: 587 })} · STARTTLS</span></dd>
      </dl>
      <div className="flex flex-wrap items-center gap-2 border-t pt-3">
        <Button variant="outline" size="sm" onClick={reset}><KeyRound /> {t('mail.srv.box.reset')}</Button>
        <Button variant="ghost" size="sm" className="text-destructive hover:text-destructive" onClick={remove} disabled={del.isPending} data-testid="mailsrv-box-delete"><Trash2 /> {t('common.delete')}</Button>
      </div>
    </div>
  )
}

/** The aliases that only lead to `gone` (directly or down a chain): the server removes them with it. */
function dependents(aliases: Alias[], gone: string): string[] {
  const base = (a: string) => a.replace(/\+[^@]*@/, '@')
  const removed = new Set([gone])
  for (let changed = true; changed; ) {
    changed = false
    for (const a of aliases) {
      if (removed.has(a.source) || !a.targets.length) continue
      if (a.targets.every((x) => removed.has(x) || removed.has(base(x)))) {
        removed.add(a.source)
        changed = true
      }
    }
  }
  removed.delete(gone)
  return [...removed]
}

function Aliases({ domain }: { domain: string }) {
  const t = useT()
  const qc = useQueryClient()
  const AK = [...K, 'aliases']
  const list = useQuery({ queryKey: AK, queryFn: () => api.get<Alias[]>('/api/mailserver/aliases') })
  const [src, setSrc] = React.useState('')
  const [to, setTo] = React.useState('')
  const save = useMutation({
    mutationFn: () => api.post('/api/mailserver/aliases', { source: src.trim(), targets: to.split(/[\s,;]+/).filter(Boolean) }),
    onSuccess: () => { setSrc(''); setTo(''); qc.invalidateQueries({ queryKey: AK }) },
    onError: (e) => toast.error(errorMessage(e)),
  })
  const del = useMutation({
    mutationFn: (s: string) => api.del(`/api/mailserver/aliases/${seg(s)}`),
    onSuccess: () => qc.invalidateQueries({ queryKey: AK }),
    onError: (e) => toast.error(errorMessage(e)),
  })
  // the server replaces the targets of an address that already has some: said first
  const add = async () => {
    const norm = src.trim().toLowerCase()
    const old = list.data?.find((a) => a.source === norm)
    if (old && !(await confirm({ title: t('mail.srv.alias.replaceQ', { source: old.source }), description: t('mail.srv.alias.replaceDesc', { targets: old.targets.join(', ') }), confirmText: t('mail.srv.alias.replace') }))) return
    save.mutate()
  }
  // the server also removes the aliases that only led to this one (b@ -> a@ -> it): listed before
  const remove = async (source: string) => {
    const chain = dependents(list.data || [], source)
    const desc = chain.length ? t('mail.srv.alias.removeChain', { list: chain.join(', ') }) : t('mail.srv.alias.removeDesc')
    if (!(await confirm({ title: t('mail.srv.alias.removeQ', { source }), description: desc, destructive: true, confirmText: t('common.delete') }))) return
    del.mutate(source)
  }
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4">
      <Head title={t('mail.srv.nav.aliases')} desc={t('mail.srv.alias.desc', { domain })} />
      {list.isLoading && <Skeleton className="h-16" />}
      {list.error && !list.data && <EmptyState tone="error" title={t('mail.srv.error')} description={errorMessage(list.error)} action={<Button variant="outline" onClick={() => list.refetch()}>{t('common.retry')}</Button>} />}
      {list.data && !list.data.length && <p className="rounded-lg border border-dashed p-4 text-center text-[13px] text-muted-foreground">{t('mail.srv.alias.none')}</p>}
      {!!list.data?.length && (
        <Card className="divide-y">
          {list.data.map((a) => (
            <div key={a.source} className="flex items-center gap-3 px-3 py-2 text-sm" data-testid="mailsrv-alias">
              <AtSign className="size-4 shrink-0 text-muted-foreground" />
              <span className="min-w-0 flex-1 truncate">
                <span className="font-medium">{a.source.startsWith('@') ? t('mail.srv.alias.catchAll', { domain: a.source.slice(1) }) : a.source}</span>
                <span className="text-muted-foreground"> → {a.targets.join(', ')}</span>
              </span>
              <Button variant="ghost" size="icon" onClick={() => void remove(a.source)} aria-label={t('common.delete')}><Trash2 /></Button>
            </div>
          ))}
        </Card>
      )}
      <form className="grid gap-3 rounded-lg border bg-card p-4" onSubmit={(e) => { e.preventDefault(); if (src.trim() && to.trim()) void add() }}>
        <div className="grid gap-3 sm:grid-cols-2">
          <FormField label={t('mail.srv.alias.source')} hint={t('mail.srv.alias.sourceHint', { domain })}><Input value={src} onChange={(e) => setSrc(e.target.value)} placeholder={`contact@${domain}`} data-testid="mailsrv-alias-source" /></FormField>
          <FormField label={t('mail.srv.alias.targets')} hint={t('mail.srv.alias.targetsHint')}><Input value={to} onChange={(e) => setTo(e.target.value)} placeholder={`you@${domain}`} data-testid="mailsrv-alias-targets" /></FormField>
        </div>
        <div><Button type="submit" disabled={!src.trim() || !to.trim() || save.isPending} data-testid="mailsrv-alias-add">{save.isPending ? <Spinner /> : <Plus />} {t('mail.srv.alias.add')}</Button></div>
      </form>
    </div>
  )
}

// ---- domains --------------------------------------------------------------------------------------------------------

function Domains({ s }: { s: Status }) {
  const t = useT()
  const qc = useQueryClient()
  const [adding, setAdding] = React.useState<string | null>(null)
  const [open, setOpen] = React.useState<string | null>(() => s.domains.find((d) => d.ok !== true)?.name || null)
  const add = useMutation({
    mutationFn: (name: string) => api.post<{ name: string }>('/api/mailserver/domains', { name }),
    onSuccess: async (d) => {
      setAdding(null)
      setOpen(d.name)
      await qc.invalidateQueries({ queryKey: K })
    },
    onError: (e) => toast.error(errorMessage(e)),
  })
  const remove = async (name: string) => {
    if (!(await confirm({ title: t('mail.srv.dom.removeQ', { domain: name }), description: t('mail.srv.dom.removeDesc'), destructive: true, confirmText: t('common.delete') }))) return
    try {
      const r = await api.del<{ ok: boolean; dns?: { removed: string[]; errors: string[] } }>(`/api/mailserver/domains/${seg(name)}`)
      await qc.invalidateQueries({ queryKey: K })
      // the domain is gone, but Cloudflare kept some of its records: said, to remove them by hand
      if (r?.dns?.errors?.length) toast.error(t('mail.srv.dom.dnsLeft'), r.dns.errors.join(' · '))
    } catch (e) {
      toast.error(errorMessage(e))
    }
  }
  return (
    <section className="grid grid-cols-[minmax(0,1fr)] gap-3">
      <Head title={t('mail.srv.dom.title')} desc={t('mail.srv.dom.desc')}
        action={adding === null && <Button onClick={() => setAdding('')} data-testid="mailsrv-domain-new"><Plus /> {t('mail.srv.dom.add')}</Button>} />
      {adding !== null && (
        <form className="mx-unfold grid gap-3 rounded-lg border bg-card p-4" onSubmit={(e) => { e.preventDefault(); if (adding.trim()) add.mutate(adding.trim().toLowerCase()) }}>
          <FormField label={t('mail.srv.dom.name')}>
            <Input value={adding} onChange={(e) => setAdding(e.target.value)} placeholder="example.org" autoFocus data-testid="mailsrv-domain-name" />
          </FormField>
          <div className="flex gap-2">
            <Button type="submit" disabled={!adding.trim() || add.isPending} data-testid="mailsrv-domain-add">{add.isPending && <Spinner />} {t('mail.srv.dom.add')}</Button>
            <Button type="button" variant="ghost" onClick={() => setAdding(null)}>{t('common.cancel')}</Button>
          </div>
        </form>
      )}
      {s.domains.map((d: Domain) => {
        const isOpen = open === d.name
        const missing = d.records.filter((r) => r.required && r.ok !== true).length
        return (
          <Card key={d.name} className="grid">
            <div className="flex items-center gap-3 p-3.5" data-testid="mailsrv-domain">
              <button type="button" onClick={() => setOpen(isOpen ? null : d.name)} aria-expanded={isOpen} className="flex min-w-0 flex-1 items-center gap-3 text-left">
                <Globe className="size-4 shrink-0 text-muted-foreground" />
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-medium">{d.name}</span>
                  <span className="block text-xs text-muted-foreground">{t('mail.srv.dom.counts', { count: d.mailboxes })}</span>
                </span>
                <span className={cn('shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium',
                  d.ok === null ? 'bg-muted text-muted-foreground' : d.ok ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400' : 'bg-amber-500/15 text-amber-600 dark:text-amber-400')}>
                  {d.ok === null ? t('mail.srv.notChecked') : d.ok ? t('mail.srv.dom.ok') : t('mail.srv.dom.missing', { count: missing })}
                </span>
                <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform duration-200', isOpen && 'rotate-180')} />
              </button>
              {s.domains.length > 1 && (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon" aria-label={t('mail.srv.dom.actions', { domain: d.name })}><MoreHorizontal /></Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    <DropdownMenuItem destructive disabled={d.mailboxes > 0} onSelect={() => remove(d.name)}><Trash2 /> {d.mailboxes > 0 ? t('mail.srv.dom.removeBusy') : t('common.delete')}</DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
            {isOpen && <div className="mx-unfold border-t p-3.5"><DomainRecords d={d} /></div>}
          </Card>
        )
      })}
    </section>
  )
}

// ---- settings: queue, certificate, software, and a log a person can read ---------------------------------------------

function SettingsSection({ s }: { s: Status }) {
  const t = useT()
  const qc = useQueryClient()
  const flush = useMutation({
    mutationFn: () => api.post('/api/mailserver/queue/flush'),
    onSuccess: () => { toast.success(t('mail.srv.queue.flushed')); qc.invalidateQueries({ queryKey: K }) },
    onError: (e) => toast.error(errorMessage(e)),
  })
  return (
    <>
      <section className="grid grid-cols-[minmax(0,1fr)] gap-3">
        <Head title={t('mail.srv.nav.settings')} desc={t('mail.srv.adv.desc')} />
        <Card className="divide-y">
          <Row title={t('mail.srv.queue.title')} desc={t('mail.srv.queue.desc', { count: s.queue })}
            action={<Button variant="outline" size="sm" onClick={() => flush.mutate()} disabled={!s.queue || flush.isPending}><RefreshCw /> {t('mail.srv.queue.flush')}</Button>} />
          <Row title={t('mail.srv.cert.title')} desc={s.certificate === 'valid' ? t('mail.srv.cert.valid', { host: s.host }) : s.certificate_note ? t('mail.srv.cert.none', { host: s.host }) : t('mail.srv.cert.waiting', { host: s.host })} />
          <Row title={t('mail.srv.adv.software')} desc={`Postfix ${s.versions.postfix || '?'} · Dovecot ${s.versions.dovecot || '?'} · OpenDKIM`} />
        </Card>
      </section>
      <Journal />
    </>
  )
}

const KIND: Record<MailEvent['kind'], { icon: typeof Mail; tone: string }> = {
  received: { icon: ArrowDownLeft, tone: 'text-emerald-600 dark:text-emerald-400' },
  sent: { icon: ArrowUpRight, tone: 'text-primary' },
  waiting: { icon: Clock, tone: 'text-amber-600 dark:text-amber-400' },
  failed: { icon: TriangleAlert, tone: 'text-destructive' },
  refused: { icon: Ban, tone: 'text-muted-foreground' },
}

/** The log, one line per message: what happened to it, from whom, to whom, when, and why when it went wrong. */
function Journal() {
  const t = useT()
  const lang = useLang()
  const [filter, setFilter] = React.useState<MailEvent['kind'] | 'all'>('all')
  const [raw, setRaw] = React.useState(false)
  const q = useQuery({ queryKey: [...K, 'logs'], queryFn: () => api.get<{ logs: string; events: MailEvent[] }>('/api/mailserver/logs', { tail: 2000 }) })
  const events = q.data?.events || []
  const kinds = (Object.keys(KIND) as MailEvent['kind'][]).filter((k) => events.some((e) => e.kind === k))
  const list = filter === 'all' ? events : events.filter((e) => e.kind === filter)
  // a filter whose events are gone after a refresh: its chips stay (with All), never an empty list without a way out
  const chip = (id: MailEvent['kind'] | 'all', label: string) => (
    <button key={id} type="button" role="radio" aria-checked={filter === id} onClick={() => setFilter(id)}
      className={cn('h-7 rounded-full border px-2.5 text-xs transition-colors', filter === id ? 'border-primary bg-primary/10 font-medium text-primary' : 'text-muted-foreground hover:text-foreground')}>
      {label}
    </button>
  )
  return (
    <section className="grid grid-cols-[minmax(0,1fr)] gap-3" data-testid="mailsrv-journal">
      <Head title={t('mail.srv.logs.title')} desc={t('mail.srv.logs.desc')}
        action={<Button variant="outline" size="sm" onClick={() => q.refetch()} disabled={q.isFetching} data-testid="mailsrv-logs">{q.isFetching ? <Spinner /> : <RefreshCw />} {t('mail.srv.logs.refresh')}</Button>} />
      <div className="flex flex-wrap items-center gap-1.5">
        {!raw && (kinds.length > 1 || filter !== 'all') && <span className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={t('mail.srv.logs.title')}>{chip('all', t('mail.srv.logs.all'))}{(filter !== 'all' && !kinds.includes(filter) ? [...kinds, filter] : kinds).map((k) => chip(k, t(`mail.srv.logs.kind.${k}`)))}</span>}
        <button type="button" className="ml-auto text-xs text-muted-foreground hover:text-foreground" onClick={() => setRaw((v) => !v)} aria-pressed={raw} data-testid="mailsrv-logs-raw">{raw ? t('mail.srv.logs.readable') : t('mail.srv.logs.raw')}</button>
      </div>
      {q.isLoading ? <Skeleton className="h-32" /> : q.error ? <p className="text-sm text-destructive">{errorMessage(q.error)}</p> : raw ? (
        <pre className="max-h-[32rem] overflow-auto rounded-lg border bg-sunken p-3 text-[11px] leading-relaxed whitespace-pre-wrap">{q.data?.logs || t('mail.srv.logs.empty')}</pre>
      ) : !list.length ? (
        <p className="rounded-lg border border-dashed p-4 text-center text-[13px] text-muted-foreground">{t('mail.srv.logs.empty')}</p>
      ) : (
        <Card className="max-h-[32rem] divide-y overflow-y-auto">
          {list.map((e, i) => {
            const k = KIND[e.kind]
            return (
              <div key={e.at + e.to + i} className="grid grid-cols-[1rem_minmax(0,1fr)_auto] items-baseline gap-x-2.5 gap-y-0.5 px-3 py-2 text-[13px]" data-testid="mailsrv-event">
                <k.icon className={cn('size-3.5 self-center', k.tone)} />
                <span className="min-w-0 break-words sm:truncate">
                  <span className={cn('font-medium', k.tone)}>{t(`mail.srv.logs.kind.${e.kind}`)}</span>
                  <span className="text-muted-foreground"> · </span>
                  {e.from || t('mail.srv.logs.report')} <span className="text-muted-foreground">→</span> {e.to || '?'}
                </span>
                <time className="text-xs whitespace-nowrap text-muted-foreground" dateTime={e.at}>{fmtDate(Date.parse(e.at) / 1000, lang)}</time>
                {e.detail && <span className="col-start-2 col-end-4 text-xs break-words text-muted-foreground">{e.detail}</span>}
              </div>
            )
          })}
        </Card>
      )}
    </section>
  )
}

function Row({ title, desc, action }: { title: string; desc: string; action?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center gap-3 p-3.5">
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">{title}</p>
        <p className="text-[13px] text-muted-foreground">{desc}</p>
      </div>
      {action}
    </div>
  )
}
