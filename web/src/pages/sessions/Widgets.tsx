// Small column widgets: model picker (shows the model that ACTUALLY answered), compaction gauge, state badge.
import { Check, ChevronDown, Cpu } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { useChatModels, useClaudeStatus, useEngines, useSessionEngine } from '@/lib/queries'
import { EngineLogo } from '@/engines/EngineLogo'
import { Badge, confirm, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger, StatusDot, Tooltip } from '@/components/ui'
import { EFFORTS, type Effort, type Session } from '@/lib/types'
import { windowOf, fmtTokens, modelLabel } from './util'

/** `openrouter/z-ai/glm-4.6` -> `glm-4.6`; a Claude id stays (modelLabel names it). */
function shortModel(id: string): string {
  return id.includes('/') ? id.split('/').pop() || id : id
}

/** Family aliases follow resolved versions; pinned model ids still compare exactly. */
function matchesModel(real: string, chosen: string): boolean {
  return real === chosen || (['sonnet', 'opus', 'haiku'].includes(chosen) && real.startsWith(`claude-${chosen}-`))
}

/** Context size from which switching the model asks first: each model has its own prompt cache, so the new one
 * reads the whole conversation uncached on the next message. */
const SWITCH_WARN_TOKENS = 50_000

/** Intelligence of the next turns inside the model menu: Auto (Claude Code's default) then the 5 levels. */
function EffortRow({ effort, onEffort, levels }: { effort: Effort | ''; onEffort: (effort: Effort | '') => void; levels: readonly string[] }) {
  const t = useT()
  const shown = EFFORTS.filter((e) => levels.includes(e)) // the levels of the session's engine only
  return (
    <>
      <DropdownMenuSeparator />
      <DropdownMenuLabel className="flex items-center justify-between text-xs font-normal text-muted-foreground">
        <span>{t('effort.label')}</span>
        <span>{t(`effort.long.${effort || 'auto'}`)}</span>
      </DropdownMenuLabel>
      <div
        role="radiogroup"
        aria-label={t('effort.label')}
        className="mx-1 mb-1 grid gap-0.5 rounded-md bg-muted p-0.5"
        style={{ gridTemplateColumns: `repeat(${shown.length + 1}, minmax(0, 1fr))` }}
      >
        {(['', ...shown] as const).map((e) => (
          <Tooltip key={e || 'auto'} content={t(`effort.hint.${e || 'auto'}`)}>
            <button
              type="button"
              role="radio"
              aria-checked={effort === e}
              onClick={() => onEffort(e)}
              className={cn(
                'h-7 rounded px-0.5 text-[11px] font-medium text-muted-foreground transition hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-md:h-9 pointer-coarse:h-10',
                effort === e && 'bg-background text-foreground shadow-sm',
              )}
            >
              {t(`effort.${e || 'auto'}`)}
            </button>
          </Tooltip>
        ))}
      </div>
    </>
  )
}

export function ModelPicker({
  chosen,
  real,
  contextTokens,
  onChange,
  disabled,
  compact,
  effort,
  onEffort,
  defaultModel,
  engine,
  onEngine,
  lastEngine,
}: {
  /** The engine that answered the last turn (Session.engine): when the next turns run on another one, the button
   *  shows what comes next, not the model of an engine that is no longer the session's. */
  lastEngine?: string
  /** The session's own engine ("" = the engine of the whole of Harness): its models are the ones listed. */
  engine?: string
  /** Shown with it: the engines that are ready, to run the next turns on another one (the model goes back to that
   *  engine's default). Absent: the list of engines is not offered. */
  onEngine?: (engine: string) => void
  /** Model chosen for the next turns ("" = default). */
  chosen: string
  /** Model that answered the last turn (null before the first answer). */
  real?: string | null
  /** Context of the last turn: a switch above SWITCH_WARN_TOKENS asks first. */
  contextTokens?: number | null
  onChange: (model: string) => void
  disabled?: boolean
  compact?: boolean
  /** Intelligence (`claude --effort`) of the next turns, "" = Claude Code's default; shown with `onEffort` only. */
  effort?: Effort | ''
  onEffort?: (effort: Effort | '') => void
  /** What "Default" runs when it is not the server's default model (an agent's conversation: the agent's model). */
  defaultModel?: string
}) {
  const t = useT()
  // the list of the session's engine (its own choice, else Harness's): its own models, then the favourites of
  // Settings -> Engine
  const eng = useSessionEngine(engine)
  const { data } = useChatModels(eng.id)
  const { caps } = eng
  const { data: all_engines } = useEngines()
  // the engines that can answer now; a choice is only offered when there is one to make
  const ready = (all_engines?.engines || []).filter((e) => e.ready || e.id === eng.id)
  // (a session with its own engine can always come back to following Harness's, even when it is the only one ready)
  const engines = onEngine && (ready.length > 1 || !!engine) ? ready : []
  const confirmSwitch = async () => {
    const ctx = contextTokens ?? 0
    if (!real || ctx < SWITCH_WARN_TOKENS) return true
    return confirm({
      title: t('engpick.switch'),
      // the same cost as a change of model: the new engine reads the conversation once without cache
      description: t('sessions.switchModel.desc', { tokens: `${Math.round(ctx / 1000)}k` }),
      confirmText: t('sessions.switchModel.confirm'),
    })
  }
  const pickEngine = async (id: string) => {
    // the row marked default = follow Settings -> Engine: clears the session's own choice even when it is that same
    // engine now (a later change of Harness's engine then moves the session too)
    if (id === eng.active && engine) {
      if (eng.id !== id && !(await confirmSwitch())) return
      onEngine?.('')
      return
    }
    if (id === eng.id || !(await confirmSwitch())) return
    onEngine?.(id === eng.active ? '' : id)
  }
  const all = data?.models || []
  const models = all.map((m) => ({ ...m, label: m.label || shortModel(m.id) }))
  const def = defaultModel || data?.default || ''
  const next = chosen || def
  const moved = !!real && !!lastEngine && !!eng.id && lastEngine !== eng.id   // the next turn changes engine
  const shown = moved ? next : real || next
  const differs = !moved && !!real && !!next && !matchesModel(real, next)
  const label = shown ? modelLabel(shown, models) : moved || eng.own ? caps?.label || eng.id : t('sessions.model.default')   // no model named: the engine's name says more than "Default"
  const canEffort = !!onEffort && !!caps?.effort.length
  const tip = differs
    ? t('sessions.model.differs', { real: modelLabel(real, models), next: modelLabel(next, models) })
    : real
      ? t('sessions.model.answered', { model: modelLabel(real, models) })
      : t('sessions.model.next', { model: next ? modelLabel(next, models) : t('sessions.model.default') })
  const pick = async (model: string) => {
    const target = model || def
    const ctx = contextTokens ?? 0
    if (real && target && ctx >= SWITCH_WARN_TOKENS && !matchesModel(real, target)) {
      const ok = await confirm({
        title: t('sessions.switchModel.title'),
        description: t('sessions.switchModel.desc', { tokens: `${Math.round(ctx / 1000)}k` }),
        confirmText: t('sessions.switchModel.confirm'),
      })
      if (!ok) return
    }
    onChange(model)
  }
  const known = models.some((m) => m.id === chosen) || !chosen
  const own = known ? models.filter((m) => m.base) : [...models.filter((m) => m.base), { id: chosen, label: shortModel(chosen), provider: '', base: true, missing: '', free: false }]
  const favs = models.filter((m) => !m.base)
  const item = (m: (typeof models)[number]) => (
    <DropdownMenuItem key={m.id} disabled={!!m.missing} onSelect={() => void pick(m.id)}>
      <span className="flex size-4 items-center justify-center">{chosen === m.id && <Check className="!text-foreground" />}</span>
      <span className="min-w-0 flex-1 truncate" title={m.id}>{m.label || modelLabel(m.id)}</span>
      {real === m.id && <span className="text-[10px] text-muted-foreground">{t('sessions.model.lastUsed')}</span>}
      {m.free && <span className="text-[10px] text-success">free</span>}
      {/* a favourite whose provider has no key: greyed, the reason written (no tooltip on a touch screen) */}
      {m.missing ? (
        <span className="shrink-0 text-[10px] text-warning">{t('engoff.noKey', { provider: m.provider || '?' })}</span>
      ) : (
        m.provider && <span className="shrink-0 text-[10px] text-muted-foreground">{m.provider}</span>
      )}
    </DropdownMenuItem>
  )
  return (
    <DropdownMenu>
      <Tooltip content={tip}>
        <DropdownMenuTrigger asChild disabled={disabled}>
          <button
            type="button"
            aria-label={`${t('sessions.model.label')}: ${label}`}
            className={cn(
              'inline-flex h-8 min-w-0 items-center gap-1.5 rounded-md px-2 text-xs font-medium text-muted-foreground transition hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none disabled:opacity-50 max-md:h-10',
              compact && 'h-7 px-1.5',
            )}
          >
            {eng.own ? <EngineLogo id={eng.id} label={caps?.label} className="size-3.5" /> : <Cpu className="size-3.5 shrink-0" />}
            {/* narrow composer (the gauge's ring look): the icon only, the tooltip and the menu name the model */}
            <span className="truncate @max-md:hidden">{label}</span>
            {canEffort && effort && caps?.effort.includes(effort) && <span className="shrink-0 text-[10px] text-muted-foreground/80 @max-md:hidden">· {t(`effort.${effort}`)}</span>}
            {differs && (
              <span className="shrink-0 rounded bg-warning/15 px-1 text-[10px] whitespace-nowrap text-warning">
                → {modelLabel(next, models)}
              </span>
            )}
            <ChevronDown className="size-3 shrink-0 opacity-60" />
          </button>
        </DropdownMenuTrigger>
      </Tooltip>
      <DropdownMenuContent align="start" className="w-72">
        <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">
          {data?.label && <span className="block font-medium text-foreground" data-testid="model-engine">{data.label}</span>}
          {real ? t('sessions.model.answered', { model: modelLabel(real, models) }) : t('sessions.model.nextTurn')}
        </DropdownMenuLabel>
        {engines.length > 0 && (
          <>
            <DropdownMenuSeparator />
            <div role="group" aria-label={t('engpick.label')} data-testid="engine-choice">
              {engines.map((e) => (
                <DropdownMenuItem key={e.id} onSelect={() => void pickEngine(e.id)} data-testid={`engine-${e.id}`}>
                  <span className="flex size-4 items-center justify-center">{e.id === eng.id && <Check className="!text-foreground" />}</span>
                  <EngineLogo id={e.id} label={e.label} className="size-4" />
                  <span className="min-w-0 flex-1 truncate">{e.label}</span>
                  {e.id === eng.active && <span className="shrink-0 text-[10px] text-muted-foreground">{t('engpick.default')}</span>}
                </DropdownMenuItem>
              ))}
            </div>
            <DropdownMenuLabel className="pt-2 text-xs font-normal text-muted-foreground">{t('sessions.model.label')}</DropdownMenuLabel>
          </>
        )}
        {engines.length === 0 && <DropdownMenuSeparator />}
        <DropdownMenuItem onSelect={() => void pick('')}>
          <span className="flex size-4 items-center justify-center">{!chosen && <Check className="!text-foreground" />}</span>
          <span className="flex-1">{t('sessions.model.default')}</span>
          {def && <span className="text-xs text-muted-foreground">{modelLabel(def, models)}</span>}
        </DropdownMenuItem>
        {own.map(item)}
        {favs.length > 0 && <DropdownMenuSeparator />}
        {favs.map(item)}
        {canEffort && <EffortRow effort={effort || ''} onEffort={onEffort!} levels={caps?.effort || []} />}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** The context left before the next compaction, next to the model picker of a composer. The threshold is the
 *  server's (runner._auto_compact): `auto_compact_tokens` raised to 100k, capped by the model's window
 *  (resume.fit: window - 70k, never under half of it). Automatic compaction off: the model's window.
 *  `setting`: the session's own threshold when it has one (Session.compact_tokens: Jarvis's conversation).
 *  Two looks from the toolbar's width (`@container` of the composer bar): a bar + "75 % · 188k / 250k" with room,
 *  a ring + "75 %" without. */
export function CompactGauge({ tokens, window: reported, model, realModel, setting }: { tokens: number | null | undefined; window?: number | null; model?: string | null; realModel?: string | null; setting?: number | null }) {
  const t = useT()
  const { data: claude } = useClaudeStatus()
  if (!tokens) return null
  const windows = Object.fromEntries((claude?.models || []).map((m) => [m.id, m.context_window]))
  const win = windowOf(tokens, reported, { chosen: model || claude?.default_model || null, real: realModel, windows })
  const at = compactAt(setting ?? claude?.auto_compact_tokens, win) // `setting`: the session's own threshold (Jarvis)
  const max = at ?? win
  const pct = Math.round(Math.min(1, tokens / max) * 100)
  const tip = at
    ? t('cgauge.tip', { at: fmtTokens(at), left: fmtTokens(Math.max(0, at - tokens)), used: fmtTokens(tokens), window: fmtTokens(win) })
    : t('cgauge.off', { used: fmtTokens(tokens), window: fmtTokens(win), pct })
  return (
    <Tooltip content={<span className="block max-w-72 whitespace-normal">{tip}</span>}>
      <span
        tabIndex={0}
        className="inline-flex h-7 shrink-0 items-center gap-1.5 rounded px-1 text-[11px] text-muted-foreground tabular-nums outline-none focus-visible:ring-2 focus-visible:ring-ring"
        aria-label={t('sessions.context', { used: fmtTokens(tokens), max: fmtTokens(max), pct })}
        data-testid="compact-gauge"
      >
        {/* narrow: a ring that fills up (r = 6 -> circumference 37.7) */}
        <svg viewBox="0 0 16 16" className="size-3.5 -rotate-90 @md:hidden" aria-hidden>
          <circle cx="8" cy="8" r="6" fill="none" strokeWidth="2.5" className="stroke-muted" />
          <circle cx="8" cy="8" r="6" fill="none" strokeWidth="2.5" strokeLinecap="round" className="stroke-primary transition-[stroke-dasharray] duration-500 ease-out" strokeDasharray={`${Math.max(1.5, (pct / 100) * 37.7)} 37.7`} />
        </svg>
        {/* wide: a bar */}
        <span className="relative hidden h-1.5 w-12 overflow-hidden rounded-full bg-muted @md:block" aria-hidden>
          <span className="absolute inset-y-0 left-0 rounded-full bg-primary transition-[width] duration-500 ease-out" style={{ width: `${Math.max(4, pct)}%` }} />
        </span>
        <span>
          {pct} %<span className="hidden @md:inline"> · {fmtTokens(tokens)} / {fmtTokens(max)}</span>
        </span>
      </span>
    </Tooltip>
  )
}

/** Tokens at which the server compacts a session (null: automatic compaction off). Mirrors runner._auto_compact. */
function compactAt(setting: number | null | undefined, window: number | null | undefined): number | null {
  if (!setting || setting <= 0) return null
  const limit = Math.max(setting, 100_000)
  if (!window || window <= 0) return limit
  return Math.min(limit, Math.max(window - 70_000, Math.floor(window / 2)))
}

export function StateBadge({ session }: { session: Pick<Session, 'state' | 'queue' | 'error'> }) {
  const t = useT()
  if (session.state === 'running')
    return (
      <Badge variant="outline" className="gap-1.5 border-primary/30 text-primary">
        <StatusDot tone="running" pulse className="size-1.5" />
        {t('sessions.state.running')}
      </Badge>
    )
  if (session.state === 'error')
    return (
      <Tooltip content={session.error || undefined}>
        <Badge variant="destructive">{t('sessions.state.error')}</Badge>
      </Tooltip>
    )
  return null
}
