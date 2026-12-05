// Parts of the mail server page (MailServerPage.tsx): its one query (GET /api/mailserver, no network call behind it:
// the answers of the last checks are kept), a domain's DNS records (publish, copy all, check), the relay form, the new
// mailbox form. Nothing is checked by itself: the buttons ask.
import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Copy, ExternalLink, Plus, RefreshCw, Upload } from 'lucide-react'
import { Button, CopyButton, FormField, Input, SecretInput, Select, Spinner, StatusDot } from '@/components/ui'
import { toast } from '@/components/ui/toast'
import { api, errorMessage, seg } from '@/lib/api'
import { fmtRelative } from '@/lib/format'
import { cn, copyText } from '@/lib/utils'
import { useLang, useT } from '@/i18n'

export type Relay = { host: string; port: number; username: string; password_set: boolean; spf_include: string }
export type DnsRecord = { type: string; name: string; value: string; priority?: number; required: boolean; kind: 'a' | 'mx' | 'spf' | 'dkim' | 'dmarc' | 'srv'; ok: boolean | null; found: string }
export type Domain = { name: string; selector: string; mailboxes: number; aliases: number; cloudflare: boolean; checked: number | null; ok: boolean | null; records: DnsRecord[] }
export type Status = {
  installed: boolean
  unsupported?: string | null
  reason?: 'not_root' | 'not_debian' | null
  public?: boolean
  unfinished?: boolean
  host: string
  ip: string | null
  services: Record<string, boolean>
  certificate: 'valid' | 'temporary'
  certificate_note: string
  versions: Record<string, string>
  sending: { mode: 'direct' | 'relay' | 'blocked'; outbound25: boolean | null; ptr: { ok: boolean | null; found: string } | null; checked: number | null }
  receiving: { public: boolean | null; ports: Record<string, boolean> | null; last: { at: string; from: string } | null; checked: number | null }
  relay: Relay
  queue: number
  domains: Domain[]
}
export type Box = { address: string; domain: string; name: string; used_mb: number; created: number }
export type Shown = { address: string; password: string }

export const K = ['mailserver'] as const
export const BK = ['mailserver', 'boxes'] as const

export function useStatus() {
  return useQuery({ queryKey: K, queryFn: () => api.get<Status>('/api/mailserver'), refetchInterval: 30_000 })
}

export function useBoxes() {
  return useQuery({ queryKey: BK, queryFn: () => api.get<Box[]>('/api/mailserver/mailboxes') })
}

/** Check now (one domain's DNS, or everything with sending): the answer is the new status. */
export function useCheck(domain?: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: () => api.post<Status>('/api/mailserver/checks', undefined, domain ? { query: { domain } } : undefined),
    onSuccess: (s) => qc.setQueryData(K, s),
    onError: (e) => toast.error(errorMessage(e)),
  })
}

export function Dot({ ok }: { ok: boolean | null }) {
  const t = useT()
  return <StatusDot tone={ok === true ? 'ok' : ok === false ? 'error' : 'idle'} label={ok === true ? t('mail.srv.dot.ok') : ok === false ? t('mail.srv.dot.bad') : t('mail.srv.dot.unknown')} />
}

// ---- DNS ----------------------------------------------------------------------------------------------------------

/** The name as DNS providers ask for it: "@" for the domain itself, the part before the domain else. */
function shortName(name: string, domain: string): string {
  const n = name.replace(/\.$/, '')
  return n === domain ? '@' : n.endsWith('.' + domain) ? n.slice(0, -domain.length - 1) : n
}

/** The records as a zone file (BIND format): readable, and imported as is by Cloudflare and most DNS providers. */
function zoneText(d: Domain): string {
  const fq = (n: string) => n.replace(/\.$/, '') + '.'
  const val = (r: DnsRecord) => {
    if (r.type === 'TXT') return (r.value.match(/.{1,250}/g) || ['']).map((c) => `"${c}"`).join(' ')
    if (r.type === 'MX') return `${r.priority ?? 10} ${fq(r.value)}`
    if (r.type === 'SRV') { const p = r.value.split(' '); return [...p.slice(0, -1), fq(p[p.length - 1])].join(' ') }
    return r.value
  }
  const lines = d.records.map((r) => `${fq(r.name)}\t3600\tIN\t${r.type}\t${val(r)}`)
  return [`; DNS records of ${d.name} (mail server)`, ...lines, ''].join('\n')
}

export function DomainRecords({ d }: { d: Domain }) {
  const t = useT()
  const lang = useLang()
  const [copied, setCopied] = React.useState(false)
  const check = useCheck(d.name)
  const publish = useMutation({
    mutationFn: () => api.post<{ done: string[]; updated: string[]; same: string[]; conflicts: { record: string; why: string }[]; message: string }>(`/api/mailserver/domains/${seg(d.name)}/publish`),
    onSuccess: (r) => {
      if (r.conflicts.length) toast.error(t('mail.srv.dns.conflicts', { list: r.conflicts.map((c) => `${c.record}: ${c.why}`).join(' · ') }))
      else if (!r.done.length && !r.updated.length && !r.same.length) toast.error(r.message)
      else toast.success(t('mail.srv.dns.published'))
    },
    onError: (e) => toast.error(errorMessage(e)),
  })
  const copyAll = async () => {
    if (await copyText(zoneText(d))) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    }
  }
  const required = d.records.filter((r) => r.required)
  const optional = d.records.filter((r) => !r.required)
  const [showOptional, setShowOptional] = React.useState(false)
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {d.cloudflare && d.ok !== true && (
          <Button size="sm" onClick={() => publish.mutate()} disabled={publish.isPending} data-testid="mailsrv-publish">
            {publish.isPending ? <Spinner /> : <Upload />} {t('mail.srv.dns.publish')}
          </Button>
        )}
        <Button size="sm" variant="outline" onClick={copyAll} data-testid="mailsrv-copy-all">
          {copied ? <Check /> : <Copy />} {copied ? t('mail.srv.dns.copied') : t('mail.srv.dns.copyAll')}
        </Button>
        <Button size="sm" variant="outline" onClick={() => check.mutate()} disabled={check.isPending} data-testid="mailsrv-check-domain">
          {check.isPending ? <Spinner /> : <RefreshCw />} {t('mail.srv.check')}
        </Button>
        <span className="text-xs text-muted-foreground">
          {check.isPending ? t('mail.srv.dns.checking') : d.checked ? t('mail.srv.checked', { when: fmtRelative(d.checked, lang) }) : t('mail.srv.notChecked')}
        </span>
      </div>
      <RecordTable domain={d.name} rows={required} />
      {optional.length > 0 && (
        <div className="grid gap-2">
          <button type="button" className="flex w-fit items-center gap-1 text-xs text-muted-foreground hover:text-foreground" onClick={() => setShowOptional((v) => !v)} aria-expanded={showOptional}>
            <ChevronDown className={cn('size-3.5 transition-transform', showOptional && 'rotate-180')} /> {t('mail.srv.dns.optional', { count: optional.length })}
          </button>
          {showOptional && <RecordTable domain={d.name} rows={optional} />}
        </div>
      )}
    </div>
  )
}

function RecordTable({ domain, rows }: { domain: string; rows: DnsRecord[] }) {
  const t = useT()
  return (
    <div className="overflow-hidden rounded-lg border bg-card">
      <div className="hidden grid-cols-[1rem_minmax(0,11rem)_3.5rem_minmax(0,9rem)_minmax(0,1fr)] gap-3 border-b bg-sunken px-3 py-1.5 text-[11px] font-medium tracking-wide text-muted-foreground uppercase md:grid">
        <span /><span>{t('mail.srv.dns.colRole')}</span><span>{t('mail.srv.dns.colType')}</span><span>{t('mail.srv.dns.colName')}</span><span>{t('mail.srv.dns.colValue')}</span>
      </div>
      <ul className="divide-y">
        {rows.map((r) => {
          const name = shortName(r.name, domain)
          const type = r.priority != null ? `${r.type} ${r.priority}` : r.type
          return (
            <li key={r.type + r.name + r.value} className="grid grid-cols-[1rem_minmax(0,1fr)] items-center gap-x-3 gap-y-1 px-3 py-2.5 text-[13px] md:grid-cols-[1rem_minmax(0,11rem)_3.5rem_minmax(0,9rem)_minmax(0,1fr)]" data-testid="mailsrv-record">
              <Dot ok={r.ok} />
              <span className="flex items-baseline justify-between gap-2">
                <span className="font-medium">{t(`mail.srv.dns.role.${r.kind}`)}</span>
                <span className="font-mono text-xs text-muted-foreground md:hidden">{type}</span>
              </span>
              <span className="hidden font-mono text-xs text-muted-foreground md:block">{type}</span>
              <span className="col-start-2 flex min-w-0 items-center gap-1 md:col-start-auto">
                <code className="min-w-0 truncate font-mono text-xs" title={r.name}>{name}</code>
                <CopyButton text={name} className="size-6 shrink-0" />
              </span>
              <span className="col-start-2 flex min-w-0 items-center gap-1 md:col-start-auto">
                <code className="min-w-0 flex-1 truncate rounded bg-muted px-1.5 py-0.5 font-mono text-xs" title={r.value}>{r.value}</code>
                <CopyButton text={r.value} className="size-6 shrink-0" />
              </span>
              {r.ok === false && r.found && (
                <span className="col-start-2 text-xs break-words text-destructive md:col-span-4">{t('mail.srv.dns.found', { value: r.found })}</span>
              )}
            </li>
          )
        })}
      </ul>
    </div>
  )
}

// ---- sending: relay -----------------------------------------------------------------------------------------------

type Preset = 'resend' | 'brevo' | 'ses' | 'mailgun' | 'cloudflare' | 'other'
// user: the fixed user name of the service (then only a key is asked). Cloudflare Email Sending listens on 465 only.
export const PRESETS: Record<Preset, { label: string; host: string; port: number; user?: string; spf: string; keyUrl?: string }> = {
  resend: { label: 'Resend', host: 'smtp.resend.com', port: 587, user: 'resend', spf: 'amazonses.com', keyUrl: 'https://resend.com/api-keys' },
  brevo: { label: 'Brevo', host: 'smtp-relay.brevo.com', port: 587, spf: 'spf.brevo.com', keyUrl: 'https://app.brevo.com/settings/keys/smtp' },
  ses: { label: 'Amazon SES', host: 'email-smtp.us-east-1.amazonaws.com', port: 587, spf: 'amazonses.com', keyUrl: 'https://console.aws.amazon.com/ses/home#/smtp' },
  mailgun: { label: 'Mailgun', host: 'smtp.mailgun.org', port: 587, spf: 'mailgun.org', keyUrl: 'https://app.mailgun.com/' },
  cloudflare: { label: 'Cloudflare', host: 'smtp.mx.cloudflare.net', port: 465, user: 'api_token', spf: '', keyUrl: 'https://dash.cloudflare.com/profile/api-tokens' },
  other: { label: '', host: '', port: 587, spf: '' },
}

export function presetOf(r: Relay): Preset {
  return (Object.keys(PRESETS) as Preset[]).find((k) => k !== 'other' && PRESETS[k].host === r.host) || 'other'
}

export const relayName = (r: Relay) => PRESETS[presetOf(r)].label || r.host

/** simple: one service (Resend), one field (its key); "Another relay" opens the choice of services. */
export function RelayForm({ current, domain, simple, onDone }: { current?: Relay; domain: string; simple?: boolean; onDone?: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [all, setAll] = React.useState(!simple)
  const [preset, setPreset] = React.useState<Preset>(current?.host ? presetOf(current) : 'resend')
  const P = PRESETS[preset]
  const [host, setHost] = React.useState(current?.host || P.host)
  const [port, setPort] = React.useState(String(current?.host ? current.port : P.port))
  const [user, setUser] = React.useState(current?.username || P.user || '')
  const [pw, setPw] = React.useState('')
  const [spf, setSpf] = React.useState(current?.host ? current.spf_include : P.spf)
  const pick = (k: Preset) => {
    const n = PRESETS[k]
    setPreset(k); setHost(n.host); setPort(String(n.port)); setUser(n.user || ''); setSpf(n.spf); setPw('')
  }
  const save = useMutation({
    mutationFn: () => api.put<Relay>('/api/mailserver/relay', { host: host.trim(), port: Number(port) || 587, username: user.trim(), password: pw || undefined, spf_include: spf.trim() }),
    onSuccess: () => { setPw(''); toast.success(t('mail.srv.relay.saved')); qc.invalidateQueries({ queryKey: K }); onDone?.() },
    onError: (e) => toast.error(errorMessage(e)),
  })
  const fixedUser = !!P.user
  const needPw = !current?.password_set || preset !== presetOf(current)
  return (
    <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
      {all && (
        <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label={t('mail.srv.relay.service')}>
          {(Object.keys(PRESETS) as Preset[]).map((k) => (
            <button
              key={k}
              type="button"
              role="radio"
              aria-checked={preset === k}
              onClick={() => pick(k)}
              className={cn('h-8 rounded-full border px-3 text-[13px] transition-colors', preset === k ? 'border-primary bg-primary/10 font-medium text-primary' : 'text-muted-foreground hover:text-foreground')}
            >
              {k === 'other' ? t('mail.srv.relay.other') : PRESETS[k].label}
            </button>
          ))}
        </div>
      )}
      {preset !== 'other' && (
        <ol className="grid list-decimal gap-1.5 pl-5 text-[13px] text-muted-foreground">
          <li>{t('mail.srv.relay.step1', { name: P.label, domain })}</li>
          <li>
            {t(preset === 'cloudflare' ? 'mail.srv.relay.step2token' : fixedUser ? 'mail.srv.relay.step2key' : 'mail.srv.relay.step2smtp', { name: P.label })}
            {P.keyUrl && <a href={P.keyUrl} target="_blank" rel="noreferrer" className="ml-1 inline-flex items-center gap-0.5 text-primary hover:underline">{t('mail.srv.relay.open', { name: P.label })}<ExternalLink className="size-3" /></a>}
          </li>
        </ol>
      )}
      {preset === 'cloudflare' && <p className="text-xs text-muted-foreground">{t('mail.srv.relay.cloudflareNote')}</p>}
      <div className="grid gap-3 sm:grid-cols-2">
        {(preset === 'other' || preset === 'ses') && (
          <FormField label={t('mail.srv.relay.host')} className={preset === 'other' ? '' : 'sm:col-span-2'}><Input value={host} onChange={(e) => setHost(e.target.value)} placeholder="smtp.example.com" /></FormField>
        )}
        {preset === 'other' && <FormField label={t('mail.srv.relay.port')}><Input value={port} onChange={(e) => setPort(e.target.value)} inputMode="numeric" /></FormField>}
        {!fixedUser && <FormField label={t('mail.srv.relay.user')}><Input value={user} onChange={(e) => setUser(e.target.value)} autoComplete="off" /></FormField>}
        <FormField label={fixedUser ? t('mail.srv.relay.key', { name: P.label }) : t('mail.srv.relay.password')} hint={!needPw ? t('mail.srv.relay.kept') : undefined} className={fixedUser ? 'sm:col-span-2' : ''}>
          <SecretInput value={pw} onChange={(e) => setPw(e.target.value)} autoComplete="new-password" data-testid="mailsrv-relay-key" />
        </FormField>
        {preset === 'other' && (
          <FormField label={t('mail.srv.relay.spf')} hint={t('mail.srv.relay.spfHint')} className="sm:col-span-2"><Input value={spf} onChange={(e) => setSpf(e.target.value)} placeholder="spf.example.com" /></FormField>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!host.trim() || (needPw && !pw) || save.isPending} data-testid="mailsrv-relay-save">{save.isPending && <Spinner />} {t('mail.srv.relay.save')}</Button>
        {onDone && <Button type="button" variant="ghost" onClick={onDone}>{t('common.cancel')}</Button>}
        {!all && <Button type="button" variant="ghost" onClick={() => setAll(true)} data-testid="mailsrv-relay-all">{t('mail.srv.relay.another')}</Button>}
      </div>
    </form>
  )
}

export function BoxForm({ domains, onShown, onCancel }: { domains: string[]; onShown: (s: Shown) => void; onCancel?: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const [local, setLocal] = React.useState('')
  const [domain, setDomain] = React.useState(domains[0] || '')
  const [name, setName] = React.useState('')
  const m = useMutation({
    mutationFn: () => api.post<{ address: string; password: string; account_error?: string }>('/api/mailserver/mailboxes', { address: `${local.trim()}@${domain}`, name: name.trim() }),
    onSuccess: (c) => {
      qc.invalidateQueries({ queryKey: K })
      qc.invalidateQueries({ queryKey: ['mail'] })
      setLocal(''); setName('')
      if (c.account_error) toast.error(c.account_error)
      onShown({ address: c.address, password: c.password })
      onCancel?.()
    },
    onError: (e) => toast.error(errorMessage(e)),
  })
  return (
    <form className="grid gap-4 rounded-lg border bg-card p-4" onSubmit={(e) => { e.preventDefault(); if (local.trim()) m.mutate() }}>
      <div className="grid gap-3 sm:grid-cols-2">
        <FormField label={t('mail.srv.box.address')}>
          <div className="flex items-center gap-1.5">
            <Input value={local} onChange={(e) => setLocal(e.target.value.toLowerCase().replace(/\s/g, ''))} placeholder="hello" className="min-w-0 flex-1" autoFocus data-testid="mailsrv-box-local" />
            <span className="text-muted-foreground">@</span>
            {domains.length > 1 ? (
              <Select value={domain} onValueChange={setDomain} options={domains.map((d) => ({ value: d, label: d }))} className="w-auto max-w-[55%]" aria-label={t('mail.srv.box.domain')} />
            ) : <span className="truncate text-sm">{domain}</span>}
          </div>
        </FormField>
        <FormField label={t('mail.srv.box.name')} hint={t('mail.srv.box.nameHint')}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme" />
        </FormField>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button type="submit" disabled={!local.trim() || !domain || m.isPending} data-testid="mailsrv-box-create">{m.isPending ? <Spinner /> : <Plus />} {t('mail.srv.box.create')}</Button>
        {onCancel && <Button type="button" variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>}
        <span className="text-xs text-muted-foreground">{t('mail.srv.box.pwAuto')}</span>
      </div>
    </form>
  )
}
