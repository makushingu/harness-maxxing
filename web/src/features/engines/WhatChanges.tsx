// "What changes with <engine>": the box of a beta engine's tab (and, compact, of the confirmation that switches
// Harness to it). Every line is GENERATED from the engine's capabilities, never written per engine: a new engine gets
// its box for free and the box cannot drift from the table below it. What the engine's module adds (`note`) comes after.
import * as React from 'react'
import { Link } from 'react-router'
import { AlertTriangle, BookOpen, ChevronDown, Info } from 'lucide-react'
import { useT, type TKey } from '@/i18n'
import type { Engine } from '@/lib/types'
import { cn } from '@/lib/utils'

const REPO_URL = 'https://github.com/makushingu/harness-maxxing'

/** A secondary engine: what differs from Claude Code is declared. (`preview` is the old name of `beta`.) */
export const isBeta = (e: Pick<Engine, 'status'>): boolean => e.status === 'beta' || e.status === 'preview'

/** The sentences of the box, from the capabilities alone; `strong` = the one that must not be missed (first). */
export function whatChangesKeys(e: Engine): { key: TKey; strong?: boolean }[] {
  const out: { key: TKey; strong?: boolean }[] = []
  if (e.rules === 'sandbox') out.push({ key: 'engines.diff.rules', strong: true })
  if (!e.approvals || !e.plan_mode || !['default', 'plan', 'ask'].every((m) => e.modes.includes(m))) out.push({ key: 'engines.diff.modes' })
  if (!e.inject && !e.aside) out.push({ key: 'engines.diff.injectAside' })
  else if (!e.inject) out.push({ key: 'engines.diff.inject' })
  else if (!e.aside) out.push({ key: 'engines.diff.aside' })
  if (!e.subagents) out.push({ key: 'engines.diff.subagents' })
  if (!e.images) out.push({ key: 'engines.diff.images' })
  if (!e.ask_user) out.push({ key: 'engines.diff.ask_user' })
  if (e.cost === 'estimated') out.push({ key: 'engines.diff.costEstimated' })
  else if (e.cost === 'none') out.push({ key: 'engines.diff.costNone' })
  if (!e.quotas) out.push({ key: 'engines.diff.quotas' })
  out.push({ key: 'engines.diff.same' })
  return out
}

export function WhatChanges({ e, compact }: { e: Engine; compact?: boolean }) {
  const t = useT()
  const [open, setOpen] = React.useState(false)   // folded: the tab shows that it is a beta and where the guide is
  if (!isBeta(e)) return null
  const notes = (Array.isArray(e.note) ? e.note : e.note ? [e.note] : []).filter(Boolean)
  const lines = whatChangesKeys(e)
  const item = (text: string, key: string, strong?: boolean) => (
    <li key={key} className={cn('flex gap-2', strong && 'rounded-md border border-warning/35 bg-warning/8 p-2.5 font-medium text-foreground')}>
      {strong ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-warning" /> : <span className="mt-[0.45em] size-1 shrink-0 rounded-full bg-muted-foreground/60" aria-hidden />}
      <span className="min-w-0">{text}</span>
    </li>
  )
  const list = (
    <ul className={cn('grid gap-1.5 text-muted-foreground', compact ? 'text-xs' : 'text-[13px]')}>
      {lines.map((l) => item(t(l.key, { engine: e.label }), l.key, l.strong))}
      {notes.map((n, i) => item(n, `note${i}`))}
    </ul>
  )
  if (compact) return <span className="grid gap-1.5" data-testid="engine-what-changes"><span className="font-medium text-foreground">{t('engines.diff.title', { engine: e.label })}</span>{list}</span>
  return (
    <section className="grid gap-3 rounded-lg border bg-fill-1 p-4" data-testid="engine-what-changes">
      <button type="button" className="flex items-start gap-2 text-left" aria-expanded={open} data-testid="engine-what-changes-toggle" onClick={() => setOpen((v) => !v)}>
        <Info className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <span className="grid min-w-0 flex-1 gap-0.5">
          <span className="text-sm font-semibold">{t('engines.diff.title', { engine: e.label })}</span>
          <span className="text-[13px] text-muted-foreground">{t('engines.diff.beta', { engine: e.label })}</span>
        </span>
        <ChevronDown className={cn('mt-0.5 size-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-180')} />
      </button>
      {open && list}
      {/* beta = compatibility still to gain: say that help is welcome, and where the details are */}
      <p className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t pt-3 text-xs text-muted-foreground" data-testid="engine-contribute">
        <span>
          {t('engines.diff.contribute', { engine: e.label })}{' '}
          <a href={REPO_URL} target="_blank" rel="noreferrer" className="text-primary hover:underline">GitHub</a>
        </span>
        <Link to="/docs/engines" className="inline-flex items-center gap-1 text-primary hover:underline"><BookOpen className="size-3.5" /> {t('engines.diff.docs')}</Link>
      </p>
    </section>
  )
}
