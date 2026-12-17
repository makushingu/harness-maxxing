// One messaging app other than Telegram (WhatsApp, Discord, Slack, Signal, Teams, Matrix, LINE, WeChat): its setup
// form (built from the server's `fields`), what the app needs shown (`setup`: steps, a QR code, an address to paste,
// a manifest...), the link code, the test, and in Settings its options. Shared by Settings -> Messaging and the
// onboarding. Server: maxxing/api/messaging.py.
import * as React from 'react'
import { Check, Download, ExternalLink, Link2, RefreshCw, RotateCw, Send, Smartphone, Timer, Trash2 } from 'lucide-react'
import { useMessagingLink, useMessagingRemove, useMessagingRestart, useMessagingSettings, useMessagingSetup, useMessagingTest } from '@/lib/queries'
import { ApiError, errorMessage } from '@/lib/api'
import type { MessagingApp, MessagingField, MessagingMode, MessagingNotifyKind } from '@/lib/types'
import { cn } from '@/lib/utils'
import { tDyn, useLang, useT } from '@/i18n'
import { fmtRelative } from '@/lib/format'
import { Badge, Button, CodeBlock, CopyButton, FormField, Input, Segmented, SecretInput, Select, Sensitive, Spinner, Switch, Textarea, confirm, toast } from '@/components/ui'
import { QRCode } from '@/components/ui/qr-code'
import { Callout, SettingRow, Steps } from '../common'

export type AppStatus = 'off' | 'setup' | 'linked' | 'error'

/** What the app's badge says: a problem first, then linked, set up, off. */
export function appStatus(a: MessagingApp): AppStatus {
  // health.ok is also false while an app connects or waits for a scan: only a reason makes it a problem
  if (a.error || (a.enabled && a.health && !a.health.ok && !!a.health.error) || (a.enabled && typeof a.setup?.error === 'string' && a.setup.error)) return 'error'
  if (!a.enabled || !a.configured) return 'off'
  return a.linked ? 'linked' : 'setup'
}

const BADGE: Record<AppStatus, 'muted' | 'secondary' | 'success' | 'destructive'> = { off: 'muted', setup: 'secondary', linked: 'success', error: 'destructive' }

export function AppStatusBadge({ app }: { app: MessagingApp }) {
  const t = useT()
  const s = appStatus(app)
  return <Badge variant={BADGE[s]}>{t(`msg.status.${s}`)}</Badge>
}

/* ------------------------------------------------------------------ setup info (keys vary per app) */

/** States of a connection that is still on its way (a spinner next to its label). */
const MOVING = new Set(['starting', 'installing', 'connecting', 'login', 'reconnecting', 'waiting_qr', 'waiting_scan', 'scanned', 'need_code', 'waiting_code'])
const STATE_TONE: Record<string, 'success' | 'warning' | 'error'> = { connected: 'success', error: 'error', failed: 'error', expired: 'warning', link_expired: 'warning', logged_out: 'warning', unsupported: 'error', not_installed: 'warning', captcha: 'warning' }
/** Keys drawn by their own block below; the others are shown as label / value rows. */
const HANDLED = new Set(['steps', 'qr', 'state', 'error', 'webhook_error', 'webhook_note', 'warning', 'intent', 'quota_note', 'code_wrong', 'manifest', 'manifest_json', 'manifest_file', 'webhook_url', 'verify_token', 'invite_url', 'add_friend_url', 'captcha_url', 'quota', 'subscribe', 'mode'])
/** Rows whose value is something to paste elsewhere. */
const COPY = ['webhook_url', 'verify_token'] as const
const LINKS = ['invite_url', 'add_friend_url', 'captcha_url'] as const

const str = (v: unknown): string => (typeof v === 'string' ? v : typeof v === 'number' ? String(v) : '')
const humanize = (k: string) => k.replace(/_/g, ' ').replace(/^./, (c) => c.toUpperCase())
const isUrl = (v: string) => /^https?:\/\//i.test(v)
/** The server gives the user doc page as `messaging.md#discord`: the in-app docs (/docs/messaging#discord). */
const docsHref = (d: string) => (isUrl(d) ? d : `/docs/${d.replace(/^\/?(docs\/)?/, '').replace(/\.md(?=#|$)/, '')}`)

function QrBlock({ value }: { value: string }) {
  const t = useT()
  const img = /^data:image\/(png|jpe?g|gif|webp|svg\+xml);base64,/i.test(value)
  return (
    <div className="grid justify-items-center gap-2 justify-self-start rounded-xl border p-4">
      <Sensitive placeholder={<div className="size-44 rounded-lg bg-muted" />}>
        {img ? <img src={value} alt={t('msg.qr')} className="size-44 rounded-lg bg-white p-1" /> : <QRCode value={value} className="size-44 p-1" label={t('msg.qr')} />}
      </Sensitive>
      <span className="flex items-center gap-1.5 text-xs text-muted-foreground">
        <Smartphone className="size-3.5" /> {t('msg.scan')}
      </span>
    </div>
  )
}

function Manifest({ app, yaml, json }: { app: MessagingApp; yaml: string; json: string }) {
  const t = useT()
  const [fmt, setFmt] = React.useState<'yaml' | 'json'>(yaml && !/^\s*[{[]/.test(yaml) ? 'yaml' : 'json')
  const code = fmt === 'json' ? json || yaml : yaml || json
  const both = !!yaml && !!json && yaml !== json
  return (
    <details className="group rounded-lg border" open={!app.setup?.manifest_file}>
      <summary className="cursor-pointer px-3 py-2 text-sm font-medium select-none">{t('msg.manifest')}</summary>
      <div className="grid grid-cols-[minmax(0,1fr)] gap-2 border-t p-3">
        <div className="flex flex-wrap items-center gap-2">
          {both && (
            <Segmented
              size="sm"
              value={fmt}
              onChange={setFmt}
              aria-label={t('msg.manifest')}
              options={[
                { value: 'yaml', label: 'YAML' },
                { value: 'json', label: 'JSON' },
              ]}
            />
          )}
          <CopyButton text={code} label={t('msg.copy')} className="ml-auto" />
        </div>
        <CodeBlock code={code} language={fmt} className="max-h-72 overflow-auto" />
      </div>
    </details>
  )
}

/** Everything the server wants shown for this app (setup_info): known keys get their block, unknown ones a row. */
export function SetupInfo({ app }: { app: MessagingApp }) {
  const t = useT()
  const s = app.setup || {}
  const state = str(s.state)
  // a QR code left by a login still running after the app was turned off or removed (WeChat) is not shown
  const qr = app.enabled ? str(s.qr) : ''
  const steps = Array.isArray(s.steps) ? s.steps.filter((x): x is string => typeof x === 'string') : []
  const rows = Object.entries(s).filter(([k, v]) => !HANDLED.has(k) && (typeof v === 'string' || typeof v === 'number') && str(v) !== '')
  const quota = s.quota && typeof s.quota === 'object' ? (s.quota as { used?: number | null; limit?: number | null }) : null
  // Signal's captcha page only matters when it registers a number of its own
  const links = LINKS.filter((k) => isUrl(str(s[k])) && (k !== 'captcha_url' || s.mode === 'register' || state === 'captcha'))
  const subscribe = Array.isArray(s.subscribe) ? s.subscribe.map(str).filter(Boolean) : []
  const label = (k: string) => tDyn(t, `msg.info.${k}`, humanize(k))
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 empty:hidden">
      {state && (
        <div className="flex flex-wrap items-center gap-2 text-sm" aria-live="polite">
          <span className="text-muted-foreground">{t('msg.state')}</span>
          {MOVING.has(state) && <Spinner />}
          <Badge variant={STATE_TONE[state] === 'success' ? 'success' : STATE_TONE[state] === 'error' ? 'destructive' : STATE_TONE[state] === 'warning' ? 'warning' : 'secondary'}>
            {tDyn(t, `msg.st.${state}`, humanize(state))}
          </Badge>
        </div>
      )}
      {!!str(s.error) && <Callout tone="error">{str(s.error)}</Callout>}
      {!!str(s.webhook_error) && <Callout tone="error">{str(s.webhook_error)}</Callout>}
      {s.code_wrong === true && <Callout tone="error">{t('msg.codeWrong')}</Callout>}
      {(['warning', 'webhook_note', 'intent'] as const).map((k) => !!str(s[k]) && <Callout key={k} tone="warning">{str(s[k])}</Callout>)}
      {qr && <QrBlock value={qr} />}
      {steps.length > 0 && <Steps items={steps} className="[overflow-wrap:anywhere]" />}
      {COPY.some((k) => str(s[k])) || links.length || rows.length || quota || subscribe.length ? (
        <dl className="grid grid-cols-[minmax(0,1fr)] gap-3 text-sm">
          {COPY.map(
            (k) =>
              !!str(s[k]) && (
                <div key={k} className="grid min-w-0 gap-1">
                  <dt className="text-[13px] text-muted-foreground">{label(k)}</dt>
                  <dd className="flex min-w-0 items-center gap-2">
                    <code className="min-w-0 flex-1 rounded bg-muted px-2 py-1 font-mono text-[13px] [overflow-wrap:anywhere]">
                      <Sensitive>{str(s[k])}</Sensitive>
                    </code>
                    <CopyButton text={str(s[k])} label={t('msg.copy')} />
                  </dd>
                </div>
              ),
          )}
          {subscribe.length > 0 && <Row label={label('subscribe')} value={subscribe.join(', ')} />}
          {quota && quota.limit != null && <Row label={label('quota')} value={`${quota.used ?? 0} / ${quota.limit}`} />}
          {rows.map(([k, v]) => (isUrl(str(v)) ? <LinkRow key={k} label={label(k)} href={str(v)} /> : <Row key={k} label={label(k)} value={str(v)} />))}
          {links.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {links.map((k) => (
                <Button key={k} variant="outline" size="sm" asChild>
                  <a href={str(s[k])} target="_blank" rel="noopener noreferrer">
                    {label(k)} <ExternalLink className="size-3.5 opacity-70" />
                  </a>
                </Button>
              ))}
            </div>
          )}
        </dl>
      ) : null}
      {!!str(s.quota_note) && <Callout tone="info">{str(s.quota_note)}</Callout>}
      {(!!str(s.manifest) || !!str(s.manifest_json)) && <Manifest app={app} yaml={str(s.manifest)} json={str(s.manifest_json)} />}
      {!!str(s.manifest_file) && !!str(s.manifest) && app.id === 'teams' && (
        <div>
          <Button variant="outline" size="sm" asChild>
            <a href="/api/messaging/teams/manifest" download={str(s.manifest_file)}>
              <Download /> {t('msg.teamsPackage')}
            </a>
          </Button>
        </div>
      )}
    </div>
  )
}

function Row({ label, value }: { label: string; value: string }) {
  return (
    <div className="grid min-w-0 gap-0.5 sm:grid-cols-[12rem_minmax(0,1fr)] sm:gap-3">
      <dt className="text-[13px] text-muted-foreground">{label}</dt>
      <dd className="font-medium [overflow-wrap:anywhere]">
        <Sensitive>{value}</Sensitive>
      </dd>
    </div>
  )
}

function LinkRow({ label, href }: { label: string; href: string }) {
  return (
    <div className="grid min-w-0 gap-0.5 sm:grid-cols-[12rem_minmax(0,1fr)] sm:gap-3">
      <dt className="text-[13px] text-muted-foreground">{label}</dt>
      <dd className="[overflow-wrap:anywhere]">
        <a href={href} target="_blank" rel="noopener noreferrer" className="font-medium text-primary underline-offset-2 hover:underline">
          {href}
        </a>
      </dd>
    </div>
  )
}

/* ------------------------------------------------------------------ setup form (fields) */

type Values = Record<string, string | boolean>

/** Options the adapters read on each pass of the session sync (where the places go): once the app works, changing
 *  only these is a settings change, without checking the credentials and restarting the app again. */
const LIVE = new Set(['places', 'server', 'channel'])

const fieldValue = (app: MessagingApp, f: MessagingField): string | boolean => {
  if (f.secret) return ''
  const v = app.options?.[f.key]
  if (f.kind === 'bool') return v === true || v === '1' || v === 'true'
  // a select shows its default when nothing is stored: that default is what gets saved (WhatsApp's mode is required)
  if (f.kind === 'select' && (v == null || v === '')) return f.placeholder || f.options[0] || ''
  return v == null ? '' : String(v)
}

export function SetupForm({ app }: { app: MessagingApp }) {
  const t = useT()
  const setup = useMessagingSetup(app.id)
  const settings = useMessagingSettings(app.id)
  const initial = React.useMemo(() => Object.fromEntries(app.fields.map((f) => [f.key, fieldValue(app, f)])) as Values, [app])
  const [values, setValues] = React.useState<Values>(initial)
  const [touched, setTouched] = React.useState(false)
  const [error, setError] = React.useState<{ message: string; field?: string } | null>(null)
  // a refresh from the server (bus, poll) replaces what was not typed yet
  React.useEffect(() => {
    if (!touched) setValues(initial)
  }, [initial, touched])
  // edits made while a save runs: the save's success must not let the server's values replace them
  const rev = React.useRef(0)
  const set = (k: string, v: string | boolean) => {
    rev.current++
    setTouched(true)
    setValues((o) => ({ ...o, [k]: v }))
  }
  const submit = async () => {
    setError(null)
    const sent = rev.current
    const saved = () => rev.current === sent && setTouched(false)
    const missing = app.fields.find((f) => f.required && !f.set && f.kind !== 'bool' && !String(values[f.key] ?? '').trim())
    if (missing) return setError({ message: t('msg.required', { field: missing.label }), field: missing.key })
    const changed = app.fields.filter((f) => values[f.key] !== initial[f.key])
    if (app.configured && app.enabled && changed.length && changed.every((f) => !f.secret && LIVE.has(f.key)))
      return settings.mutate(
        { options: Object.fromEntries(changed.map((f) => [f.key, values[f.key]])) },
        {
          onSuccess: () => {
            saved()
            toast.success(t('msg.saved', { app: app.name }))
          },
          onError: (e) => setError({ message: errorMessage(e), field: e instanceof ApiError ? e.field : undefined }),
        },
      )
    // a switch turned off: an empty value would keep the stored one, so the option is cleared first
    const off = app.fields.filter((f) => f.kind === 'bool' && !f.secret && values[f.key] === false && initial[f.key] === true)
    try {
      if (off.length) await settings.mutateAsync({ options: Object.fromEntries(off.map((f) => [f.key, ''])) })
    } catch {
      return
    }
    setup.mutate(values, {
      onSuccess: (r) => {
        saved()
        const name = str(r.info?.name) || str(r.info?.bot) || str(r.info?.user)
        toast.success(t('msg.saved', { app: app.name }), name || undefined)
      },
      onError: (e) => setError({ message: errorMessage(e), field: e instanceof ApiError ? e.field : undefined }),
    })
  }
  const id = (k: string) => `msg-${app.id}-${k}`
  return (
    <form
      className="grid grid-cols-[minmax(0,1fr)] gap-4"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        void submit()
      }}
    >
      {app.fields.map((f) => {
        const err = error?.field === f.key ? error.message : undefined
        const v = values[f.key]
        if (f.kind === 'bool')
          return (
            <SettingRow key={f.key} label={f.label} description={err || f.help || undefined} htmlFor={id(f.key)} className={cn(err && 'text-destructive')}>
              <Switch id={id(f.key)} checked={v === true} onCheckedChange={(x) => set(f.key, x)} />
            </SettingRow>
          )
        const ph = f.secret && f.set ? t('msg.keep') : f.placeholder
        return (
          <FormField key={f.key} id={id(f.key)} label={f.required ? f.label : `${f.label} ${t('msg.optional')}`} hint={f.help || undefined} error={err}>
            {f.kind === 'select' ? (
              <Select
                value={String(v ?? '')}
                onValueChange={(x) => set(f.key, x)}
                options={f.options.map((o) => ({ value: o, label: tDyn(t, `msg.opt.${f.key}.${o}`, o) }))}
              />
            ) : f.kind === 'textarea' ? (
              <Textarea value={String(v ?? '')} onChange={(e) => set(f.key, e.target.value)} placeholder={ph} rows={4} />
            ) : f.secret || f.kind === 'password' ? (
              <SecretInput value={String(v ?? '')} onChange={(e) => set(f.key, e.target.value)} placeholder={ph} />
            ) : (
              <Input value={String(v ?? '')} onChange={(e) => set(f.key, e.target.value)} placeholder={ph} autoComplete="off" spellCheck={false} />
            )}
          </FormField>
        )
      })}
      {error && !app.fields.some((f) => f.key === error.field) && (
        <Callout tone="error" className="mx-unfold">
          {error.message}
        </Callout>
      )}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" loading={setup.isPending || settings.isPending}>
          <Check /> {app.enabled ? t('msg.saveAgain') : t('msg.save')}
        </Button>
      </div>
    </form>
  )
}

/* ------------------------------------------------------------------ link code */

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`

function useSecondsLeft(expires: number | undefined): number {
  const [now, setNow] = React.useState(() => Date.now())
  React.useEffect(() => {
    if (!expires) return
    setNow(Date.now())
    const id = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(id)
  }, [expires])
  return expires ? Math.max(0, Math.round(expires - now / 1000)) : 0
}

/** "Link": a code the owner sends to the bot in a private chat (15 min). The list polls until the app is linked. */
export function LinkCode({ app }: { app: MessagingApp }) {
  const t = useT()
  const start = useMessagingLink(app.id)
  const link = app.link
  const left = useSecondsLeft(link?.expires)
  const pending = !!link && left > 0
  const go = () => start.mutate()
  if (!pending)
    return (
      <div className="grid gap-2">
        {!app.linked && <p className="text-[13px] text-muted-foreground">{t('msg.linkIntro', { app: app.name })}</p>}
        <div>
          <Button variant={app.linked ? 'ghost' : 'default'} size={app.linked ? 'sm' : 'default'} loading={start.isPending} onClick={go}>
            <Link2 /> {app.linked ? t('msg.relink') : t('msg.link')}
          </Button>
        </div>
      </div>
    )
  return (
    <div className="grid gap-3 rounded-xl border p-4 mx-rise">
      <p className="text-sm">{t('msg.sendCode', { app: app.name })}</p>
      <div className="flex flex-wrap items-center gap-2">
        <code className="rounded-lg bg-muted px-3 py-1.5 font-mono text-lg font-semibold tracking-wider">
          <Sensitive>{link.code}</Sensitive>
        </code>
        <CopyButton text={link.code} label={t('msg.copy')} />
      </div>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[13px] text-muted-foreground" aria-live="polite">
        <span className="flex items-center gap-2">
          <Spinner /> {t('msg.waiting')}
        </span>
        <span className="flex items-center gap-1 tabular-nums">
          <Timer className="size-3.5" /> {t('msg.expiresIn', { time: mmss(left) })}
        </span>
      </div>
      <div>
        <Button variant="ghost" size="sm" loading={start.isPending} onClick={go}>
          <RefreshCw /> {t('msg.newCode')}
        </Button>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------ options (Settings only) */

const KINDS: MessagingNotifyKind[] = ['alerts', 'crons', 'system', 'agents']
/** Option `voice_reply`: an audio note of the answer never, after a voice note, always (server: core._speak). */
const VOICE = ['off', 'voice', 'all'] as const
type Voice = (typeof VOICE)[number]

/** Mode labels and descriptions follow the app: "threads" only with places, a room of its own or a thread. */
type ModeKey = 'simple' | 'threads.rooms' | 'threads.threads' | 'mirror.rooms' | 'mirror.threads' | 'mirror.home'
function modeKey(m: MessagingMode, app: MessagingApp): ModeKey {
  if (m === 'simple') return 'simple'
  const places = !!app.caps?.threads
  if (m === 'mirror') return places ? (app.caps?.rooms ? 'mirror.rooms' : 'mirror.threads') : 'mirror.home'
  return app.caps?.rooms ? 'threads.rooms' : 'threads.threads'
}

/** How the app follows the sessions of the web UI (server: messaging/sync.py), like Telegram's threads. */
function ModeRow({ app }: { app: MessagingApp }) {
  const t = useT()
  const save = useMessagingSettings(app.id)
  // "threads" needs places (the server refuses it otherwise); still listed while it is the stored mode
  const modes: MessagingMode[] = app.caps?.threads || app.mode === 'threads' ? ['simple', 'threads', 'mirror'] : ['simple', 'mirror']
  const mode: MessagingMode = modes.includes(app.mode) ? app.mode : 'simple'
  const id = `msg-${app.id}-o-mode`
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-3 py-4 first:pt-0 last:pb-0">
      <SettingRow label={t('msg.mode')} description={t(`msg.modeDesc.${modeKey(mode, app)}`)} htmlFor={id} className="py-0">
        <Select
          id={id}
          value={mode}
          onValueChange={(v) => save.mutate({ mode: v as MessagingMode })}
          aria-label={t('msg.mode')}
          className="w-[min(100%,17rem)]"
          options={modes.map((m) => ({ value: m, label: t(`msg.mode.${modeKey(m, app)}`) }))}
        />
      </SettingRow>
      {!!app.sync_error && (
        <Callout tone="warning" title={t('msg.syncError')} className="mx-unfold">
          {app.sync_error}
        </Callout>
      )}
    </div>
  )
}

export function AppOptions({ app }: { app: MessagingApp }) {
  const t = useT()
  const save = useMessagingSettings(app.id)
  const id = (k: string) => `msg-${app.id}-o-${k}`
  return (
    <div className="divide-y">
      <SettingRow label={t('msg.enabled')} description={t('msg.enabledDesc')} htmlFor={id('on')}>
        <Switch id={id('on')} checked={app.enabled} onCheckedChange={(v) => save.mutate({ enabled: v })} />
      </SettingRow>
      {app.linked && <ModeRow app={app} />}
      {KINDS.map((k) => (
        <SettingRow key={k} label={t(`msg.notify.${k}`)} description={t(`msg.notify.${k}.desc`)} htmlFor={id(k)}>
          <Switch id={id(k)} checked={!!app.notify?.[k]} onCheckedChange={(v) => save.mutate({ notify: { [k]: v } })} />
        </SettingRow>
      ))}
      {!!app.caps?.voice_out && (
        <SettingRow label={t('msg.voice')} description={t('msg.voiceDesc')}>
          <Segmented
            value={VOICE.includes(app.options?.voice_reply as Voice) ? (app.options.voice_reply as Voice) : 'off'}
            onChange={(v) => save.mutate({ options: { voice_reply: v } })}
            aria-label={t('msg.voice')}
            options={VOICE.map((v) => ({ value: v, label: t(`msg.voice.${v}`) }))}
          />
        </SettingRow>
      )}
      <SettingRow label={t('msg.twoStep')} description={app.linked ? t('msg.twoStepDesc') : t('msg.twoStepNeedsLink')} htmlFor={id('2fa')}>
        <Switch id={id('2fa')} checked={app.two_factor} disabled={!app.linked} onCheckedChange={(v) => save.mutate({ two_factor: v })} />
      </SettingRow>
    </div>
  )
}

/* ------------------------------------------------------------------ the whole app */

/** Setup + link (+ test); `full`: Settings (status line, options, restart, remove). */
export function AppSetup({ app, full }: { app: MessagingApp; full?: boolean }) {
  const t = useT()
  const lang = useLang()
  const test = useMessagingTest(app.id)
  const restart = useMessagingRestart(app.id)
  const remove = useMessagingRemove(app.id)
  const health = app.enabled ? app.health : null
  const ready = app.configured && app.enabled
  // apps without a required field (WhatsApp, Signal, WeChat) count as configured before anything was saved
  const started = app.enabled || app.linked || app.fields.some((f) => f.set)
  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-5">
      {app.error && <Callout tone="error">{app.error}</Callout>}
      {health && !health.ok && !!health.error && <Callout tone="error" title={t('msg.problem')}>{health.error}</Callout>}
      {full && started && (
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[13px] text-muted-foreground">
          <span>{app.running ? t('msg.running') : t('msg.stopped')}</span>
          {!!health?.seen && <span>{t('msg.seen', { when: fmtRelative(health.seen, lang) })}</span>}
          {app.linked && !!app.home_name && (
            <span>
              {t('msg.home')} <Sensitive>{app.home_name}</Sensitive>
            </span>
          )}
        </div>
      )}
      {app.docs && (
        <a href={docsHref(app.docs)} target="_blank" rel="noopener noreferrer" className="inline-flex w-fit items-center gap-1 text-[13px] font-medium text-primary underline-offset-2 hover:underline">
          {t('msg.docs', { app: app.name })} <ExternalLink className="size-3.5 opacity-70" />
        </a>
      )}
      <SetupInfo app={app} />
      <SetupForm app={app} />
      {ready && (
        <div className="grid gap-3 border-t pt-4">
          {app.linked && (
            <Callout tone="success" title={t('msg.linked', { app: app.name })}>
              {app.home_name ? <Sensitive>{app.home_name}</Sensitive> : null}
            </Callout>
          )}
          <LinkCode app={app} />
          {(app.linked || full) && (
            <div className="flex flex-wrap gap-2">
              {app.linked && (
                <Button variant="outline" size="sm" loading={test.isPending} onClick={() => test.mutate(undefined, { onSuccess: () => toast.success(t('msg.testSent')) })}>
                  <Send /> {t('msg.test')}
                </Button>
              )}
              {full && (
                <Button variant="ghost" size="sm" loading={restart.isPending} onClick={() => restart.mutate(undefined, { onSuccess: (r) => (r.ok ? toast.success(t('msg.restarted')) : toast.error(t('msg.restartFailed'))) })}>
                  <RotateCw /> {t('msg.restart')}
                </Button>
              )}
            </div>
          )}
        </div>
      )}
      {full && started && (
        <div className="border-t pt-4">
          <h4 className="mb-1 text-sm font-semibold">{t('msg.options')}</h4>
          <AppOptions app={app} />
        </div>
      )}
      {full && started && (
        <div className="border-t pt-4">
          <Button
            variant="destructive"
            size="sm"
            loading={remove.isPending}
            onClick={async () => {
              if (await confirm({ title: t('msg.removeConfirm', { app: app.name }), description: t('msg.removeDesc'), destructive: true, confirmText: t('msg.remove') }))
                remove.mutate(undefined, { onSuccess: () => toast.success(t('msg.removed', { app: app.name })) })
            }}
          >
            <Trash2 /> {t('msg.remove')}
          </Button>
        </div>
      )}
    </div>
  )
}
