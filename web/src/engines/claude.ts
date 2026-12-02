// What only Claude Code's own names tell. Used through '@/engines' (legacyKind, authServer), never directly:
// the rest of the interface reads Harness events (a tool's `kind`, its `server`).
import type { ToolKind } from '@/lib/types'

/** What a tool of Claude Code does, by its name: for what only carries a name (an approval, a step stored before
 *  engines). Every `tool_use` event has its own `kind`, said by the server. */
export function claudeKind(name: string): ToolKind {
  if (name.startsWith('mcp__')) return 'mcp'
  if (/^(Bash|BashOutput|KillShell|KillBash)$/.test(name)) return 'shell'
  if (name === 'Read' || name === 'NotebookRead') return 'read'
  if (name === 'Write') return 'write'
  if (name === 'Edit' || name === 'MultiEdit' || name === 'NotebookEdit') return 'edit'
  if (name === 'Grep' || name === 'Glob' || name === 'LS') return 'search'
  if (name === 'WebFetch') return 'fetch'
  if (name === 'WebSearch') return 'web_search'
  if (name === 'Task' || name === 'Agent') return 'subagent'
  if (name === 'TodoWrite') return 'todo'
  if (name === 'Skill') return 'skill'
  if (name === 'ExitPlanMode' || name === 'EnterPlanMode') return 'plan'
  if (name === 'AskUserQuestion') return 'ask_user'
  return 'other'
}

/** Claude Code names the tools of a server mcp__<server>__<tool>, with every character outside [A-Za-z0-9_-] turned into "_". */
export function claudeAuthServer(tool: string): string | null {
  const m = /^mcp__(.+)__(?:authenticate|complete_authentication)$/.exec(tool)
  return m ? m[1] : null
}
