// The blocks of the Local models page (LocalModelsPage.tsx): the address and the default key, the keys, the engines, a
// list of models, the request that tries a kind, and "Ask a session" (installing an engine, adding or removing a model is a session's job: a draft
// opens in system/harness with the machine and what the scan found).
import * as React from 'react'
import { Link, useNavigate } from 'react-router'
import { Copy, Eye, EyeOff, KeyRound, MessageSquarePlus, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useLang, useT } from '@/i18n'
import { fetchLocalKey, useLocalBackends, useNewDefaultLocalKey, useNewLocalKey, useRevokeLocalKey } from '@/lib/queries'
import type { LocalKind, LocalModel, LocalModelsStatus } from '@/lib/types'
import { fmtBytes, fmtRelative } from '@/lib/format'
import { cn, copyTextLater } from '@/lib/utils'
import { Badge, Button, CodeBlock, CopyButton, Input, confirm, toast } from '@/components/ui'
import { Callout } from '@/features/common'
import { draftUrl } from '@/features/agents/EditWithClaude'
import { SettingsCard } from '@/pages/settings/sections/ui'
import { useHarnessTopic } from '@/pages/settings/sections/harnessTopic'

/** The request that tries a model of `kind` at the gateway (`k`: the key, or $LOCAL_MODELS_API_KEY). */
export function sampleRequest(url: string, kind: LocalKind, model: string, k: string) {
  const head = (path: string) => `curl ${url}/${path} \\\n  -H "Authorization: Bearer ${k}"`
  const json = (path: string, body: object) => `${head(path)} \\\n  -H "Content-Type: application/json" \\\n  -d '${JSON.stringify(body)}'`
  switch (kind) {
    case 'image':
      return json('images/generations', { model, prompt: 'a lighthouse at dawn', size: '512x512' })
    case 'embeddings':
      return json('embeddings', { model, input: 'Hello' })
    case 'transcript':
      return `${head('audio/transcriptions')} \\\n  -F model=${model} \\\n  -F file=@recording.ogg`
    case 'tts':
      return `${json('audio/speech', { model, input: 'Hello', response_format: 'mp3' })} \\\n  --output hello.mp3`
    case 'vision':
      return json('chat/completions', {
        model,
        messages: [{ role: 'user', content: [{ type: 'text', text: 'What is in this image?' }, { type: 'image_url', image_url: { url: 'https://example.com/photo.jpg' } }] }],
      })
    default:
      return json('chat/completions', { model, messages: [{ role: 'user', content: 'Hello' }] })
  }
}

/** "Try it" on a tab: the request for one of its models, with the default key's name. */
export function Example({ st, kind, model }: { st: LocalModelsStatus; kind: LocalKind; model: string }) {
  const t = useT()
  return (
    <SettingsCard title={t('local.example.title')} description={t('local.example.desc', { name: st.vault_key })}>
      <CodeBlock code={sampleRequest(st.url || st.local_url, kind, model, `$${st.vault_key}`)} language="bash" />
    </SettingsCard>
  )
}

export function Access({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const [read, setKey] = React.useState('')
  const [shown, setShown] = React.useState(false)
  const renew = useNewDefaultLocalKey()
  const def = st.keys?.find((k) => k.default)
  // the key read before is kept only while it is still the default one (its last 4 characters are the hint): a key
  // renewed or replaced elsewhere is never shown nor copied
  const key = read && def && read.endsWith(def.hint) ? read : ''
  const url = st.url || st.local_url
  const load = async () => {
    const v = key || (await fetchLocalKey()).value
    setKey(v)
    return v
  }
  // "Copy the key": read and copied in the same click (Safari copies only during the click: handed the promise)
  const copyKey = async () => {
    if (await copyTextLater(load())) toast.success(t('local.access.copied'))
  }
  const masked = def ? `hm-local-••••••••••••${def.hint}` : ''
  const textModel = st.models?.find((m) => m.kind === 'text')?.id || 'llama3.2:3b'
  const sample = (k: string) => sampleRequest(url, 'text', textModel, k)
  return (
    <SettingsCard title={t('local.access.title')} description={t('local.access.desc')}>
      <div className="grid grid-cols-1 gap-4" data-testid="local-models-access">
        {!st.url && <Callout tone="warning" title={t('local.access.noUrl')}><Link className="underline" to="/settings/general">{t('local.access.noUrlLink')}</Link></Callout>}
        <Field label={t('local.access.url')} value={url} testid="local-models-url" />
        {st.url && <Field label={t('local.access.localUrl')} hint={t('local.access.localUrlHint')} value={st.local_url} />}
        <div className="grid min-w-0 grid-cols-1 gap-1.5">
          <div className="text-[13px] font-medium">{t('local.access.key')}</div>
          <div className="flex flex-wrap items-center gap-2">
            <code className="min-w-0 flex-1 truncate rounded-md border bg-sunken px-2.5 py-1.5 font-mono text-[12.5px]" data-testid="local-models-key">
              {shown && key ? key : masked || t('local.access.noKey')}
            </code>
            {def && (
              <>
                <Button size="sm" variant="outline" onClick={async () => { if (!shown) await load(); setShown(!shown) }} aria-label={shown ? t('local.access.hide') : t('local.access.show')}>
                  {shown ? <EyeOff /> : <Eye />}
                </Button>
                <CopyButton text={() => key} label={t('local.access.copy')} className={key ? '' : 'hidden'} />
                {!key && <Button size="sm" variant="outline" onClick={() => void copyKey()}><Copy /> {t('local.access.load')}</Button>}
              </>
            )}
            <Button size="sm" variant="ghost" disabled={renew.isPending} onClick={async () => {
              if (def && !(await confirm({ title: t('local.access.renewTitle'), description: t('local.access.renewDesc'), destructive: true }))) return
              const r = await renew.mutateAsync()
              setKey(r.value)
              setShown(true)
            }}>
              <RefreshCw /> {t('local.access.renew')}
            </Button>
          </div>
          <p className="text-[12px] text-muted-foreground">{t('local.access.vault', { name: st.vault_key })}</p>
        </div>
        <div className="grid min-w-0 grid-cols-1 gap-1.5">
          <div className="text-[13px] font-medium">{t('local.access.example')}</div>
          <CodeBlock code={sample(shown && key ? key : '$LOCAL_MODELS_API_KEY')} language="bash" />
          <p className="text-[12px] text-muted-foreground">{t('local.access.clients', { url, base: url.replace(/\/v1$/, '') })}</p>
        </div>
        <div className="grid min-w-0 grid-cols-1 gap-1.5" data-testid="local-models-how">
          <div className="text-[13px] font-medium">{t('local.access.howTitle')}</div>
          <ul className="grid list-disc gap-1 pl-5 text-[12.5px] text-muted-foreground">
            <li>{t('local.access.how1', { url })}</li>
            <li>{t('local.access.how2')}</li>
            <li>{t('local.access.how3')}</li>
          </ul>
        </div>
      </div>
    </SettingsCard>
  )
}

function Field({ label, hint, value, testid }: { label: string; hint?: string; value: string; testid?: string }) {
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1.5">
      <div className="text-[13px] font-medium">{label}</div>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded-md border bg-sunken px-2.5 py-1.5 font-mono text-[12.5px]" data-testid={testid}>{value}</code>
        <CopyButton text={value} />
      </div>
      {hint && <p className="text-[12px] text-muted-foreground">{hint}</p>}
    </div>
  )
}

/** The request a session gets from this page: the machine, what the scan found, then what to do (skill
 *  maxxing-local-models has the rules: engines on 127.0.0.1 only, as a service, checked with `maxxing local-models`). */
export function sessionPrompt(st: LocalModelsStatus, ask: string) {
  const m = st.machine
  const found = (st.servers || []).filter((s) => s.ok).map((s) => `${s.source} (${s.count})`).join(', ') || 'none'
  return [
    ask,
    '',
    `Context (Local models page, skill maxxing-local-models): this server has ${m?.ram_gb ?? '?'} GB of memory, ${m?.cpus ?? '?'} processor cores, ${m?.gpu ? 'a graphics card' : 'no graphics card'} (${m?.os ?? 'linux'}).`,
    `Model servers found now: ${found}. Models: ${(st.models || []).map((x) => `${x.id} [${x.kind}]`).join(', ') || 'none'}.`,
    'Pick the engine and the model that suit this machine, keep the engine on 127.0.0.1 as a service, and check the result with `maxxing local-models status`.',
  ].join('\n')
}

/** "Ask a session": the requests of this tab (each opens a session draft with the context), or any other request. */
export function AskSession({ st, title, description, asks, testid }: { st: LocalModelsStatus; title: string; description: string; asks: string[]; testid: string }) {
  const t = useT()
  const navigate = useNavigate()
  const topic = useHarnessTopic()
  const open = (ask: string) => navigate(draftUrl(topic, sessionPrompt(st, ask)))
  return (
    <SettingsCard title={title} description={description}>
      <div className="flex flex-wrap gap-2" data-testid={testid}>
        {asks.map((a) => (
          <Button key={a} size="sm" variant="outline" className="h-auto min-h-8 max-w-full whitespace-normal py-1.5 text-left" onClick={() => open(a)}>
            <MessageSquarePlus /> {a}
          </Button>
        ))}
        <Button size="sm" variant="ghost" onClick={() => open('')}>
          <MessageSquarePlus /> {t('local.ask.other')}
        </Button>
      </div>
    </SettingsCard>
  )
}

/** Suggestions: models that suit this kind, with their size and whether this server's memory holds them; "Install"
 *  opens a session draft that names the model (the session may adjust it if it changed). */
export function Suggestions({ st, kinds }: { st: LocalModelsStatus; kinds: string[] }) {
  const t = useT()
  const navigate = useNavigate()
  const topic = useHarnessTopic()
  const list = (st.suggestions || []).filter((x) => kinds.includes(x.kind))
  if (!list.length) return null
  return (
    <SettingsCard title={t('local.sugg.title')} description={t('local.sugg.desc', { ram: st.machine?.ram_gb ?? '?' })}>
      <div className="divide-y" data-testid="local-suggestions">
        {list.map((x) => (
          <div key={x.name} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
            <span className="font-mono text-[13px]">{x.name}</span>
            <Badge variant="muted">{t(`local.use.${x.use}` as 'local.use.chat')}</Badge>
            <span className="flex-1 text-[12px] text-muted-foreground">{fmtBytes(x.gb * 1024 ** 3)} · {x.engine}</span>
            {x.installed ? (
              <Badge variant="success">{t('local.sugg.installed')}</Badge>
            ) : (
              <>
                {!x.fits && <Badge variant="warning">{t('local.sugg.tooBig')}</Badge>}
                <Button size="sm" variant={x.fits ? 'outline' : 'ghost'} onClick={() => navigate(draftUrl(topic, sessionPrompt(st, t('local.sugg.ask', { name: x.name, gb: x.gb, engine: x.engine }))))}>
                  <MessageSquarePlus /> {t('local.sugg.install')}
                </Button>
              </>
            )}
          </div>
        ))}
      </div>
    </SettingsCard>
  )
}

/** The models of one kind; removing one goes through a session too. `codeFilter`: the "All / Code" switch (text). */
export function Models({ st, models, title, empty, codeFilter }: { st: LocalModelsStatus; models: LocalModel[]; title: string; empty: string; codeFilter?: boolean }) {
  const t = useT()
  const navigate = useNavigate()
  const topic = useHarnessTopic()
  const [code, setCode] = React.useState(false)
  const canFilter = codeFilter && models.some((m) => m.code) && models.some((m) => !m.code)
  const list = canFilter && code ? models.filter((m) => m.code) : models
  return (
    <SettingsCard
      title={models.length ? `${title} · ${models.length}` : title}
      actions={canFilter ? (
        <div className="flex gap-1" role="group">
          {[false, true].map((c) => (
            <Button key={String(c)} size="sm" variant="ghost" aria-pressed={code === c} className={cn(code === c && 'bg-accent text-foreground')} onClick={() => setCode(c)}>
              {c ? t('local.use.code') : t('local.models.all')}
            </Button>
          ))}
        </div>
      ) : undefined}
    >
      {list.length ? (
        <div className="divide-y" data-testid="local-models-list">
          {list.map((m) => (
            <div key={m.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
              <span className="min-w-0 font-mono text-[13px] [overflow-wrap:anywhere]">{m.id}</span>
              <Badge variant="muted">{m.source}</Badge>
              {m.code && <Badge variant="muted">{t('local.use.code')}</Badge>}
              {m.used && <Badge variant="outline">{t('local.models.used')}</Badge>}
              {m.loaded && <Badge variant="success">{t('local.models.loaded')}</Badge>}
              <span className="flex-1 text-[12px] text-muted-foreground">
                {[m.params, m.quant, m.size ? fmtBytes(m.size) : '', m.voices ? t('local.models.voices', { count: m.voices.length }) : ''].filter(Boolean).join(' · ')}
              </span>
              <Button size="sm" variant="ghost" aria-label={t('local.models.remove')} title={t('local.models.remove')}
                onClick={() => navigate(draftUrl(topic, sessionPrompt(st, t('local.ask.remove', { name: m.id, source: m.source }))))}>
                <Trash2 />
              </Button>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-[13px] text-muted-foreground">{empty}</p>
      )}
    </SettingsCard>
  )
}

/** Where the models run: Harness itself (its voice models), the engines found here, the machines added by hand. */
export function Engines({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const save = useLocalBackends()
  const [url, setUrl] = React.useState('')
  const others = st.servers!
  return (
    <SettingsCard title={t('local.engines.title')} description={t('local.engines.desc')}>
      <div className="grid gap-3">
        {others.length > 0 && (
          <div className="divide-y">
            {others.map((s) => (
              <div key={s.source + s.base} className="flex flex-wrap items-center gap-3 py-2 text-[13px]">
                <span className="grid min-w-0 flex-1 gap-0.5">
                  <span className={cn('[overflow-wrap:anywhere]', s.added ? 'font-mono' : 'font-medium')}>{s.added ? s.base : s.source === 'Harness' ? t('local.engines.harness') : s.source}</span>
                  {!s.added && s.base && <span className="font-mono text-[12px] text-muted-foreground [overflow-wrap:anywhere]">{s.base}</span>}
                </span>
                {s.ok ? <Badge variant="success">{t('local.engines.models', { count: s.count })}</Badge> : <Badge variant="warning">{t('local.engines.down')}</Badge>}
                {s.added && (
                  <Button size="sm" variant="ghost" aria-label={t('local.engines.remove')} disabled={save.isPending} onClick={() => save.mutate(st.backends!.filter((b) => b !== s.base))}><Trash2 /></Button>
                )}
              </div>
            ))}
          </div>
        )}
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => {
          e.preventDefault()
          if (url.trim() && !save.isPending) save.mutate([...st.backends!, url.trim()], { onSuccess: () => setUrl('') })
        }}>
          <Input className="max-w-sm font-mono" placeholder="http://100.64.0.2:11434" value={url} onChange={(e) => setUrl(e.target.value)} aria-label={t('local.engines.add')} />
          <Button size="sm" variant="outline" type="submit" disabled={!url.trim() || save.isPending}><Plus /> {t('local.engines.add')}</Button>
        </form>
      </div>
    </SettingsCard>
  )
}

export function Keys({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const lang = useLang()
  const create = useNewLocalKey()
  const revoke = useRevokeLocalKey()
  const [name, setName] = React.useState('')
  const [fresh, setFresh] = React.useState<{ id: string; name: string; value: string } | null>(null)
  // a key just made, then revoked: its value is no longer shown (once listed: the list may not have it yet at first)
  const freshListed = React.useRef(false)
  const listed = !!fresh && !!st.keys?.some((k) => k.id === fresh.id)
  if (listed) freshListed.current = true
  if (fresh && !listed && freshListed.current) {
    freshListed.current = false
    setFresh(null)
  }
  return (
    <SettingsCard title={t('local.keys.title')} description={t('local.keys.desc')}>
      <div className="grid gap-3">
        {fresh && (
          <Callout tone="success" title={t('local.keys.once', { name: fresh.name })}>
            <div className="flex items-center gap-2">
              <code className="min-w-0 flex-1 truncate font-mono text-[12.5px]">{fresh.value}</code>
              <CopyButton text={fresh.value} />
            </div>
          </Callout>
        )}
        <div className="divide-y" data-testid="local-models-keys">
          {st.keys!.map((k) => (
            <div key={k.id} className="flex flex-wrap items-center gap-3 py-2 text-[13px]">
              <KeyRound className="size-4 text-muted-foreground" />
              <span className="font-medium">{k.name}</span>
              <code className="font-mono text-[12px] text-muted-foreground">…{k.hint}</code>
              {k.default && <Badge variant="muted">{t('local.keys.default')}</Badge>}
              <span className="flex-1 text-[12px] text-muted-foreground">
                {k.last_used ? t('local.keys.used', { ago: fmtRelative(k.last_used, lang) }) : t('local.keys.never')}
              </span>
              {!k.default && (
                <Button size="sm" variant="ghost" aria-label={t('local.keys.revoke')} onClick={async () => {
                  if (await confirm({ title: t('local.keys.revokeTitle', { name: k.name }), destructive: true })) revoke.mutate(k.id)
                }}>
                  <Trash2 />
                </Button>
              )}
            </div>
          ))}
        </div>
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => {
          e.preventDefault()
          create.mutate({ name: name.trim() }, { onSuccess: (r) => { freshListed.current = false; setFresh({ id: r.key.id, name: r.key.name, value: r.value }); setName('') } })
        }}>
          <Input className="max-w-xs" placeholder={t('local.keys.namePh')} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} aria-label={t('local.keys.name')} />
          <Button size="sm" variant="outline" type="submit" disabled={!name.trim() || create.isPending}><Plus /> {t('local.keys.new')}</Button>
        </form>
      </div>
    </SettingsCard>
  )
}
