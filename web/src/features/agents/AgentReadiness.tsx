// Agents that run alone: its readiness on the profile (GET .../check: keys, MCP servers, paths of its role, its last
// runs; each problem with its fix) and the MCP servers pinned for its turns (agent.json `mcp`, in its settings).
import * as React from 'react'
import { AlertTriangle, CheckCircle2, ChevronRight, Info, XCircle } from 'lucide-react'
import { useT } from '@/i18n'
import { useAgentCheck, useMcp } from '@/lib/queries'
import type { AgentCheckItem } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Checkbox } from '@/components/ui'
import { serversFor } from '@/features/mcp/visible'

const ICON = { error: XCircle, warning: AlertTriangle, info: Info } as const
const TONE = { error: 'text-destructive', warning: 'text-warning', info: 'text-muted-foreground' } as const

function Item({ x }: { x: AgentCheckItem }) {
  const Icon = ICON[x.level]
  return (
    <li className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-1.5 gap-y-0.5" data-testid={`agent-check-${x.code}`}>
      <Icon className={cn('mt-0.5 size-3.5 shrink-0', TONE[x.level])} />
      <span className="[overflow-wrap:anywhere]">{x.text}</span>
      {x.fix && <code className="col-start-2 rounded bg-muted px-1.5 py-0.5 font-mono text-[11px] [overflow-wrap:anywhere] text-muted-foreground">{x.fix}</code>}
    </li>
  )
}

/** "Ready" or "N problems" on the profile; a click unfolds the list with each fix. */
export function ReadinessLine({ path }: { path: string }) {
  const t = useT()
  const { data } = useAgentCheck(path)
  const [open, setOpen] = React.useState(false)
  if (!data) return null
  const tone = data.errors ? 'text-destructive' : data.problems ? 'text-warning' : 'text-muted-foreground'
  return (
    <div className="grid gap-1.5" data-testid="agent-readiness">
      <button
        type="button"
        onClick={() => setOpen((x) => !x)}
        aria-expanded={open}
        className={cn('-mx-1 flex items-center gap-1.5 rounded-md px-1 py-0.5 text-left hover:bg-accent pointer-coarse:min-h-10', tone)}
      >
        {data.ready ? <CheckCircle2 className="size-3.5 shrink-0" /> : <AlertTriangle className="size-3.5 shrink-0" />}
        <span className="min-w-0 flex-1 truncate">{data.ready ? t('agents.ready.ok') : t('agents.ready.problems', { count: data.problems })}</span>
        <ChevronRight className={cn('size-3.5 shrink-0 transition-transform', open && 'rotate-90')} />
      </button>
      {open && (
        <ul className="grid gap-2 pl-1" data-testid="agent-readiness-list">
          {data.items.map((x, i) => (
            <Item key={i} x={x} />
          ))}
        </ul>
      )}
    </div>
  )
}

/** The MCP servers of Claude Code (Settings -> MCP) loaded in each of its turns: checkboxes. A pinned server that is
 *  no longer set up stays listed, so it can be unchecked. */
export function McpPins({ value, onChange, folder }: { value: string[]; onChange: (names: string[]) => void; /** the agent's folder: only the servers its runs load are offered */ folder?: string }) {
  const t = useT()
  const { data } = useMcp()
  const offered = folder ? serversFor(data?.servers || [], folder) : data?.servers || []
  const names = Array.from(new Set([...offered.map((s) => s.name), ...value])).sort((a, b) => a.localeCompare(b))
  if (!names.length) return <p className="text-xs text-muted-foreground">{t('agents.settings.mcpNone')}</p>
  return (
    <div className="grid max-h-56 gap-1.5 overflow-y-auto sm:grid-cols-2" data-testid="agent-mcp-pins">
      {names.map((n) => (
        <label key={n} className="flex min-w-0 items-center gap-2 text-[13px] pointer-coarse:min-h-10">
          <Checkbox checked={value.includes(n)} onCheckedChange={(v) => onChange(v === true ? [...value, n] : value.filter((k) => k !== n))} />
          <span className="truncate font-mono">{n}</span>
        </label>
      ))}
    </div>
  )
}
