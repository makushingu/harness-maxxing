// Which window a path belongs to (the Windows layout, features/desktop): one window per app.

/** `/sessions/abc?x` -> `/sessions`, `/x/radar/y` -> `/x/radar`, the dashboard -> `/`. Paths that only redirect
 *  take the app they lead to (routes.tsx). */
export function appOf(path: string): string {
  const p = path.split(/[?#]/)[0].toLowerCase()
  const seg = p.split('/').filter(Boolean)
  if (!seg.length) return '/'
  if (seg[0] === 'x') return seg[1] ? `/x/${seg[1]}` : '/settings'
  if (seg[0] === 'crons' || seg[0] === 'browser') return '/settings'
  return `/${seg[0]}`
}

/** A path of this app only (never another origin: `//host`, a scheme). */
export const safePath = (path: unknown): path is string => typeof path === 'string' && path.startsWith('/') && !path.startsWith('//') && !path.includes('\\')

/** The address a window shows once the desktop is on another project space (`project`; '' = every project): the
 *  window stays, what it shows follows. Sessions drops the session it named (the open sessions of the space come
 *  back with it), Tasks the project it named, an agent of another project gives way to the list, and Files (at its start, or inside
 *  another project) goes to the project's folder (`folder`, when it is known). Any other address is kept. */
export function addressIn(path: string, project: string, folder?: string | null): string {
  const [pathname, query = ''] = path.split('#')[0].split('?')
  const q = new URLSearchParams(query)
  const app = appOf(path)
  if (app === '/sessions') return '/sessions'
  if (app === '/tasks' && q.has('project')) {
    q.delete('project')
    const s = q.toString()
    return s ? `${pathname}?${s}` : pathname
  }
  if (app === '/agents' && project) {
    const of = pathname.split('/').filter(Boolean)[1]
    if (of && decodeURIComponent(of) !== project) return '/agents'
  }
  if (app === '/files' && project && folder) {
    const at = q.get('path')
    const projects = folder.slice(0, folder.lastIndexOf('/') + 1)
    if (!at || (at.startsWith(projects) && at !== folder && !at.startsWith(`${folder}/`))) return `/files?path=${encodeURIComponent(folder)}`
  }
  return path
}

/** True when the space of `project` ('' = every project), coming on screen from the space `space`, sends the Files
 *  window (at `files`, undefined when it is not open) to another folder: a file it edits would be unmounted. */
export function spaceMovesFiles(files: string | undefined, space: string, project: string | null,
  ws: { root: string; projects: { name: string; path: string }[] } | null | undefined): boolean {
  const to = project || ''
  if (files === undefined || to === space) return false
  const p = to ? ws?.projects.find((x) => x.name === to) : null
  const folder = p && ws?.root ? `${ws.root.replace(/\/$/, '')}/${p.path}` : null
  return addressIn(files, to, folder) !== files
}
