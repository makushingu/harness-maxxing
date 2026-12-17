/* The line under each answer (model, duration, cost, tokens, cache): which parts it shows (setting
   `result_line_hidden`, the same for every browser) and what the cost means for this installation. */
import * as React from 'react'
import { ListTree, SlidersHorizontal } from 'lucide-react'
import { loadGroups, useT, type TKey } from '@/i18n'
import { useClaudeStatus, useSaveSettings, useSettings } from '@/lib/queries'
import { cn } from '@/lib/utils'
import type { ClaudeAuthMethod, ResultField } from '@/lib/types'
import { DropdownMenu, DropdownMenuCheckboxItem, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui'

export const RESULT_FIELDS: { id: ResultField; label: TKey }[] = [
  { id: 'model', label: 'sessions.result.model' },
  { id: 'duration', label: 'sessions.result.duration' },
  { id: 'cost', label: 'sessions.result.cost' },
  { id: 'tokens', label: 'sessions.result.tokens' },
  { id: 'cache', label: 'sessions.result.cache' },
]

const NO_FIELDS: ResultField[] = []

export function useResultLine() {
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const hidden = s?.result_line_hidden || NO_FIELDS
  const toggle = React.useCallback(
    (f: ResultField, shown: boolean) => save.mutate({ result_line_hidden: shown ? hidden.filter((x) => x !== f) : [...hidden.filter((x) => x !== f), f] }),
    [hidden, save],
  )
  return { hidden, toggle }
}

/** With an API key the cost is billed; with a Claude subscription (or unknown sign-in) it is Claude Code's
 *  estimate at API prices, not charged. */
export function useCostIsBilled(): boolean {
  const { data } = useClaudeStatus()
  return (data?.auth.method as ClaudeAuthMethod) === 'api_key'
}

/** `kind`: what the engine said of this cost (`cost_kind` of the result): Claude Code's own figures keep their
 *  texts (billed with an API key, an estimate on a subscription); an engine that reports dollars: billed by its
 *  provider; one whose tokens Harness prices: an estimate at list prices. */
export function costTip(t: ReturnType<typeof useT>, billed: boolean, turns?: number, kind?: 'reported' | 'estimated' | 'none', own = true, mixed = false): string {
  if (mixed && turns != null) return t('sessions.result.costTotalAny', { count: turns }) // several engines: no single way of counting
  if (!own || kind === 'estimated') {
    const what = turns == null ? t('sessions.result.costTurnAny') : t('sessions.result.costTotalAny', { count: turns })
    return `${what} ${t(kind === 'estimated' ? 'sessions.result.costListPrices' : 'sessions.result.costReported')}`
  }
  const what = turns == null ? t('sessions.result.costTurn') : t('sessions.result.costTotal', { count: turns })
  return `${what} ${billed ? t('sessions.result.costBilled') : t('sessions.result.costEstimate')}`
}

/** The ⚙ at the end of the line: shown on hover / focus with a mouse, always (faint) on a touch screen.
 *  `onDetails` adds "Turn details" (TurnDetails.tsx); its text (group `trace`) is fetched when the menu is reached. */
export function ResultLineMenu({ onDetails }: { onDetails?: () => void }) {
  const t = useT()
  const warm = onDetails ? () => void loadGroups(['trace']) : undefined
  const { hidden, toggle } = useResultLine()
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button
          type="button"
          aria-label={t('sessions.result.choose')}
          data-testid="result-line-menu"
          onPointerEnter={warm}
          onFocus={warm}
          className={cn(
            "relative inline-flex size-4 items-center justify-center rounded text-muted-foreground/70 outline-none hover:text-foreground focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring data-[state=open]:opacity-100 pointer-coarse:before:absolute pointer-coarse:before:-inset-2 pointer-coarse:before:content-['']",
            'max-md:size-6 max-md:opacity-60 md:opacity-0 md:group-hover/result:opacity-100',
          )}
        >
          <SlidersHorizontal className="size-3" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="min-w-48">
        {onDetails && (
          <>
            <DropdownMenuItem onSelect={onDetails} data-testid="turn-details-open">
              <ListTree /> {t('trace.open')}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
          </>
        )}
        <DropdownMenuLabel>{t('sessions.result.show')}</DropdownMenuLabel>
        {RESULT_FIELDS.map((f) => (
          <DropdownMenuCheckboxItem key={f.id} checked={!hidden.includes(f.id)} onCheckedChange={(c) => toggle(f.id, !!c)} onSelect={(e) => e.preventDefault()}>
            {t(f.label)}
          </DropdownMenuCheckboxItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
