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
