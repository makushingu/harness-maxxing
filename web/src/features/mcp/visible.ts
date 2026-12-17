import type { McpServer } from '@/lib/types'

/** Whether a session (or an agent) working in `folder` (workspace-relative: `projects/acme/topics/blog`) loads this
 *  server, as Claude Code does (server: engines/claude_mcp_auto.py `candidates`): a user server everywhere, a local
 *  one in its own folder only, a project one (.mcp.json) in its folder and the folders below. */
export function visibleFrom(s: McpServer, folder: string): boolean {
  if (s.scope === 'user') return true
  if (s.where.rel == null) return false
  const rel = s.where.rel === '.' ? '' : s.where.rel.replace(/\/+$/, '')
  const f = folder.replace(/^\/+|\/+$/g, '')
  if (s.scope === 'local') return rel === f
  return !rel || f === rel || f.startsWith(`${rel}/`)
}

/** The servers a folder loads: its own hide a user one of the same name (never both, as in Claude Code). */
export function serversFor(all: McpServer[], folder: string): McpServer[] {
  const seen = all.filter((s) => visibleFrom(s, folder))
  const own = new Set(seen.filter((s) => s.scope !== 'user').map((s) => s.name))
  return seen.filter((s) => s.scope !== 'user' || !own.has(s.name))
}
