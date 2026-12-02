// The project in focus: the project space of the Windows layout (the top bar of features/desktop). In a space, the
// pages show that project only (the sessions list, the agents, the tasks, the files start in its folder), the
// desktop shows its topics as folders, and the space has its own open sessions. The windows are the same in every
// space: they stay where they are and show the project (paths.ts `addressIn`). '' / null =
// every project. It is one shared value read by the pages (`useFocusProject`), so another layout can offer the same
// focus later with a button of its own; today only the desktop sets it, and it is off outside the Windows layout.
import { useQuery } from '@tanstack/react-query'
import { workspaceQuery } from '@/lib/queries/workspace'
import type { WorkspaceTree } from '@/lib/types'
import { useSessionsUI } from '@/pages/sessions/store'
import { useDesktopOn } from './on'
import { useDesktop } from './store'

/** The project the app is focused on, or null (every project; always null outside the Windows layout, and for a
 *  project that no longer exists). */
export function useFocusProject(): string | null {
  const on = useDesktopOn()
  const space = useDesktop((s) => s.space)
  const { data: gone } = useQuery({ ...workspaceQuery(), enabled: on && !!space, select: (d) => !d.projects.some((p) => p.name === space) })
  return on && space && !gone ? space : null
}

/** Show the space of a project (null / '' = every project): its open sessions come back, the windows stay and show
 *  it (`ws`, the workspace when the caller has it: Files then goes to the project's folder). */
export function setFocusProject(project: string | null, ws?: WorkspaceTree | null) {
  const to = project || ''
  const from = useDesktop.getState().space
  if (from === to) return
  useSessionsUI.getState().swapSpace(from, to)
  const p = to ? ws?.projects.find((x) => x.name === to) : null
  useDesktop.getState().setSpace(to, p && ws?.root ? `${ws.root.replace(/\/$/, '')}/${p.path}` : null)
}

/** The project an address of the Sessions page is about (`/sessions?path=projects/acme/…`: a session's or a topic's
 *  folder), null for any other address: opened from another space (a notification, the palette, a link), it takes
 *  the desktop to its project's space. */
export function projectOfAddress(path: string): string | null {
  const [pathname, query = ''] = path.split('#')[0].split('?')
  const seg = pathname.split('/').filter(Boolean)
  if (seg[0] !== 'sessions') return null
  const p = new URLSearchParams(query).get('path') || ''
  return /^projects\/([^/]+)/.exec(p)?.[1] ?? null
}
