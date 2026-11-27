// Settings -> Engine (/settings/engine): every engine the same way. The Engines switch, the engine chosen (its
// panel below: Claude Code's sign-in and model, OpenCode's install, model and key...), the settings of every engine,
// and the capability matrix. Engines off: only Claude Code, as before. `?engine=<id>` opens that engine's panel.
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { Check, Download, Minus } from 'lucide-react'
import { tDyn, useT, type TKey } from '@/i18n'
import { useEngines, useInstallEngine, useOpencodeModels, useSaveEngines, useSettings } from '@/lib/queries'
import type { Engine } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Badge, Button, Input, Segmented, Skeleton, Spinner } from '@/components/ui'
import { Callout, SettingRow } from '@/features/common'
import { ClaudeConnect } from '@/features/claude/ClaudeConnect'
import { ClaudeDefaults } from '@/features/claude/ClaudeDefaults'
import { SectionStack, SettingsCard } from '@/pages/settings/sections/ui'
import { EnginesFeature } from './EnginesFeature'

export function EngineSettingsSection() {
  const t = useT()
  const { data: s } = useSettings()
  const on = !!s?.engines_feature
  const { data: st } = useEngines()
  const [params, setParams] = useSearchParams()
  const asked = params.get('engine')
  const shown = (on && st?.engines.find((e) => e.id === (asked || st.default))) || st?.engines.find((e) => e.id === 'claude-code') || null
  const pick = (id: string) => setParams((p) => { p.set('engine', id); return p }, { replace: true })
  return (
    <SectionStack>
      <EnginesFeature />
      {on && st && shown && <Chooser engines={st.engines} shown={shown.id} defaultId={st.default} onPick={pick} />}
      {!st ? <Skeleton className="h-40" /> : shown && <Panel e={shown} on={on} isDefault={st.default === shown.id} />}
      <SettingsCard title={t('engines.common.title')} description={t('engines.common.desc')}>
        <ClaudeDefaults part="common" />
      </SettingsCard>
      <Matrix />
    </SectionStack>
  )
}

function StatusBadge({ e }: { e: Engine }) {
  const t = useT()
  return <Badge variant={e.status === 'ready' ? 'success' : e.status === 'preview' ? 'warning' : 'muted'}>{t(`engines.status.${e.status}` as TKey)}</Badge>
}

/** Which engine's panel is shown (every engine of the matrix, planned ones too): not the default, chosen in it. */
function Chooser({ engines, shown, defaultId, onPick }: { engines: Engine[]; shown: string; defaultId: string; onPick: (id: string) => void }) {
  const t = useT()
  return (
    <div className="grid gap-1.5" data-testid="engines-chooser">
      <Segmented
        value={shown}
        onChange={onPick}
        aria-label={t('engines.choose')}
        options={engines.map((e) => ({
          value: e.id,
          label: (
            <span className={cn('flex items-center gap-1.5', e.status === 'planned' && 'opacity-60')}>
              {e.label}
              {e.id === defaultId && <Check className="size-3.5 text-primary" aria-label={t('engines.isDefault')} />}
            </span>
          ),
        }))}
      />
    </div>
  )
}

/** The panel of one engine: what it is, whether new sessions use it, then its own settings. */
function Panel({ e, on, isDefault }: { e: Engine; on: boolean; isDefault: boolean }) {
  const t = useT()
  const save = useSaveEngines()
  return (
    <div className="grid gap-6">
      <SettingsCard
        title={<span className="flex flex-wrap items-center gap-2">{e.label} <StatusBadge e={e} /></span>}
        description={t(`engines.about.${e.id}` as TKey)}
      >
        <div className="divide-y" data-testid={`engine-panel-${e.id}`}>
          {on && e.status !== 'planned' && (
            <SettingRow label={t('engines.default.title')} description={t('engines.default.kept')}>
              {isDefault ? (
                <Badge variant="success">{t('engines.isDefault')}</Badge>
              ) : (
                <Button size="sm" variant="outline" onClick={() => save.mutate({ engine: e.id })} loading={save.isPending} data-testid="engines-make-default">
                  {t('engines.makeDefault')}
                </Button>
              )}
            </SettingRow>
          )}
          {e.id === 'claude-code' && on && (
            <div className="py-3">
              <Callout tone="info">{t('engines.claude.internal')}</Callout>
            </div>
          )}
          {e.status === 'planned' && (
            <div className="py-3">
              <Callout tone="info">{t('engines.planned')}</Callout>
            </div>
          )}
        </div>
      </SettingsCard>
      {e.id === 'claude-code' && (
        <>
          <SettingsCard title={t('claude.connection')} description={t('claude.connectionDesc')}>
            <ClaudeConnect />
          </SettingsCard>
          <SettingsCard title={t('engines.claude.settings')} description={t('engines.claude.settingsDesc')}>
            <ClaudeDefaults part="claude" />
          </SettingsCard>
        </>
      )}
      {e.id === 'opencode' && <OpenCodeCard e={e} />}
    </div>
  )
}

function OpenCodeCard({ e }: { e: Engine }) {
  const t = useT()
  const install = useInstallEngine()
  const save = useSaveEngines()
  const { data: models } = useOpencodeModels(!!e.installed)
  const [model, setModel] = React.useState(e.settings.model || '')
  React.useEffect(() => setModel(e.settings.model || ''), [e.settings.model])
  const busy = install.isPending || e.installing
  return (
    <SettingsCard title={t('engines.opencode.settings')} description={t('engines.opencode.desc')}>
      <div className="divide-y" data-testid="engines-opencode">
        <SettingRow
          label={t('engines.opencode.install')}
          description={e.installed ? t('engines.opencode.installed', { v: String(e.installed), pin: e.pinned || '' }) : t('engines.opencode.notInstalled', { pin: e.pinned || '' })}
        >
          {(!e.installed || e.installed !== e.pinned) && (
            <Button size="sm" variant="outline" onClick={() => install.mutate('opencode')} disabled={busy} data-testid="engines-install">
              {busy ? <Spinner /> : <Download />} {t(busy ? 'engines.opencode.installing' : 'engines.opencode.installBtn')}
            </Button>
          )}
        </SettingRow>
        <div className="grid gap-1.5 py-3">
          <label htmlFor="oc-model" className="text-sm font-medium">{t('engines.opencode.model')}</label>
          <div className="flex gap-2">
            <Input id="oc-model" list="oc-models" value={model} onChange={(x) => setModel(x.target.value)} placeholder="openrouter/openrouter/free" className="font-mono text-[13px]" autoComplete="off" />
            <Button size="sm" variant="outline" disabled={!model.trim() || model.trim() === e.settings.model || save.isPending} onClick={() => save.mutate({ models: { opencode: model.trim() } })}>
              {t('engines.save')}
            </Button>
          </div>
          <datalist id="oc-models">
            {(models?.models || []).filter((m) => !models?.providers_with_key.length || models.providers_with_key.includes(m.split('/')[0])).slice(0, 500).map((m) => <option key={m} value={m} />)}
          </datalist>
          <p className="text-xs text-muted-foreground">{t('engines.opencode.modelHint')}</p>
        </div>
        {e.key && !e.key.ok && (
          <div className="py-3">
            <Callout tone="warning" title={t('engines.opencode.noKey', { provider: e.key.provider })}>
              {t('engines.opencode.noKeyHint', { names: e.key.names.join(', ') })}{' '}
              <Link to="/settings/keys" className="underline">{t('engines.opencode.keysLink')}</Link>
            </Callout>
          </div>
        )}
        <div className="py-3">
          <Callout tone="info">{t('engines.opencode.limits')}</Callout>
        </div>
      </div>
    </SettingsCard>
  )
}

// The rows of the matrix: a capability, how to show its value.
const ROWS: { key: keyof Engine; label: TKey }[] = [
  { key: 'auth', label: 'engines.cap.auth' },
  { key: 'resume', label: 'engines.cap.resume' },
  { key: 'steer', label: 'engines.cap.steer' },
  { key: 'inject', label: 'engines.cap.inject' },
  { key: 'aside', label: 'engines.cap.aside' },
  { key: 'plan_mode', label: 'engines.cap.plan_mode' },
  { key: 'approvals', label: 'engines.cap.approvals' },
  { key: 'sandbox', label: 'engines.cap.sandbox' },
  { key: 'memory', label: 'engines.cap.memory' },
  { key: 'skills', label: 'engines.cap.skills' },
  { key: 'mcp', label: 'engines.cap.mcp' },
  { key: 'cost', label: 'engines.cap.cost' },
  { key: 'quotas', label: 'engines.cap.quotas' },
  { key: 'effort', label: 'engines.cap.effort' },
  { key: 'models', label: 'engines.cap.models' },
  { key: 'images', label: 'engines.cap.images' },
  { key: 'agents', label: 'engines.cap.agents' },
  { key: 'oneshot', label: 'engines.cap.oneshot' },
]

function Cell({ v }: { v: unknown }) {
  const t = useT()
  if (typeof v === 'boolean') return v ? <Check className="size-4 text-success" aria-label={t('engines.yes')} /> : <Minus className="size-4 text-muted-foreground" aria-label={t('engines.no')} />
  if (Array.isArray(v)) return v.length ? <span>{v.map((x) => tDyn(t, `engines.val.${x}`, String(x))).join(', ')}</span> : <Minus className="size-4 text-muted-foreground" />
  return <span>{tDyn(t, `engines.val.${String(v)}`, String(v))}</span>
}

function Matrix() {
  const t = useT()
  const { data: st } = useEngines()
  if (!st) return null
  return (
    <SettingsCard title={t('engines.matrix.title')} description={t('engines.matrix.desc')}>
      <div className="-mx-1 overflow-x-auto" data-testid="engines-matrix">
        <table className="w-full min-w-[480px] text-[13px]">
          <thead>
            <tr className="border-b text-left">
              <th className="px-1 py-2 font-medium text-muted-foreground" />
              {st.engines.map((e) => (
                <th key={e.id} className="px-2 py-2 font-medium">
                  <span className="flex flex-wrap items-center gap-1.5">{e.label} <StatusBadge e={e} /></span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {ROWS.map((r) => (
              <tr key={r.key} className="border-b last:border-0">
                <td className="px-1 py-1.5 text-muted-foreground">{t(r.label)}</td>
                {st.engines.map((e) => (
                  <td key={e.id} className={cn('px-2 py-1.5', e.status === 'planned' && 'opacity-45')}><Cell v={e[r.key]} /></td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {st.engines.some((e) => e.status === 'planned') && <p className="mt-2 text-xs text-muted-foreground">{t('engines.matrix.planned')}</p>}
    </SettingsCard>
  )
}
