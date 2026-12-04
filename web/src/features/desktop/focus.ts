// The project in focus: the project filter of the Windows layout (the top bar of features/desktop). With a project
// chosen, the pages show that project only (the sessions list, the agents, the tasks, the files start in its
// folder) and the desktop shows its topics as folders. It is a filter, never another setup: the open sessions are
// the one list of every layout and device, the ones of other projects are only kept off the screen
// (pages/sessions/store.ts `showOnly`) and come back with « All ». The windows stay where they are and show the
// project (paths.ts `addressIn`). '' / null = every project. It is one shared value read by the pages (`useFocusProject`), so another layout can offer the same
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

/** Filter on a project (null / '' = every project): the windows stay and show it (`ws`, the workspace when the
 *  caller has it: Files then goes to the project's folder). Back to every project, the open sessions the filter
 *  kept off the screen are back at once, on any page; a project's are sorted by the Sessions page (it knows
 *  which project each session is in). */
export function setFocusProject(project: string | null, ws?: WorkspaceTree | null) {
  const to = project || ''
  const from = useDesktop.getState().space
  if (!to) useSessionsUI.getState().showOnly(null)
  if (from === to) return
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
