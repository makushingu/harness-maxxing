// Settings -> Engine (/settings/engine): ONE active engine for the whole of Harness. The line "Active engine", one
// tile per engine to LOOK at it and set it up (a tile never switches anything), the button that switches all of
// Harness (with what it would refuse), then the same blocks for every engine: state, models, its own settings.
// `?engine=<id>` opens that engine's panel.
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { Check, Columns3, Download, Minus, Plus, X } from 'lucide-react'
import { tDyn, useT, type TKey } from '@/i18n'
import { api } from '@/lib/api'
import { useCancelEngineLogin, useEngineCatalog, useEngineLogin, useEngines, useInstallEngine, useSaveEngines, useStartEngineLogin } from '@/lib/queries'
import { useQueryClient } from '@tanstack/react-query'
import type { Engine, EngineImpact } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Badge, Button, confirm, Skeleton, Spinner } from '@/components/ui'
import { Combobox } from '@/components/ui/combobox'
import { Callout, SettingRow } from '@/features/common'
import { ENGINE_UI } from '@/engines'
import { SectionStack, SettingsCard } from '@/pages/settings/sections/ui'
import { EngineLogo } from '@/engines/EngineLogo'
import { FallbackCard } from './FallbackCard'
import { ProvidersSettingsSection } from './ProvidersSettings'
import { isBeta, WhatChanges } from './WhatChanges'

const COMPARE = 'compare'

export function EngineSettingsSection() {
  const t = useT()
  const { data: st } = useEngines()
  const [params, setParams] = useSearchParams()
  if (!st) return <Skeleton className="h-40" />
  const active = st.engines.find((e) => e.id === st.active) || st.engines[0]
  const compare = params.get('engine') === COMPARE          // the last tab: the matrix, out of the engines' own panels
  const shown = st.engines.find((e) => e.id === params.get('engine')) || active
  const pick = (id: string) => setParams((p) => { p.set('engine', id); return p }, { replace: true })
  return (
    <SectionStack>
      <SettingsCard title={t('engines.active.title')} description={t('engines.active.desc')}>
        <div className="flex flex-wrap items-center gap-2 text-sm" data-testid="engines-active">
          <EngineLogo id={active.id} label={active.label} />
          <span className="text-base font-semibold">{active.label}</span>
          <StatusBadge e={active} />
          {active.settings.model && <span className="truncate font-mono text-xs text-muted-foreground">{active.settings.model}</span>}
        </div>
        {/* one tile per engine to LOOK at it (a tile never switches anything); the "Show me" of the engines
            (What's new) spotlights them */}
        <div className="mt-4 flex items-center justify-between gap-2">
          <p className="text-xs font-medium uppercase tracking-wide text-muted-foreground">{t('engines.choose')}</p>
          <Button size="sm" variant={compare ? 'secondary' : 'ghost'} onClick={() => pick(compare ? shown.id : COMPARE)} aria-pressed={compare} data-testid="engine-tab-compare">
            <Columns3 /> {t('engines.compare')}
          </Button>
        </div>
        <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-5" role="tablist" aria-label={t('engines.choose')} data-tour="engines">
          {st.engines.map((e) => {
            const on = !compare && e.id === shown.id
            return (
              <button
                key={e.id}
                type="button"
                role="tab"
                aria-selected={on}
                onClick={() => pick(e.id)}
                data-testid={`engine-tab-${e.id}`}
                className={cn(
                  'grid min-w-0 gap-1 rounded-lg border p-2.5 text-left transition-colors hover:bg-fill-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                  on ? 'border-primary bg-fill-1 ring-1 ring-primary' : 'border-border',
                  e.status === 'planned' && 'opacity-60',
                )}
              >
                <span className="flex min-w-0 items-center gap-2">
                  <EngineLogo id={e.id} label={e.label} className="size-6" />
                  <span className="grid min-w-0">
                    <span className="truncate text-sm font-medium">{e.label}</span>
                    <span className="truncate text-xs text-muted-foreground">{e.vendor}</span>
                  </span>
                </span>
                <span className="flex min-w-0 items-center justify-between gap-1.5">
                  <TileState e={e} active={e.id === st.active} />
                  {isBeta(e) && <span className="shrink-0 rounded bg-warning/15 px-1 text-[10px] font-medium uppercase text-warning">{t('engines.status.beta')}</span>}
                </span>
              </button>
            )
          })}
        </div>
      </SettingsCard>
      {compare ? <Matrix /> : <Panel key={shown.id} e={shown} active={active} />}
      <FallbackCard />
    </SectionStack>
  )
}

/** What a tile says of its engine: the active one, ready to switch to, to set up, or not installed. */
function TileState({ e, active }: { e: Engine; active: boolean }) {
  const t = useT()
  const [dot, text] = active
    ? ['bg-primary', t('engines.isActive')]
    : e.status === 'planned'
      ? ['bg-muted-foreground/40', t('engines.status.planned')]
      : e.ready
        ? ['bg-success', t('engines.tile.ready')]
        : e.pinned && !e.installed
          ? ['bg-muted-foreground/40', t('engines.tile.missing')]
          : ['bg-warning', t('engines.tile.setup')]
  return (
    <span className={cn('flex min-w-0 items-center gap-1.5 text-xs', active ? 'font-medium text-primary' : 'text-muted-foreground')}>
      <span className={cn('size-1.5 shrink-0 rounded-full', dot)} /> <span className="truncate">{text}</span>
    </span>
  )
}

function StatusBadge({ e }: { e: Engine }) {
  const t = useT()
  return <Badge variant={e.status === 'ready' ? 'success' : isBeta(e) ? 'warning' : 'muted'}>{t(`engines.status.${isBeta(e) ? 'beta' : e.status}` as TKey)}</Badge>
}

function needsText(t: ReturnType<typeof useT>, e: Engine): string {
  return e.needs.map((n) => t(`engines.needs.${n}` as TKey)).join(', ')
}

/** The switch of the whole of Harness, after a confirmation that says what the engine would refuse. */
function SwitchButton({ e, active }: { e: Engine; active: Engine }) {
  const t = useT()
  const save = useSaveEngines()
  const [busy, setBusy] = React.useState(false)
  if (e.id === active.id) return <Badge variant="success" data-testid="engine-is-active">{t('engines.isActive')}</Badge>
  const go = async () => {
    setBusy(true)
    let imp: EngineImpact | null = null
    try {
      imp = await api.get<EngineImpact>(`/api/engines/${encodeURIComponent(e.id)}/impact`)
    } catch {
      imp = null
    }
    setBusy(false)
    const refused: string[] = []
    if (imp?.plan_sessions) refused.push(t('engines.switch.plan', { count: imp.plan_sessions }))
    if (imp?.agents) refused.push(t('engines.switch.agents', { count: imp.agents, engine: e.label }))
    if (imp?.agents_boxed) refused.push(t('engines.switch.boxed', { count: imp.agents_boxed, engine: e.label }))
    if (imp?.modes.length) refused.push(t('engines.switch.modes', { modes: imp.modes.map((m) => tDyn(t, `engines.mode.${m}`, m)).join(', ') }))
    if (imp && !imp.aside) refused.push(t('engines.switch.aside'))
    const ok = await confirm({
      title: t('engines.switch.title', { engine: e.label }),
      description: (
        <span className="grid gap-2">
          <span>{t('engines.switch.desc', { engine: e.label, from: active.label })}</span>
          {isBeta(e) && <WhatChanges e={e} compact />}
          {/* /impact failed: say it, an empty list would read as "nothing refused" */}
          {!imp && <span className="text-warning">{t('engines.switch.unknown', { engine: e.label })}</span>}
          {refused.length > 0 && (
            <span className="grid gap-1">
              <span>{t('engines.switch.refused', { engine: e.label })}</span>
              <span className="grid gap-0.5 pl-3">
                {refused.map((r) => <span key={r}>· {r}</span>)}
              </span>
            </span>
          )}
        </span>
      ),
      confirmText: t('engines.switch.confirm'),
    })
    if (ok) save.mutate({ engine: e.id })
  }
  return (
    <Button size="sm" onClick={() => void go()} disabled={!e.ready} loading={busy || save.isPending} data-testid="engine-switch">
      {t('engines.switch', { engine: e.label })}
    </Button>
  )
}

/** The onboarding of an installation on another engine than Claude Code: that engine's panel (program, sign-in,
 * providers, models), then the keys of Settings -> Providers. */
export function ActiveEngineSetup() {
  const { data: st } = useEngines()
  if (!st) return <Skeleton className="h-40" />
  const active = st.engines.find((e) => e.id === st.active) || st.engines[0]
  return (
    <div className="grid gap-6">
      <Panel e={active} active={active} />
      {active.providers.some((p) => p.kind === 'key') && <ProvidersSettingsSection />}
    </div>
  )
}

/** One engine: the same blocks for all - state (program, sign-in, providers, the switch), models, its own settings. */
function Panel({ e, active }: { e: Engine; active: Engine }) {
  const t = useT()
  const install = useInstallEngine()
  const busy = install.isPending || e.installing
  const ui = ENGINE_UI[e.id]
  return (
    <div className="grid gap-6" data-testid={`engine-panel-${e.id}`}>
      <WhatChanges e={e} />
      <SettingsCard
        title={<span className="flex flex-wrap items-center gap-2"><EngineLogo id={e.id} label={e.label} />{e.label} <StatusBadge e={e} /></span>}
        description={t(`engines.about.${e.id}` as TKey)}
      >
        <div className="divide-y">
          {e.status !== 'planned' && (
            <SettingRow
              label={t('engines.switch.row')}
              description={e.id === active.id ? t('engines.switch.isActive') : e.ready ? t('engines.switch.ready') : t('engines.switch.notReady', { why: needsText(t, e) })}
            >
              <SwitchButton e={e} active={active} />
            </SettingRow>
          )}
          {e.pinned && (
            <SettingRow
              label={t('engines.install.row')}
              description={e.installed ? t('engines.install.installed', { v: String(e.installed), pin: e.pinned }) : t('engines.install.missing', { pin: e.pinned })}
            >
              {(!e.installed || e.installed !== e.pinned) && (
                <Button size="sm" variant="outline" onClick={() => install.mutate(e.id)} disabled={busy} data-testid="engines-install">
                  {busy ? <Spinner /> : <Download />} {t(busy ? 'engines.install.busy' : 'engines.install.btn')}
                </Button>
              )}
            </SettingRow>
          )}
          {e.providers.length > 0 && (
            <SettingRow label={t('engines.providers.row')} description={<Link to="/settings/providers" className="underline">{t('engines.providers.link')}</Link>}>
              <span className="flex flex-wrap justify-end gap-1.5">
                {e.providers.map((p) => (
                  <Badge key={p.id} variant={p.connected === false ? 'muted' : 'success'}>
                    {p.label}
                    {p.connected === false && ` · ${t(p.kind === 'subscription' ? 'engines.needs.signin' : 'engines.providers.off')}`}
                  </Badge>
                ))}
              </span>
            </SettingRow>
          )}
          {e.status === 'planned' && (
            <div className="py-3">
              <Callout tone="info">{t('engines.planned')}</Callout>
            </div>
          )}
          {e.login === 'device' && !!e.installed && <DeviceSignIn e={e} />}
        </div>
      </SettingsCard>
      {ui?.account && (
        <React.Suspense fallback={null}>
          <ui.account e={e} />
        </React.Suspense>
      )}
      {e.status !== 'planned' && <ModelsCard e={e} />}
      {ui?.settings && (
        <React.Suspense fallback={null}>
          <ui.settings e={e} />
        </React.Suspense>
      )}
    </div>
  )
}

/** Default model, small model, favourites: one picker for every engine, fed by its catalogue (its own models, then
 * those of the providers it may go through). */
function ModelsCard({ e }: { e: Engine }) {
  const t = useT()
  const save = useSaveEngines()
  const [wanted, setWanted] = React.useState(false)
  const { data: cat, isFetching } = useEngineCatalog(e.id, wanted)
  const patch = (p: { model?: string; small_model?: string; favorites?: string[] }) => save.mutate({ settings: { [e.id]: p } })
  const options = (withDefault: boolean) => () => {
    const out: { value: string; label: string; hint?: string }[] = withDefault ? [{ value: '', label: t('engines.models.own') }] : []
    for (const g of cat?.groups || []) {
      for (const m of g.models) {
        out.push({ value: m.id, label: m.id, hint: [g.label, m.free ? t('engines.model.free') : '', g.connected === false ? t('engines.providers.off') : ''].filter(Boolean).join(' · ') })
      }
    }
    if (!cat && isFetching) out.push({ value: '__loading__', label: t('engines.models.loading') })
    return out
  }
  const picker = (value: string, onChange: (v: string) => void, label: string, testid: string, withDefault = true) => (
    <div onPointerDown={() => setWanted(true)} onFocus={() => setWanted(true)} data-testid={testid}>
      <Combobox
        value={value}
        onChange={(v) => v !== '__loading__' && onChange(v)}
        options={options(withDefault)}
        labelOf={(v) => v || t('engines.models.own')}
        searchPlaceholder={t('engines.model.search')}
        contentClassName="w-[min(34rem,calc(100vw-2rem))]"
        aria-label={label}
        className="font-mono text-[13px] sm:max-w-md"
      />
    </div>
  )
  const favs = e.settings.favorites
  return (
    <SettingsCard title={t('engines.models.title')} description={t('engines.models.desc')}>
      <div className="grid gap-5" data-testid={`engine-models-${e.id}`}>
        <div className="grid gap-1.5">
          <span className="text-sm font-medium">{t('engines.models.default')}</span>
          {picker(e.settings.model, (v) => patch({ model: v }), t('engines.models.default'), 'engine-model-default')}
        </div>
        <div className="grid gap-1.5">
          <span className="text-sm font-medium">{t('engines.models.small')}</span>
          {picker(e.settings.small_model, (v) => patch({ small_model: v }), t('engines.models.small'), 'engine-model-small')}
          <p className="text-xs text-muted-foreground">{t('engines.models.smallHint')}</p>
        </div>
        <div className="grid gap-2">
          <span className="text-sm font-medium">{t('engines.models.favorites')}</span>
          <p className="text-xs text-muted-foreground">{t('engines.models.favoritesHint')}</p>
          {favs.length ? (
            <ul className="flex flex-wrap gap-1.5" data-testid="engine-favorites">
              {favs.map((f) => (
                <li key={f} className="inline-flex items-center gap-1 rounded-md border bg-fill-1 py-0.5 pr-0.5 pl-2 font-mono text-xs">
                  {f}
                  <button
                    type="button"
                    className="rounded p-0.5 text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
                    aria-label={t('engines.models.remove', { model: f })}
                    onClick={() => patch({ favorites: favs.filter((x) => x !== f) })}
                  >
                    <X className="size-3" />
                  </button>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-muted-foreground">{t('engines.models.none')}</p>
          )}
          <div onPointerDown={() => setWanted(true)} onFocus={() => setWanted(true)}>
            <Combobox
              value=""
              onChange={(v) => v && v !== '__loading__' && !favs.includes(v) && patch({ favorites: [...favs, v] })}
              options={options(false)}
              searchPlaceholder={t('engines.model.search')}
              contentClassName="w-[min(34rem,calc(100vw-2rem))]"
              aria-label={t('engines.models.add')}
              trigger={
                <Button size="sm" variant="outline" className="w-fit" data-testid="engine-favorite-add">
                  <Plus /> {t('engines.models.add')}
                </Button>
              }
            />
          </div>
        </div>
      </div>
    </SettingsCard>
  )
}

// The rows of the matrix, by group: a capability, where its values' texts are (`engines.val.*` by default). Every key
// of an engine's CAPS but its name, vendor and status (the column's heading) has a row (tests/test_engine_boundary.py).
type Row = { key: keyof Engine; label: TKey; val?: string }
const GROUPS: { title: TKey; rows: Row[] }[] = [
  { title: 'engines.group.account', rows: [
    { key: 'auth', label: 'engines.cap.auth' },
    { key: 'via', label: 'engines.cap.via' },
    { key: 'models', label: 'engines.cap.models' },
    { key: 'effort', label: 'engines.cap.effort' },
    { key: 'cost', label: 'engines.cap.cost' },
    { key: 'quotas', label: 'engines.cap.quotas' },
  ] },
  { title: 'engines.group.chat', rows: [
    { key: 'resume', label: 'engines.cap.resume' },
    { key: 'steer', label: 'engines.cap.steer' },
    { key: 'inject', label: 'engines.cap.inject' },
    { key: 'aside', label: 'engines.cap.aside' },
    { key: 'ask_user', label: 'engines.cap.ask_user' },
    { key: 'thinking', label: 'engines.cap.thinking' },
    { key: 'images', label: 'engines.cap.images' },
    { key: 'voice', label: 'engines.cap.voice' },
    { key: 'oneshot', label: 'engines.cap.oneshot' },
  ] },
  { title: 'engines.group.safety', rows: [
    { key: 'modes', label: 'engines.cap.modes', val: 'engines.mode' },
    { key: 'plan_mode', label: 'engines.cap.plan_mode' },
    { key: 'approvals', label: 'engines.cap.approvals' },
    { key: 'sandbox', label: 'engines.cap.sandbox' },
    { key: 'rules', label: 'engines.cap.rules' },
  ] },
  { title: 'engines.group.workspace', rows: [
    { key: 'memory', label: 'engines.cap.memory' },
    { key: 'skills', label: 'engines.cap.skills' },
    { key: 'mcp', label: 'engines.cap.mcp' },
    { key: 'agents', label: 'engines.cap.agents' },
    { key: 'subagents', label: 'engines.cap.subagents' },
  ] },
]

function Cell({ v, val = 'engines.val' }: { v: unknown; val?: string }) {
  const t = useT()
  if (typeof v === 'boolean') return v ? <Check className="size-4 text-success" aria-label={t('engines.yes')} /> : <Minus className="size-4 text-muted-foreground" aria-label={t('engines.no')} />
  if (Array.isArray(v)) return v.length ? <span>{v.map((x) => tDyn(t, `${val}.${x}`, String(x))).join(', ')}</span> : <Minus className="size-4 text-muted-foreground" />
  return <span>{tDyn(t, `${val}.${String(v)}`, String(v))}</span>
}

function Matrix() {
  const t = useT()
  const { data: st } = useEngines()
  if (!st) return null
  return (
    <SettingsCard title={t('engines.matrix.title')} description={t('engines.matrix.desc')}>
      <div className="-mx-1 overflow-x-auto" data-testid="engines-matrix">
        <table className="w-full text-[13px]" style={{ minWidth: 150 + st.engines.length * 118 }}>
          <thead>
            <tr className="border-b text-left">
              <th className="sticky left-0 z-10 bg-card px-1 py-2 font-medium text-muted-foreground" />
              {st.engines.map((e) => (
                <th key={e.id} className="px-2 py-2 font-medium">
                  <span className="flex flex-wrap items-center gap-1.5"><EngineLogo id={e.id} label={e.label} className="size-4" />{e.label} <StatusBadge e={e} /></span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {GROUPS.map((g) => (
              <React.Fragment key={g.title}>
                <tr className="border-b bg-fill-1">
                  <th colSpan={st.engines.length + 1} className="px-1 py-1.5 text-left text-xs font-semibold uppercase tracking-wide text-muted-foreground">{t(g.title)}</th>
                </tr>
                {g.rows.map((r) => (
                  <tr key={r.key} className="border-b last:border-0">
                    <td className="sticky left-0 z-10 bg-card px-1 py-1.5 text-muted-foreground">{t(r.label)}</td>
                    {st.engines.map((e) => (
                      <td key={e.id} className={cn('px-2 py-1.5', e.status === 'planned' && 'opacity-45')}><Cell v={e[r.key]} val={r.val} /></td>
                    ))}
                  </tr>
                ))}
              </React.Fragment>
            ))}
          </tbody>
        </table>
      </div>
      {st.engines.some((e) => e.status === 'planned') && <p className="mt-2 text-xs text-muted-foreground">{t('engines.matrix.planned')}</p>}
      {Object.keys(st.problems ?? {}).length > 0 && (
        <div className="mt-3 rounded-md border border-warning/40 bg-warning/10 p-3 text-xs" data-testid="engines-problems">
          <p className="font-medium">{t('engines.problems')}</p>
          <ul className="mt-1 space-y-0.5">
            {Object.entries(st.problems ?? {}).map(([id, why]) => <li key={id}><code>{id}</code>: {why}</li>)}
          </ul>
        </div>
      )}
    </SettingsCard>
  )
}

/** An engine's own subscription: a device code (no browser on a server) - open the link, type the code, done.
 *  Its texts are the engine's own when the interface has some (`engines.<id>.signin`...), else the generic ones. */
/** `onCancel`: shown inside a sign-in panel (Settings -> Providers), where Cancel stops the sign-in AND closes the panel. */
export function DeviceSignIn({ e, onDone, onCancel, autoStart }: { e: Engine; onDone?: () => void; onCancel?: () => void; autoStart?: boolean }) {
  const t = useT()
  const start = useStartEngineLogin(e.id)
  const cancel = useCancelEngineLogin(e.id)
  const own = (k: string) => tDyn(t, `engines.${e.id}.${k}`, t(`engines.login.${k}` as TKey, { engine: e.label }))
  const [asked, setAsked] = React.useState(false)
  const { data } = useEngineLogin(e.id, asked)
  const st = asked ? data || start.data : undefined
  const qc = useQueryClient()
  React.useEffect(() => {
    if (st?.state === 'done') {
      qc.invalidateQueries({ queryKey: ['engines'] })
      onDone?.()
    }
  }, [st?.state, qc, onDone])
  const waiting = st?.state === 'waiting'
  const begin = () => start.mutate(undefined, { onSuccess: () => setAsked(true) })
  const begun = React.useRef(false)
  React.useEffect(() => {                    // asked for from Settings -> Providers: the code comes without a second click
    if (!autoStart || begun.current) return
    begun.current = true
    begin()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoStart])
  return (
    <SettingRow
      className={onCancel ? 'py-0' : undefined}
      label={onCancel ? own('btn') : own('signin')}
      description={
        <span className="grid gap-1">
          {!onCancel && <span>{e.signed_in ? own('signedIn') : own('signinDesc')}</span>}
          {waiting && st.url && (
            <span data-testid="engine-login-code">
              {own('step')}{' '}
              <a href={st.url} target="_blank" rel="noreferrer" className="underline">{st.url}</a>{' '}
              <code className="rounded bg-muted px-1.5 py-0.5 font-mono text-foreground">{st.code}</code>
            </span>
          )}
          {st?.state === 'failed' && <span className="text-destructive">{st.error || own('failed')}</span>}
        </span>
      }
    >
      {!waiting && (
        <Button size="sm" variant="outline" loading={start.isPending} data-testid="engine-login"
          onClick={begin}>
          {own(e.signed_in ? 'again' : 'btn')}
        </Button>
      )}
      {!waiting && onCancel && <Button size="sm" variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>}
      {waiting && (
        <span className="flex items-center gap-2">
          <Spinner />
          <Button size="sm" variant="ghost" loading={cancel.isPending} data-testid="engine-login-cancel"
            onClick={() => cancel.mutate(undefined, { onSuccess: () => (onCancel ? onCancel() : setAsked(false)) })}>
            {t('common.cancel')}
          </Button>
        </span>
      )}
    </SettingRow>
  )
}
