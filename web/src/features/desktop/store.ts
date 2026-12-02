// The windows of the desktop (features/desktop): which are open, where, in which order. Kept in this browser
// (localStorage `mx-desktop`), so a reload finds the desktop as it was.
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { appOf, safePath } from './paths'

export type Rect = { x: number; y: number; w: number; h: number }
export type Win = Rect & {
  /** its app (paths.ts appOf): one window per app */
  id: string
  /** the address its page is drawn at (the address bar's while it is the front window) */
  path: string
  /** fills the desktop; `back` is the rectangle it returns to */
  max: boolean
  /** snapped to a half of the desktop */
  snap: 'left' | 'right' | null
  back: Rect | null
  /** put away in the dock (its page stays mounted) */
  min: boolean
}

export const MIN_W = 480
export const MIN_H = 320

type State = {
  wins: Win[]
  /** back to front; the last one that is not minimized has the focus */
  order: string[]
  /** the project space on screen ('' = every project): focus.ts */
  space: string
  /** the windows of the other spaces, as they were left */
  spaces: Record<string, { wins: Win[]; order: string[] }>
  /** show another space: the windows on screen are put away, its own come back (focus.ts `setFocusProject`) */
  setSpace: (space: string) => void
  open: (path: string, area?: { w: number; h: number }) => void
  close: (id: string) => void
  focus: (id: string) => void
  minimize: (id: string) => void
  place: (id: string, r: Partial<Rect> & { max?: boolean; snap?: Win['snap']; back?: Rect | null }) => void
  toggleMax: (id: string) => void
}

/** The window with the focus: the front one that is not minimized. */
export function focused(s: Pick<State, 'wins' | 'order'>): Win | undefined {
  for (let i = s.order.length - 1; i >= 0; i--) {
    const w = s.wins.find((x) => x.id === s.order[i])
    if (w && !w.min) return w
  }
  return undefined
}

/** A new window's place: 3/4 of the desktop at most, each one a step lower and to the right of the last. */
function firstRect(n: number, area: { w: number; h: number }): Rect {
  const step = (n % 5) * 26
  // above the dock (76 px), whatever its step
  const room = area.h - 76 - 16
  const w = Math.max(MIN_W, Math.min(1180, Math.round(area.w * 0.78)))
  const h = Math.max(MIN_H, Math.min(820, room - 4 * 26))
  return { x: Math.max(0, Math.round((area.w - w) / 2) - 52 + step), y: 12 + step, w, h }
}

const front = (order: string[], id: string) => [...order.filter((x) => x !== id), id]

export const useDesktop = create<State>()(
  persist(
    (set, get) => ({
      wins: [],
      order: [],
      space: '',
      spaces: {},
      setSpace: (space) =>
        set((s) => {
          if (space === s.space) return s
          const spaces = { ...s.spaces, [s.space]: { wins: s.wins, order: s.order } }
          const next = spaces[space] || { wins: [], order: [] }
          delete spaces[space]
          return { space, spaces, wins: next.wins, order: next.order }
        }),
      open: (path, area = { w: window.innerWidth, h: window.innerHeight - 40 }) => {
        if (!safePath(path)) return
        const id = appOf(path)
        const cur = get().wins.find((w) => w.id === id)
        if (!cur) {
          const win: Win = { id, path, ...firstRect(get().wins.length, area), max: false, snap: null, back: null, min: false }
          set((s) => ({ wins: [...s.wins, win], order: front(s.order, id) }))
          return
        }
        set((s) => ({ wins: s.wins.map((w) => (w.id === id ? { ...w, path, min: false } : w)), order: front(s.order, id) }))
      },
      close: (id) => set((s) => ({ wins: s.wins.filter((w) => w.id !== id), order: s.order.filter((x) => x !== id) })),
      focus: (id) =>
        set((s) => {
          const w = s.wins.find((x) => x.id === id)
          if (!w || (!w.min && s.order[s.order.length - 1] === id)) return s
          return { wins: w.min ? s.wins.map((x) => (x.id === id ? { ...x, min: false } : x)) : s.wins, order: front(s.order, id) }
        }),
      minimize: (id) => set((s) => ({ wins: s.wins.map((w) => (w.id === id ? { ...w, min: true } : w)) })),
      place: (id, r) => set((s) => ({ wins: s.wins.map((w) => (w.id === id ? { ...w, ...r } : w)) })),
      toggleMax: (id) =>
        set((s) => ({
          wins: s.wins.map((w) => {
            if (w.id !== id) return w
            if (w.max || w.snap) return { ...w, ...(w.back || {}), max: false, snap: null, back: null }
            return { ...w, max: true, back: { x: w.x, y: w.y, w: w.w, h: w.h } }
          }),
        })),
    }),
    {
      name: 'mx-desktop',
      version: 1,
      partialize: (s) => ({ wins: s.wins, order: s.order, space: s.space, spaces: s.spaces }),
      merge: (persisted, current) => {
        const p = (persisted || {}) as Partial<State>
        const num = (n: unknown, d: number) => (typeof n === 'number' && Number.isFinite(n) ? n : d)
        const read = (from: { wins?: unknown; order?: unknown } | undefined) => {
          const wins: Win[] = []
          for (const w of (Array.isArray(from?.wins) ? from.wins : []) as Win[]) {
            if (!w || !safePath(w.path) || appOf(w.path) !== w.id || wins.some((x) => x.id === w.id)) continue
            wins.push({ id: w.id, path: w.path, x: num(w.x, 40), y: num(w.y, 40), w: Math.max(MIN_W, num(w.w, 900)), h: Math.max(MIN_H, num(w.h, 600)), max: w.max === true, snap: w.snap === 'left' || w.snap === 'right' ? w.snap : null, back: w.back && typeof w.back === 'object' ? { x: num(w.back.x, 40), y: num(w.back.y, 40), w: Math.max(MIN_W, num(w.back.w, 900)), h: Math.max(MIN_H, num(w.back.h, 600)) } : null, min: w.min === true })
          }
          const ids = wins.map((w) => w.id)
          const order = [...new Set(((Array.isArray(from?.order) ? from.order : []) as string[]).filter((id) => ids.includes(id)))]
          for (const id of ids) if (!order.includes(id)) order.push(id)
          return { wins, order }
        }
        const space = typeof p.space === 'string' ? p.space : ''
        const spaces: State['spaces'] = {}
        for (const [k, v] of Object.entries(p.spaces && typeof p.spaces === 'object' ? p.spaces : {})) if (k !== space && v && typeof v === 'object') spaces[k] = read(v)
        return { ...current, ...read(p), space, spaces }
      },
    },
  ),
)
