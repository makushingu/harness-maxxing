// Settings -> Local models (/settings/local-models): the switch, the address and the default API key to use the models
// from anywhere (with examples), the models found on this server (Ollama and other OpenAI-compatible servers), "Add a
// model" (Ollama library), installing Ollama, the servers added by hand and the other keys.
import * as React from 'react'
import { Link } from 'react-router'
import { LocalModelsFeature } from './LocalModelsFeature'
import { Copy, Download, Eye, EyeOff, KeyRound, Plus, RefreshCw, Trash2 } from 'lucide-react'
import { useLang, useT } from '@/i18n'
import {
  fetchLocalKey, useDeleteModel, useInstallOllama, useLocalBackends, useLocalModels, useNewDefaultLocalKey, useNewLocalKey,
  usePullModel, useRevokeLocalKey, useSettings,
} from '@/lib/queries'
import type { LocalModelsStatus } from '@/lib/types'
import { fmtBytes, fmtRelative } from '@/lib/format'
import { Badge, Button, CodeBlock, CopyButton, Input, Skeleton, confirm } from '@/components/ui'
import { Callout } from '@/features/common'
import { SectionStack, SettingsCard } from '@/pages/settings/sections/ui'

export function LocalModelsSettingsSection() {
  const { data: s } = useSettings()
  const on = !!s?.local_models_feature
  const [fast, setFast] = React.useState(false)
  const { data: st } = useLocalModels(on, fast ? 2000 : 30000)
  const busy = !!st?.install?.running || Object.values(st?.pulls || {}).some((p) => !p.done)
  React.useEffect(() => setFast(busy), [busy])
  if (!on) return <SectionStack><LocalModelsFeature /></SectionStack>
  if (!st?.models) return <SectionStack><LocalModelsFeature /><Skeleton className="h-40" /></SectionStack>
  return (
    <SectionStack>
      <LocalModelsFeature />
      <Access st={st} />
      <Models st={st} />
      <Servers st={st} />
      <Keys st={st} />
    </SectionStack>
  )
}

function Access({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const [key, setKey] = React.useState('')
  const [shown, setShown] = React.useState(false)
  const renew = useNewDefaultLocalKey()
  const def = st.keys?.find((k) => k.default)
  const url = st.url || st.local_url
  const load = async () => {
    const v = key || (await fetchLocalKey()).value
    setKey(v)
    return v
  }
  const masked = def ? `hm-local-••••••••••••${def.hint}` : ''
  const sample = (k: string) =>
    `curl ${url}/chat/completions \\\n  -H "Authorization: Bearer ${k}" \\\n  -H "Content-Type: application/json" \\\n  -d '{"model": "${st.models?.[0]?.id || 'llama3.2:3b'}", "messages": [{"role": "user", "content": "Hello"}]}'`
  return (
    <SettingsCard title={t('local.access.title')} description={t('local.access.desc')}>
      <div className="grid gap-4" data-testid="local-models-access">
        {!st.url && <Callout tone="warning" title={t('local.access.noUrl')}><Link className="underline" to="/settings/general">{t('local.access.noUrlLink')}</Link></Callout>}
        <Field label={t('local.access.url')} value={url} testid="local-models-url" />
        {st.url && <Field label={t('local.access.localUrl')} hint={t('local.access.localUrlHint')} value={st.local_url} />}
        <div className="grid gap-1.5">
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
                {!key && <Button size="sm" variant="outline" onClick={() => void load()}><Copy /> {t('local.access.load')}</Button>}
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
        <div className="grid gap-1.5">
          <div className="text-[13px] font-medium">{t('local.access.example')}</div>
          <CodeBlock code={sample(shown && key ? key : '$LOCAL_MODELS_API_KEY')} language="bash" />
          <p className="text-[12px] text-muted-foreground">{t('local.access.clients', { url, base: url.replace(/\/v1$/, '') })}</p>
        </div>
      </div>
    </SettingsCard>
  )
}

function Field({ label, hint, value, testid }: { label: string; hint?: string; value: string; testid?: string }) {
  return (
    <div className="grid gap-1.5">
      <div className="text-[13px] font-medium">{label}</div>
      <div className="flex items-center gap-2">
        <code className="min-w-0 flex-1 truncate rounded-md border bg-sunken px-2.5 py-1.5 font-mono text-[12.5px]" data-testid={testid}>{value}</code>
        <CopyButton text={value} />
      </div>
      {hint && <p className="text-[12px] text-muted-foreground">{hint}</p>}
    </div>
  )
}

function Models({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const del = useDeleteModel()
  const [adding, setAdding] = React.useState(false)
  const o = st.ollama!
  const pulls = Object.entries(st.pulls || {})
  return (
    <SettingsCard
      title={st.models!.length ? t('local.models.count', { count: st.models!.length }) : t('local.models.title')}
      description={st.machine && !st.machine.gpu ? t('local.models.noGpu', { ram: st.machine.ram_gb }) : undefined}
      actions={o.running ? <Button size="sm" onClick={() => setAdding(!adding)} data-testid="local-models-add"><Plus /> {t('local.models.add')}</Button> : undefined}
    >
      <div className="grid gap-3">
        {!o.installed && <Install st={st} />}
        {o.installed && !o.running && <Callout tone="warning" title={t('local.ollama.stopped')}><code className="font-mono text-[12px]">systemctl start ollama</code></Callout>}
        {adding && o.running && <AddModel st={st} onDone={() => setAdding(false)} />}
        {pulls.map(([name, p]) => (
          <div key={name} className="flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-[13px]">
            <Download className="size-4 text-muted-foreground" />
            <span className="font-mono">{name}</span>
            {p.error ? <Badge variant="destructive">{p.error}</Badge> : p.done ? <Badge variant="success">{t('local.pull.done')}</Badge> : (
              <span className="text-muted-foreground tabular-nums">{p.status}{p.total ? ` · ${Math.floor((p.completed * 100) / p.total)} %` : ''}</span>
            )}
          </div>
        ))}
        {st.models!.length ? (
          <div className="divide-y" data-testid="local-models-list">
            {st.models!.map((m) => (
              <div key={m.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2.5">
                <span className="min-w-0 font-mono text-[13px] [overflow-wrap:anywhere]">{m.id}</span>
                <Badge variant="muted">{m.source}</Badge>
                {m.loaded && <Badge variant="success">{t('local.models.loaded')}</Badge>}
                <span className="flex-1 text-[12px] text-muted-foreground">{[m.params, m.quant, m.size ? fmtBytes(m.size) : ''].filter(Boolean).join(' · ')}</span>
                {m.removable && (
                  <Button size="sm" variant="ghost" aria-label={t('local.models.remove')} onClick={async () => {
                    if (await confirm({ title: t('local.models.removeTitle', { name: m.id }), description: t('local.models.removeDesc'), destructive: true })) del.mutate(m.id)
                  }}>
                    <Trash2 />
                  </Button>
                )}
              </div>
            ))}
          </div>
        ) : o.running ? <p className="text-[13px] text-muted-foreground">{t('local.models.none')}</p> : null}
      </div>
    </SettingsCard>
  )
}

function Install({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const install = useInstallOllama()
  const [manual, setManual] = React.useState(false)
  const i = st.install!
  return (
    <Callout tone="info" title={t('local.ollama.missing')}>
      <div className="grid gap-2">
        <p>{t('local.ollama.missingDesc')}</p>
        {i.running ? (
          <p className="text-muted-foreground">{t('local.ollama.installing')}</p>
        ) : (
          <div>
            <Button size="sm" disabled={install.isPending} onClick={async () => setManual(!!(await install.mutateAsync()).manual)} data-testid="local-models-install">
              <Download /> {t('local.ollama.install')}
            </Button>
          </div>
        )}
        {(manual || i.error) && (
          <>
            {i.error && <p className="text-destructive">{i.error}</p>}
            <p>{t('local.ollama.manual')}</p>
            <CodeBlock code={st.machine?.os === 'darwin' ? i.download : i.command} language="bash" />
          </>
        )}
        {i.log && <CodeBlock code={i.log} />}
      </div>
    </Callout>
  )
}

function AddModel({ st, onDone }: { st: LocalModelsStatus; onDone: () => void }) {
  const t = useT()
  const pull = usePullModel()
  const [name, setName] = React.useState('')
  const have = new Set(st.models!.map((m) => m.id.replace(/:latest$/, '')))
  const go = (n: string) => pull.mutate(n.trim(), { onSuccess: onDone })
  return (
    <div className="grid gap-3 rounded-lg border p-3">
      <div className="flex flex-wrap gap-2">
        {st.suggestions!.filter((s) => !have.has(s.name)).map((s) => (
          <Button key={s.name} size="sm" variant="outline" disabled={!s.fits || pull.isPending} onClick={() => go(s.name)} title={s.fits ? '' : t('local.add.tooBig')}>
            <span className="font-mono">{s.name}</span>
            <span className="text-muted-foreground">{t(`local.use.${s.use}` as 'local.use.chat')} · {s.gb} GB</span>
          </Button>
        ))}
      </div>
      <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => { e.preventDefault(); if (name.trim()) go(name) }}>
        <Input className="max-w-xs font-mono" placeholder="qwen3:14b" value={name} onChange={(e) => setName(e.target.value)} aria-label={t('local.add.name')} />
        <Button size="sm" type="submit" disabled={!name.trim() || pull.isPending}><Download /> {t('local.add.pull')}</Button>
        <a className="text-[12px] text-muted-foreground underline" href={st.library} target="_blank" rel="noreferrer">{t('local.add.library')}</a>
      </form>
    </div>
  )
}

function Servers({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const save = useLocalBackends()
  const [url, setUrl] = React.useState('')
  const others = st.servers!.filter((s) => s.source !== 'Ollama')
  return (
    <SettingsCard title={t('local.servers.title')} description={t('local.servers.desc')}>
      <div className="grid gap-3">
        {others.length > 0 && (
          <div className="divide-y">
            {others.map((s) => (
              <div key={s.base} className="flex flex-wrap items-center gap-3 py-2 text-[13px]">
                <span className="min-w-0 flex-1 font-mono [overflow-wrap:anywhere]">{s.added ? s.base : s.source}</span>
                {s.ok ? <Badge variant="success">{t('local.servers.models', { count: s.count })}</Badge> : <Badge variant="warning">{t('local.servers.down')}</Badge>}
                {s.added && (
                  <Button size="sm" variant="ghost" aria-label={t('local.servers.remove')} onClick={() => save.mutate(st.backends!.filter((b) => b !== s.base))}><Trash2 /></Button>
                )}
              </div>
            ))}
          </div>
        )}
        <form className="flex flex-wrap items-center gap-2" onSubmit={(e) => {
          e.preventDefault()
          if (url.trim()) save.mutate([...st.backends!, url.trim()], { onSuccess: () => setUrl('') })
        }}>
          <Input className="max-w-sm font-mono" placeholder="http://100.64.0.2:11434" value={url} onChange={(e) => setUrl(e.target.value)} aria-label={t('local.servers.add')} />
          <Button size="sm" variant="outline" type="submit" disabled={!url.trim() || save.isPending}><Plus /> {t('local.servers.add')}</Button>
        </form>
      </div>
    </SettingsCard>
  )
}

function Keys({ st }: { st: LocalModelsStatus }) {
  const t = useT()
  const lang = useLang()
  const create = useNewLocalKey()
  const revoke = useRevokeLocalKey()
  const [name, setName] = React.useState('')
  const [fresh, setFresh] = React.useState<{ name: string; value: string } | null>(null)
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
          create.mutate({ name: name.trim() }, { onSuccess: (r) => { setFresh({ name: r.key.name, value: r.value }); setName('') } })
        }}>
          <Input className="max-w-xs" placeholder={t('local.keys.namePh')} value={name} maxLength={60} onChange={(e) => setName(e.target.value)} aria-label={t('local.keys.name')} />
          <Button size="sm" variant="outline" type="submit" disabled={!name.trim() || create.isPending}><Plus /> {t('local.keys.new')}</Button>
        </form>
      </div>
    </SettingsCard>
  )
}
