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

/** The servers a folder loads, as Claude Code keeps them: one server per name among the folder's (the local one,
 *  else the .mcp.json nearest to the folder), and it hides a user one of the same name (never both). A .mcp.json
 *  server not approved is never loaded, so it hides nothing. */
export function serversFor(all: McpServer[], folder: string): McpServer[] {
  const seen = all.filter((s) => visibleFrom(s, folder) && !(s.scope === 'project' && s.approved === false))
  const depth = (s: McpServer) => (s.scope === 'local' ? Infinity : s.where.rel === '.' ? 0 : (s.where.rel ?? '').replace(/\/+$/, '').length)
  const own = new Map<string, McpServer>()
  for (const s of seen) {
    if (s.scope === 'user') continue
    const cur = own.get(s.name)
    if (!cur || depth(s) > depth(cur)) own.set(s.name, s)
  }
  return seen.filter((s) => (s.scope === 'user' ? !own.has(s.name) : own.get(s.name) === s))
}
