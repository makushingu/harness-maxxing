// Windows layout (Settings -> Appearance -> Layout -> Windows): every page of the app is a window of a desktop.
// A window is the app itself in a same-origin <iframe> (features/desktop/Desktop.tsx): the page does not know it, so
// every page, extension page and future page works in a window without a line of its own. This file is the small
// bridge between a window (the framed app) and the desktop that holds it (the top document).
//
//   desktop (top)  window.__mxDesktop = Host        what a window may ask: open a path, take the focus...
//   window (frame) window.__mxNavigate = fn         how the desktop sends a path to a window already open
//
// Same origin only: a frame of another origin can neither read `frameElement` nor reach the host.

export type Host = {
  /** Go to `path`: the window of its app opens (or comes to the front) and shows it. */
  open: (path: string) => void
  /** The window was clicked or took the keyboard: it comes to the front. */
  focus: (id: string) => void
  /** The window's page changed (its own links): the desktop remembers where it is. */
  located: (id: string, path: string) => void
  /** Ctrl K pressed in a window: the palette is the desktop's. */
  palette: () => void
  /** The desktop's live stream of server events (lib/sse.ts): its windows listen to it instead of opening one each
   *  (a browser allows about six connections to a server over HTTP/1.1: a desktop of windows would use them all). */
  bus: BusRelay
}

export type BusEvent = { type: 'invalidate'; data: unknown } | { type: 'reconnect'; downMs: number } | { type: 'status'; status: string }
export type BusRelay = {
  status: () => string
  /** Returns the way to stop listening. */
  subscribe: (fn: (e: BusEvent) => void) => () => void
}

declare global {
  interface Window {
    __mxDesktop?: Host
    __mxNavigate?: (path: string) => void
  }
}

/** The attribute the desktop puts on a window's <iframe>: its window id. */
export const FRAME_ATTR = 'data-mx-window'

let cached: { id: string; host: Host } | null | undefined

/** This document is a window of the desktop: its id and its host. Null in a tab of its own (the usual case), in a
 *  frame of anything else, or when the top document is not showing the desktop. Decided once per page load. */
export function framed(): { id: string; host: Host } | null {
  if (cached !== undefined) return cached
  cached = null
  try {
    if (window.parent === window) return cached
    const id = window.frameElement?.getAttribute(FRAME_ATTR)
    const host = window.parent.__mxDesktop
    if (id && host) cached = { id, host }
  } catch {
    // a frame of another origin: not ours
  }
  return cached
}

/** The app a path belongs to: one window per app. `/sessions/abc?x` -> `/sessions`, `/x/radar/y` -> `/x/radar`,
 *  the dashboard -> `/`. Paths that only redirect take the app they lead to (routes.tsx). */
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
