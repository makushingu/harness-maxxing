// The engine of a new session (Settings -> Features -> Engines on): Claude Code or another engine of the matrix.
// Off: nothing shows and the session runs Claude Code, as always.
import * as React from 'react'
import { Link } from 'react-router'
import { useT } from '@/i18n'
import { Cpu, ChevronsUpDown } from 'lucide-react'
import { useEngines, useOpencodeModels, useSettings } from '@/lib/queries'
import { cn } from '@/lib/utils'
import type { Engine } from '@/lib/types'
import { Select } from '@/components/ui'
import { Combobox } from '@/components/ui/combobox'

export type NewEngine = { on: boolean; value: string; set: (v: string) => void; engine: Engine | null; other: boolean }

export function useNewEngine(): NewEngine {
  const { data: s } = useSettings()
  const on = !!s?.engines_feature
  const { data: st } = useEngines(on)
  const [chosen, set] = React.useState('')
  const value = (on && (chosen || st?.default)) || 'claude-code'
  const engine = st?.engines.find((e) => e.id === value) || null
  return { on: on && !!st, value, set, engine, other: on && value !== 'claude-code' }
}

/** The engine of an existing session and its row of the matrix (engines.CAPS): what the chat offers is read from
 * it, never from the engine's id. Engines off = Claude Code, whatever the session was created with (the server does
 * the same: engines.for_session). `caps` is null while the matrix loads or for Claude Code without the feature. */
export function useSessionEngine(engine: string | undefined): { other: boolean; caps: Engine | null } {
  const { data: s } = useSettings()
  const on = !!s?.engines_feature
  const { data: st } = useEngines(on)
  const id = (on && engine) || 'claude-code'
  return { other: id !== 'claude-code', caps: st?.engines.find((e) => e.id === id) || null }
}

export function EnginePicker({ e, id }: { e: NewEngine; id: string }) {
  const t = useT()
  const { data: st } = useEngines(e.on)
  if (!e.on || !st) return null
  const options = st.engines.filter((x) => x.status !== 'planned').map((x) => ({ value: x.id, label: x.label }))
  return (
    <div className="grid gap-1.5" data-testid="new-engine">
      <label htmlFor={id} className="text-sm font-medium">{t('engines.new.label')}</label>
      <Select id={id} value={e.value} onValueChange={e.set} options={options} className="w-auto min-w-48" />
      {e.other && e.engine && (
        <p className="text-xs text-muted-foreground">
          {e.engine.needs.length ? <span className="text-warning">{t('engines.new.needs')}</span> : null}{' '}
          <Link to="/settings/engine" className="underline">{t('engines.new.settings')}</Link>
        </p>
      )}
    </div>
  )
}

/** The model of a session on another engine (composer toolbar, new session): a searchable list of the engine's
 *  models, those of the providers with a key first and the free ones on top; "" = the engine's default model. */
export function EngineModelPicker({ engine, chosen, real, onChange, compact }: {
  engine: string
  chosen: string
  /** Model that answered the last turn. */
  real?: string | null
  onChange: (model: string) => void
  compact?: boolean
}) {
  const t = useT()
  const { data: st } = useEngines(true)
  const e = st?.engines.find((x) => x.id === engine)
  const { data: list } = useOpencodeModels(engine === 'opencode' && !!e?.installed)
  const def = e?.settings.model || ''
  const shown = chosen || real || def
  const options = () => {
    const keyed = list?.providers_with_key || []
    const all = (list?.models || []).filter((m) => !keyed.length || keyed.includes(m.split('/')[0]))
    if (chosen && !all.includes(chosen)) all.unshift(chosen)
    // one provider with a key: its name in front of every model is noise
    const name = (m: string) => (keyed.length === 1 && m.startsWith(`${keyed[0]}/`) ? m.slice(keyed[0].length + 1) : m)
    const free = all.filter((m) => m.endsWith(':free'))
    const rest = all.filter((m) => !m.endsWith(':free'))
    return [
      { value: '', label: def ? t('engines.model.default', { model: name(def) }) : t('engines.model.defaultNone') },
      ...free.map((m) => ({ value: m, label: name(m).replace(/:free$/, ''), hint: t('engines.model.free') })),
      ...rest.map((m) => ({ value: m, label: name(m) })),
    ]
  }
  return (
    <Combobox
      value={chosen}
      onChange={onChange}
      options={options}
      searchPlaceholder={t('engines.model.search')}
      contentClassName="w-[min(30rem,calc(100vw-2rem))]"
      aria-label={t('engines.model.label', { engine: e?.label || engine })}
      trigger={
        <button
          type="button"
          data-testid="engine-model"
          title={shown}
          className={cn(
            'inline-flex h-8 min-w-0 max-w-72 items-center gap-1.5 rounded-md px-2 text-xs font-medium text-muted-foreground transition hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-md:h-10',
            compact && 'h-7 px-1.5',
          )}
        >
          <Cpu className="size-3.5 shrink-0" />
          <span className="shrink-0 text-foreground">{e?.label || engine}</span>
          {shown && <span className="truncate font-mono text-[11px] @max-md:hidden">{shown}</span>}
          <ChevronsUpDown className="size-3 shrink-0 opacity-50" />
        </button>
      }
    />
  )
}
