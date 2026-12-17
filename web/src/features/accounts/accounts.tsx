// The accounts of the Accounts page (AccountsPage.tsx): the list with what the server has given and what each
// account uses, the page of one account (what to hand to the person, the steps of its creation, open it, limits,
// Claude connection, the features decided account by account, password, suspend, delete) and the form of a new one.
import * as React from 'react'
import { ArrowLeft, Check, Copy, Cpu, Dices, ExternalLink, HardDrive, KeyRound, LogIn, MemoryStick, MoreHorizontal, Pause, Play, RefreshCw, RotateCw, Trash2, X } from 'lucide-react'
import { tDyn, useT, type TKey } from '@/i18n'
import { useCreateHubAccount, useEnterHubAccount, useDeleteHubAccount, useEditHubAccount, useHubAccount, useHubAccountAction, useHubPassword, useUpdateHubAccounts } from '@/lib/queries'
import type { HubAccount, HubFeature, HubLimits, HubStatus } from '@/lib/types'
import { fmtBytes } from '@/lib/format'
import { cn, copyText } from '@/lib/utils'
import { Badge, Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger, EmptyState, FormField, Input, ProgressBar, SecretInput, Segmented, Spinner, StatusDot, Switch, confirm, toast } from '@/components/ui'
import { Callout, SettingRow } from '@/features/common'
import { SettingsCard } from '@/pages/settings/sections/ui'

const GB = 2 ** 30
export const tone = (s: HubAccount['status']) => (s === 'running' ? 'ok' : s === 'error' ? 'error' : s === 'creating' ? 'warn' : 'idle')
export const featureLabel = (f: HubFeature) => `accounts.feature.${f}` as TKey

/** Passwords the administrator has just set, by account: kept in the memory of this tab only, to show what to hand
 * to the person (gone when the page is reloaded; the server keeps a hash). */
const handover = new Map<string, string>()

const ALPHABET = 'abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789' // no 0/O, 1/l/I: it is read out and typed
function newPassword(n = 16) {
  return Array.from(crypto.getRandomValues(new Uint32Array(n)), (x) => ALPHABET[x % ALPHABET.length]).join('')
}

const PRESETS: { id: 'light' | 'standard' | 'large'; limits: HubLimits }[] = [
  { id: 'light', limits: { cpu: 1, memory_gb: 2, disk_gb: 10 } },
  { id: 'standard', limits: { cpu: 2, memory_gb: 4, disk_gb: 30 } },
  { id: 'large', limits: { cpu: 4, memory_gb: 8, disk_gb: 60 } },
]
/** The memory of the server (GB) and what the other accounts were given: says where this account leaves the server. */
export type Room = { memory: number; given: number }
export function roomFor(st: HubStatus, except = ''): Room | undefined {
  if (!st.host?.memory) return undefined
  // compared in bytes' worth (3.75 GB stays 3.75): rounded for display only
  return { memory: st.host.memory / GB, given: (st.accounts || []).filter((a) => a.id !== except).reduce((n, a) => n + a.limits.memory_gb, 0) }
}

/** Processor, memory, disk: three sizes to pick from and the three numbers, the same fields for an account and for
 * the organization's defaults. With `room`, a line says how much of the server's memory is given with this account. */
/** The limits of `v` that differ from `base`: only these are sent, the others stay what the server has. */
export function limitChanges(v: Partial<HubLimits>, base: HubLimits): Partial<HubLimits> {
  return Object.fromEntries((Object.keys(v) as (keyof HubLimits)[]).filter((k) => v[k] != null && v[k] !== base[k]).map((k) => [k, v[k]]))
}

/** After a save: what was typed meanwhile stays, what was saved goes back to following the server. */
export function keepTyped(cur: Partial<HubLimits>, sent: Partial<HubLimits>): Partial<HubLimits> {
  return Object.fromEntries((Object.keys(cur) as (keyof HubLimits)[]).filter((k) => cur[k] !== sent[k]).map((k) => [k, cur[k]]))
}

export function LimitFields({ value, onChange, room }: { value: HubLimits; onChange: (v: HubLimits) => void; room?: Room }) {
  const t = useT()
  const field = (k: keyof HubLimits, min: number) => (
    <FormField label={t(`accounts.limit.${k}`)}>
      <LimitInput min={min} value={value[k]} onChange={(n) => onChange({ ...value, [k]: n })} data-testid={`accounts-limit-${k}`} />
    </FormField>
  )
  const given = room ? room.given + value.memory_gb : 0
  const total = room ? Math.round(room.memory * 10) / 10 : 0
  return (
    <div className="grid gap-3">
      <div className="flex flex-wrap gap-2 max-sm:grid" role="group" aria-label={t('accounts.preset.label')}>
        {PRESETS.map((p) => {
          const on = p.limits.cpu === value.cpu && p.limits.memory_gb === value.memory_gb && p.limits.disk_gb === value.disk_gb
          return (
            <Button key={p.id} type="button" size="sm" variant={on ? 'secondary' : 'outline'} aria-pressed={on} onClick={() => onChange(p.limits)} className={cn('max-sm:justify-between', on && 'ring-1 ring-primary')} data-testid={`accounts-preset-${p.id}`}>
              {t(`accounts.preset.${p.id}`)}
              <span className="font-normal text-muted-foreground">{t('accounts.preset.spec', { cpu: p.limits.cpu, memory: p.limits.memory_gb, disk: p.limits.disk_gb })}</span>
            </Button>
          )
        })}
      </div>
      <div className="grid gap-3 sm:grid-cols-3">{field('cpu', 1)}{field('memory_gb', 1)}{field('disk_gb', 5)}</div>
      {room &&
        (given > room.memory ? (
          <Callout tone="warning" title={t('accounts.room.over', { given, total })}>{t('accounts.room.overDesc')}</Callout>
        ) : (
          <p className="text-[13px] text-muted-foreground" data-testid="accounts-room">{t('accounts.room.ok', { given, total })}</p>
        ))}
    </div>
  )
}

/** A whole number of at least `min`: what is typed stays as typed (10 can be typed on the way to 1 then 0), a
 * number below `min` is only bounded when the field is left. */
function LimitInput({ min, value, onChange, ...rest }: { min: number; value: number; onChange: (n: number) => void; 'data-testid'?: string }) {
  const [text, setText] = React.useState<string | null>(null)
  return (
    <Input
      type="number"
      min={min}
      inputMode="numeric"
      value={text ?? String(value)}
      onChange={(e) => {
        const v = e.target.value
        setText(v)
        const n = Math.round(Number(v))
        if (v.trim() && Number.isFinite(n) && n >= min) onChange(n)
      }}
      onBlur={() => {
        if (text != null) onChange(Math.max(min, Math.round(Number(text)) || min))
        setText(null)
      }}
      {...rest}
    />
  )
}

/** "Update the accounts", from the list and from the organization's settings: asks, then starts it. */
export function useRunHubUpdate(st: HubStatus) {
  const t = useT()
  const update = useUpdateHubAccounts()
  const run = async () => {
    if (!(await confirm({ title: t('accounts.update.title'), description: t('accounts.update.desc', { version: st.version || '' }), confirmText: t('accounts.update.go') }))) return
    update.mutate(undefined, { onSuccess: () => toast.success(t('accounts.update.started')) })
  }
  return { run, pending: update.isPending, outdated: (st.accounts || []).filter((a) => a.status === 'running' && a.version !== st.version).length }
}

function Usage({ a, stack }: { a: HubAccount; stack?: boolean }) {
  const t = useT()
  const live = a.live
  if (a.status !== 'running' || !live || live.state !== 'running') return null
  const mem = a.limits.memory_gb * GB
  const disk = a.limits.disk_gb * GB
  const bar = (Icon: typeof Cpu, label: string, value: number, max: number, text: string) => (
    <span className="grid min-w-0 gap-1">
      <span className="flex items-center gap-1.5 text-[12px] text-muted-foreground"><Icon className="size-3.5" /> {label} <span className="ml-auto tabular-nums">{text}</span></span>
      <ProgressBar value={value} max={max} tone={value / max > 0.9 ? 'error' : value / max > 0.75 ? 'warn' : 'ok'} label={label} />
    </span>
  )
  return (
    <div className={stack ? 'grid gap-2.5' : 'grid gap-3 sm:grid-cols-3'} data-testid={`accounts-usage-${a.id}`}>
      {bar(Cpu, t('accounts.use.cpu'), live.cpu_pct ?? 0, a.limits.cpu * 100, live.cpu_pct == null ? '…' : `${Math.round(live.cpu_pct)} %`)}
      {bar(MemoryStick, t('accounts.use.memory'), live.memory, mem, `${fmtBytes(live.memory)} / ${a.limits.memory_gb} GB`)}
      {bar(HardDrive, t('accounts.use.disk'), live.disk, disk, `${fmtBytes(live.disk)} / ${a.limits.disk_gb} GB`)}
    </div>
  )
}

export function AccountList({ st, open }: { st: HubStatus; open: (id: string) => void }) {
  const t = useT()
  const list = st.accounts || []
  const host = st.host
  const up = useRunHubUpdate(st)
  const given = list.reduce((n, a) => ({ cpu: n.cpu + a.limits.cpu, mem: n.mem + a.limits.memory_gb, disk: n.disk + a.limits.disk_gb }), { cpu: 0, mem: 0, disk: 0 })
  const share = (Icon: typeof Cpu, text: string, value: number, max: number) => (
    <span className="grid min-w-0 content-end gap-1">
      <span className="flex items-center gap-1.5 text-[12px] text-muted-foreground"><Icon className="size-3.5 shrink-0" /> <span className="truncate">{text}</span></span>
      <ProgressBar value={Math.min(value, max)} max={max || 1} tone={value > max ? 'error' : value / (max || 1) > 0.85 ? 'warn' : 'ok'} label={text} />
    </span>
  )
  return (
    <>
      {host && list.length > 0 && (
        <div className="grid gap-3 rounded-xl border bg-card px-4 py-3" data-testid="accounts-host">
          <span className="text-[13px] font-medium">{t('accounts.host.title')}</span>
          <div className="grid items-end gap-3 sm:grid-cols-3">
            {share(Cpu, t('accounts.host.cpu', { given: given.cpu, total: host.cpus }), given.cpu, host.cpus)}
            {share(MemoryStick, t('accounts.host.memory', { given: given.mem, total: Math.round(host.memory / GB) }), given.mem, host.memory / GB)}
            {share(HardDrive, t('accounts.host.disk', { given: given.disk, free: Math.round(host.disk_free / GB) }), given.disk, host.disk_total / GB)}
          </div>
        </div>
      )}
      {up.outdated > 0 && (
        <Callout tone="info" title={t('accounts.update.behind', { count: up.outdated })} action={<Button size="sm" loading={up.pending} onClick={up.run} data-testid="accounts-update-list"><RefreshCw /> {t('accounts.update.go')}</Button>}>
          {t('accounts.update.cardDesc', { version: st.version || '' })}
        </Callout>
      )}
      {!list.length ? (
        <EmptyState icon={LogIn} title={t('accounts.none')} description={t('accounts.noneDesc')} />
      ) : (
        <div className="grid gap-3 lg:grid-cols-2">
          {list.map((a) => (
            <button key={a.id} type="button" onClick={() => open(a.id)} className="grid content-start gap-3 rounded-xl border bg-card p-4 text-left transition-colors hover:bg-accent" data-testid={`accounts-card-${a.id}`}>
              <span className="flex items-center gap-2.5">
                <StatusDot tone={tone(a.status)} pulse={a.status === 'creating'} />
                <span className="min-w-0 flex-1 truncate text-[15px] font-semibold">{a.name || a.id}</span>
                <Badge variant={a.status === 'error' ? 'destructive' : a.status === 'running' ? 'success' : 'muted'}>{t(`accounts.status.${a.status}`)}</Badge>
              </span>
              <span className="flex min-w-0 items-center gap-2">
                <span className="min-w-0 flex-1 truncate font-mono text-[12.5px] text-muted-foreground">{a.url.replace('https://', '')}</span>
                {a.status === 'running' && a.version !== st.version && <Badge variant="muted">{t('accounts.outdatedShort')}</Badge>}
              </span>
              {a.status === 'creating' && <span className="text-[13px] text-muted-foreground">{tDyn(t, `accounts.step.${a.step}`, a.step)}</span>}
              {a.status === 'error' && <span className="text-[13px] text-destructive">{a.error}</span>}
              <Usage a={a} stack />
            </button>
          ))}
        </div>
      )}
    </>
  )
}

export function NewAccount({ st, done }: { st: HubStatus; done: (id?: string) => void }) {
  const t = useT()
  const create = useCreateHubAccount()
  const org = st.org!
  const [id, setId] = React.useState('')
  const [name, setName] = React.useState('')
  const [password, setPassword] = React.useState('')
  const [limits, setLimits] = React.useState<HubLimits>(org.limits)
  const [claude, setClaude] = React.useState<'own' | 'org'>('own')
  // the form left meanwhile (Cancel, another tab): the answer no longer moves the page
  const mounted = React.useRef(true)
  React.useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  const clean = id.trim().toLowerCase()
  const idError = !clean ? '' : RESERVED.has(clean) ? t('accounts.new.idReserved') : !ID_RE.test(clean) || clean.endsWith('-') ? t('accounts.new.idHint') : ''
  const valid = !!clean && !idError && password.length >= 8
  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!valid) return
    // the organization's connection may have been removed meanwhile: what the form shows is what is sent
    const body = { id: clean, name: name.trim(), password, limits, claude: st.org?.claude ? claude : ('own' as const) }
    // the promise, not mutate()'s callbacks: the password to hand over is kept even if this page was left meanwhile
    create.mutateAsync(body).then(() => { handover.set(clean, password); if (mounted.current) done(clean) }, () => undefined)
  }
  return (
    <form onSubmit={submit} className="grid grid-cols-1 gap-4" data-testid="accounts-new-form">
      <SettingsCard title={t('accounts.new.who')} description={t('accounts.new.whoDesc')}>
        <div className="grid items-start gap-3 sm:grid-cols-2">
          <FormField label={t('accounts.new.id')} hint={clean && !idError ? `${clean}.${org.domain}` : clean ? undefined : t('accounts.new.idHint')} error={idError || undefined}>
            <Input value={id} onChange={(e) => setId(e.target.value)} autoFocus autoCapitalize="none" spellCheck={false} placeholder="alice" data-testid="accounts-new-id" />
          </FormField>
          <FormField label={t('accounts.new.name')}>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Alice" />
          </FormField>
        </div>
        <FormField label={t('accounts.new.password')} hint={t('accounts.new.passwordHint')} className="mt-3">
          <div className="flex gap-2">
            <SecretInput className="min-w-0 flex-1" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" data-testid="accounts-new-password" />
            <Button type="button" variant="outline" onClick={() => setPassword(newPassword())} data-testid="accounts-new-generate"><Dices /> {t('accounts.new.generate')}</Button>
          </div>
        </FormField>
      </SettingsCard>
      <SettingsCard title={t('accounts.limits.title')} description={t('accounts.limits.desc')}>
        <LimitFields value={limits} onChange={setLimits} room={roomFor(st)} />
      </SettingsCard>
      <ClaudeChoice st={st} value={claude} onChange={setClaude} />
      <div className="flex flex-wrap justify-end gap-2">
        <Button type="button" variant="ghost" onClick={() => done()}>{t('common.cancel')}</Button>
        <Button type="submit" disabled={!valid} loading={create.isPending} data-testid="accounts-new-submit">{t('accounts.new.submit')}</Button>
      </div>
      <p className="text-[13px] text-muted-foreground">{t('accounts.new.time')}</p>
    </form>
  )
}

function ClaudeChoice({ st, value, onChange }: { st: HubStatus; value: 'own' | 'org'; onChange: (v: 'own' | 'org') => void }) {
  const t = useT()
  const has = !!st.org?.claude
  return (
    <SettingsCard title={t('accounts.claude.title')} description={has ? t('accounts.claude.desc') : t('accounts.claude.none')}>
      <Segmented
        value={has ? value : 'own'}
        onChange={(v) => has && onChange(v)}
        aria-label={t('accounts.claude.title')}
        options={[{ value: 'own', label: t('accounts.claude.own') }, ...(has ? [{ value: 'org' as const, label: t('accounts.claude.org') }] : [])]}
      />
    </SettingsCard>
  )
}

// the same rule as the server (hub/__init__.py ID_RE, RESERVED): a name it refuses is said before sending
const ID_RE = /^[a-z][a-z0-9-]{1,30}$/
const RESERVED = new Set(['www', 'mail', 'hub', 'admin', 'api', 'app', 'root', 'host', 'default', 'template', 'smtp', 'imap', 'ns', 'update'])

const STEPS = ['container', 'network', 'code', 'install', 'rules', 'address'] as const

/** The creation as a list of steps: done, the one at work (or the one that failed), the ones to come. */
function Steps({ a }: { a: HubAccount }) {
  const t = useT()
  const at = a.step === 'done' ? STEPS.length : STEPS.indexOf(a.step as (typeof STEPS)[number])
  return (
    <ol className="grid gap-2.5" data-testid="accounts-steps">
      {STEPS.map((s, i) => {
        const state = i < at ? 'done' : i > at ? 'todo' : a.status === 'error' ? 'error' : 'now'
        return (
          <li key={s} className={cn('flex items-center gap-2.5 text-sm', state === 'todo' && 'text-muted-foreground', state === 'error' && 'text-destructive')} data-state={state}>
            <span className={cn('grid size-5 shrink-0 place-items-center rounded-full border text-[11px] tabular-nums', state === 'done' && 'border-transparent bg-success/15 text-success', state === 'error' && 'border-destructive')}>
              {state === 'done' ? <Check className="size-3.5" /> : state === 'now' ? <Spinner className="size-3.5" /> : state === 'error' ? <X className="size-3.5" /> : i + 1}
            </span>
            <span className={cn(state === 'now' && 'font-medium')}>{tDyn(t, `accounts.step.${s}`, s)}</span>
          </li>
        )
      })}
    </ol>
  )
}

/** What the administrator gives to the person: the address and the password just set, with one button to copy both. */
function Handover({ a, close }: { a: HubAccount; close: () => void }) {
  const t = useT()
  const password = handover.get(a.id)
  if (!password) return null
  const text = [t('accounts.invite.hello'), a.url, t('accounts.invite.password', { password }), t('accounts.invite.change')].join('\n')
  return (
    <SettingsCard
      title={t('accounts.invite.title')}
      description={t('accounts.invite.desc')}
    >
      <div className="grid gap-3" data-testid="accounts-handover">
        <div className="grid items-start gap-3 sm:grid-cols-2">
          <FormField label={t('accounts.invite.address')}>
            <Input readOnly value={a.url} className="font-mono text-[13px]" onFocus={(e) => e.target.select()} />
          </FormField>
          <FormField label={t('accounts.new.password')}>
            <SecretInput readOnly value={password} className="font-mono" />
          </FormField>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button onClick={async () => { if (await copyText(text)) toast.success(t('accounts.invite.copied')) }} data-testid="accounts-handover-copy"><Copy /> {t('accounts.invite.copy')}</Button>
          <Button variant="ghost" onClick={() => { handover.delete(a.id); close() }}>{t('common.close')}</Button>
        </div>
      </div>
    </SettingsCard>
  )
}

export function AccountDetail({ st, id, back }: { st: HubStatus; id: string; back: () => void }) {
  const t = useT()
  const a = st.accounts?.find((x) => x.id === id)
  const busy = a?.status === 'creating' || a?.status === 'error'
  const { data: detail } = useHubAccount(busy ? id : '', 3000)
  const edit = useEditHubAccount(id)
  const act = useHubAccountAction(id)
  const del = useDeleteHubAccount()
  const pw = useHubPassword(id)
  const enterLink = useEnterHubAccount(id)
  // only the limits changed here: the others follow what the server has (changed in another tab, by the CLI)
  const [limits, setLimits] = React.useState<Partial<HubLimits>>({})
  const [password, setPassword] = React.useState('')
  const [, redraw] = React.useReducer((n: number) => n + 1, 0)
  if (!a) return <EmptyState icon={LogIn} title={t('accounts.gone')} action={<Button variant="outline" onClick={back}><ArrowLeft /> {t('accounts.tab.accounts')}</Button>} />
  const lim = { ...a.limits, ...limits }
  const edited = limitChanges(limits, a.limits)
  const changed = Object.keys(edited).length > 0
  const creating = a.status === 'creating'
  const perAccount = (st.features || []).filter((f) => st.org?.features[f]?.mode === 'account')
  const enter = async () => {
    if (!(await confirm({ title: t('accounts.enter.title', { name: a.name || a.id }), description: t('accounts.enter.desc'), confirmText: t('accounts.enter.go') }))) return
    // the window is opened by the click (a pop-up opened after a request can be blocked), then sent to the link
    const w = window.open('', '_blank')
    if (!w) return void toast.error(t('sessions.popupBlocked'))
    try {
      const { url } = await enterLink.mutateAsync()
      w.opener = null
      w.location.href = url
    } catch (e) {
      w.close()
      toast.error(t('accounts.enter.failed'), (e as Error).message)
    }
  }
  const setClaude = async (v: 'own' | 'org') => {
    if (v === a.claude) return
    const ok = await confirm({
      title: t(v === 'org' ? 'accounts.claude.toOrgTitle' : 'accounts.claude.toOwnTitle', { name: a.name || a.id }),
      description: t(v === 'org' ? 'accounts.claude.toOrgDesc' : 'accounts.claude.toOwnDesc'),
      confirmText: t('accounts.claude.change'),
    })
    if (ok) edit.mutate({ claude: v })
  }
  const remove = async () => {
    if (!(await confirm({ title: t('accounts.delete.title', { name: a.id }), description: t('accounts.delete.desc'), destructive: true, typeToConfirm: a.id, confirmText: t('accounts.delete.go') }))) return
    del.mutate(id, { onSuccess: back })
  }
  return (
    <div className="grid grid-cols-1 gap-4" data-testid={`accounts-detail-${id}`}>
      <div className="flex flex-wrap items-center gap-2">
        <StatusDot tone={tone(a.status)} pulse={a.status === 'creating'} />
        <span className="text-sm font-medium">{t(`accounts.status.${a.status}`)}</span>
        {a.version && <span className="text-[13px] text-muted-foreground">· {a.version}{a.version !== st.version && ` (${t('accounts.outdated')})`}</span>}
        <span className="flex-1" />
        <div className="flex items-center gap-2">
          {a.status === 'running' && <Button onClick={enter} data-testid="accounts-enter"><LogIn /> {t('accounts.enter.button')}</Button>}
          {a.status === 'stopped' && <Button loading={act.isPending} onClick={() => act.mutate('resume')} data-testid="accounts-resume"><Play /> {t('accounts.resume')}</Button>}
          {a.status === 'error' && <Button loading={act.isPending} onClick={() => act.mutate('retry')} data-testid="accounts-retry"><RotateCw /> {t('accounts.retry')}</Button>}
          {a.status === 'running' && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="icon" aria-label={t('common.more')} data-testid="accounts-more"><MoreHorizontal /></Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem asChild><a href={a.url} target="_blank" rel="noreferrer"><ExternalLink /> {t('accounts.openSignIn')}</a></DropdownMenuItem>
                <DropdownMenuItem onSelect={() => act.mutate('suspend')} data-testid="accounts-suspend"><Pause /> {t('accounts.suspend')}</DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      </div>
      <Handover a={a} close={redraw} />
      {a.status === 'error' && <Callout tone="error" title={t('accounts.failed', { step: tDyn(t, `accounts.step.${a.step}`, a.step) })}>{a.error}</Callout>}
      {busy && (
        <SettingsCard title={t(a.status === 'error' ? 'accounts.stepsTitle' : 'accounts.creating')} description={a.status === 'creating' ? t('accounts.new.time') : undefined}>
          <Steps a={a} />
          {detail?.log && (
            <details className="mt-4 text-[13px]">
              <summary className="cursor-pointer text-muted-foreground hover:text-foreground">{t('accounts.log')}</summary>
              <pre className="mt-2 max-h-72 overflow-auto rounded-md border bg-sunken p-3 font-mono text-[12px] whitespace-pre-wrap" data-testid="accounts-log">{detail.log}</pre>
            </details>
          )}
        </SettingsCard>
      )}
      {a.status === 'running' && a.live && (
        <SettingsCard title={t('accounts.use.title')}>
          <Usage a={a} />
        </SettingsCard>
      )}
      <SettingsCard
        title={t('accounts.limits.title')}
        description={t('accounts.limits.desc')}
        actions={changed && !creating ? <Button size="sm" loading={edit.isPending} onClick={() => edit.mutate({ limits: edited }, { onSuccess: () => setLimits((cur) => keepTyped(cur, edited)) })} data-testid="accounts-limits-save">{t('common.save')}</Button> : undefined}
      >
        {/* the limits are applied when the account is made: changed during the creation, they would not reach its container */}
        <fieldset disabled={creating} className="min-w-0">
          <LimitFields value={lim} onChange={(v) => setLimits(limitChanges(v, a.limits))} room={roomFor(st, id)} />
        </fieldset>
      </SettingsCard>
      {!!st.org?.claude && <ClaudeChoice st={st} value={a.claude} onChange={setClaude} />}
      {perAccount.length > 0 && (
        <SettingsCard title={t('accounts.rules.forThis')} description={t('accounts.rules.forThisDesc')}>
          <div className="divide-y">
            {perAccount.map((f) => (
              <SettingRow key={f} label={t(featureLabel(f))} htmlFor={`acc-${f}`}>
                <Switch id={`acc-${f}`} checked={!!a.rules[f]?.value} onCheckedChange={(v) => edit.mutate({ features: { [f]: v } })} data-testid={`accounts-feature-${f}`} />
              </SettingRow>
            ))}
          </div>
        </SettingsCard>
      )}
      {a.status === 'running' && (
        <SettingsCard title={t('accounts.password.title')} description={t('accounts.password.desc')}>
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(e) => {
              e.preventDefault()
              if (password.length >= 8)
                pw.mutateAsync(password).then(() => { handover.set(id, password); setPassword(''); toast.success(t('accounts.password.done')) }, () => undefined)
            }}
          >
            <SecretInput className="min-w-56 flex-1" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="new-password" aria-label={t('accounts.password.title')} data-testid="accounts-password" />
            <Button type="button" variant="ghost" onClick={() => setPassword(newPassword())}><Dices /> {t('accounts.new.generate')}</Button>
            <Button type="submit" variant="outline" disabled={password.length < 8} loading={pw.isPending}><KeyRound /> {t('accounts.password.set')}</Button>
          </form>
        </SettingsCard>
      )}
      <SettingsCard danger title={t('accounts.delete.card')} description={t('accounts.delete.desc')}>
        <Button variant="destructive" loading={del.isPending} onClick={remove} data-testid="accounts-delete"><Trash2 /> {t('accounts.delete.go')}</Button>
      </SettingsCard>
    </div>
  )
}
