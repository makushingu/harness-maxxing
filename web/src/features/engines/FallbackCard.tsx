// Settings -> Engine -> "If the engine stops": the engines a scheduled job or an agent run carries on with when its
// engine stops on its usage limit or an API error (server fallback.py, config `engine_fallback`). Empty = off, the
// default. The owner's own conversations never move: they stay on the active engine.
import * as React from 'react'
import { ArrowDown, ArrowUp, Plus, X } from 'lucide-react'
import { useT } from '@/i18n'
import { useEngines, useSaveEngines } from '@/lib/queries'
import { Button, Input } from '@/components/ui'
import { Combobox } from '@/components/ui/combobox'
import { SettingsCard } from '@/pages/settings/sections/ui'

const MAX = 4

export function FallbackCard() {
  const t = useT()
  const { data: st } = useEngines()
  const save = useSaveEngines()
  const [eng, setEng] = React.useState('')
  const [model, setModel] = React.useState('')
  if (!st) return null
  const chain = st.fallback || []
  const label = (entry: string) => {
    const [id, ...m] = entry.split(':')
    const e = st.engines.find((x) => x.id === id)
    return { name: e?.label || id, model: m.join(':') }
  }
  const options = st.engines
    .filter((e) => e.status === 'ready' || e.status === 'beta')
    .map((e) => ({ value: e.id, label: e.label, hint: e.ready ? undefined : t('engines.fallback.notReady') }))
  const put = (next: string[]) => save.mutate({ fallback: next })
  const move = (i: number, d: number) => {
    const next = [...chain]
    const [x] = next.splice(i, 1)
    next.splice(i + d, 0, x)
    put(next)
  }
  const add = () => {
    const entry = model.trim() ? `${eng}:${model.trim()}` : eng
    if (!eng || chain.includes(entry)) return
    put([...chain, entry])
    setEng('')
    setModel('')
  }
  return (
    <SettingsCard title={t('engines.fallback.title')} description={t('engines.fallback.desc')}>
      <div className="grid gap-2" data-testid="engine-fallback">
        {chain.length === 0 && <p className="text-sm text-muted-foreground">{t('engines.fallback.off')}</p>}
        {chain.map((entry, i) => {
          const l = label(entry)
          return (
            <div key={entry} className="flex min-w-0 items-center gap-2 rounded-lg border bg-fill-1 px-3 py-2 text-sm">
              <span className="w-5 shrink-0 text-xs text-muted-foreground">{i + 1}.</span>
              <span className="min-w-0 flex-1 truncate">
                <span className="font-medium">{l.name}</span>
                {l.model && <span className="ml-2 font-mono text-xs text-muted-foreground">{l.model}</span>}
              </span>
              <Button size="icon-sm" variant="ghost" aria-label={t('engines.fallback.up')} disabled={i === 0 || save.isPending} onClick={() => move(i, -1)}><ArrowUp /></Button>
              <Button size="icon-sm" variant="ghost" aria-label={t('engines.fallback.down')} disabled={i === chain.length - 1 || save.isPending} onClick={() => move(i, 1)}><ArrowDown /></Button>
              <Button size="icon-sm" variant="ghost" aria-label={t('engines.fallback.remove')} disabled={save.isPending} onClick={() => put(chain.filter((x) => x !== entry))}><X /></Button>
            </div>
          )
        })}
        {chain.length < MAX && (
          <div className="flex flex-wrap items-center gap-2">
            <Combobox value={eng} onChange={setEng} options={options} placeholder={t('engines.fallback.pick')} className="w-48" aria-label={t('engines.fallback.pick')} />
            <Input value={model} onChange={(e) => setModel(e.target.value)} placeholder={t('engines.fallback.model')} className="h-8 w-56 font-mono text-xs" aria-label={t('engines.fallback.model')} maxLength={100} />
            <Button size="sm" variant="secondary" disabled={!eng || save.isPending} onClick={add} data-testid="engine-fallback-add"><Plus /> {t('engines.fallback.add')}</Button>
          </div>
        )}
        {save.isError && <p className="text-xs text-destructive">{(save.error as Error)?.message}</p>}
      </div>
    </SettingsCard>
  )
}
