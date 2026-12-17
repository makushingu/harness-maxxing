// Parts of the mail server page (MailServerPage.tsx): its one query (GET /api/mailserver, no network call behind it:
// the answers of the last checks are kept), a domain's DNS records (publish, copy all, check), the new
// mailbox form. Nothing is checked by itself: the buttons ask.
import * as React from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Copy, Plus, RefreshCw, Upload } from 'lucide-react'
import { Button, CopyButton, FormField, Input, Select, Spinner, StatusDot } from '@/components/ui'
import { toast } from '@/components/ui/toast'
import { api, errorMessage, seg } from '@/lib/api'
import { fmtRelative } from '@/lib/format'
import { cn, copyText } from '@/lib/utils'
import { useLang, useT } from '@/i18n'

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
  sending: { mode: 'direct' | 'blocked'; outbound25: boolean | null; ptr: { ok: boolean | null; found: string } | null; checked: number | null }
  receiving: { public: boolean | null; ports: Record<string, boolean> | null; last: { at: string; from: string } | null; checked: number | null }
  queue: number
  domains: Domain[]
  needs_refresh?: boolean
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
      // stopped on the way (Cloudflare unreachable, a timeout): fewer answers than required records, its message said
      else if (r.done.length + r.updated.length + r.same.length < d.records.filter((x) => x.required).length) toast.error(r.message)
      else toast.success(t('mail.srv.dns.published'))
      if (r.done.length || r.updated.length || r.same.length) check.mutate()   // the records' dots and the domain's state follow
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
            <ChevronDown className={cn('size-3.5 transition-transform duration-200', showOptional && 'rotate-180')} /> {t('mail.srv.dns.optional', { count: optional.length })}
          </button>
          {showOptional && <div className="mx-unfold"><RecordTable domain={d.name} rows={optional} /></div>}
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

// ---- mailboxes ---------------------------------------------------------------------------------------------------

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
