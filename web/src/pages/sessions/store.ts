// Sessions page state (persisted per browser): open columns, widths, focus, tree folding.
// Columns have a stable `key` so a "new session" column that becomes a real session keeps its
// React identity (no remount flash) — only `kind`/`id` change.
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { arrange, type Slot } from './layouts'
import type { SentMention } from '@/lib/types'

/** What the sessions list is grouped by: `project` (projects > topics > sessions) or `session` (only the
 *  sessions, each labelled with its project › topic, most used first by default). */
export type ListBy = 'project' | 'session'
/** `used`: most used lately (turns, faded by the age of the last activity). */
export type FlatSort = 'used' | 'recent' | 'name' | 'created'
export const FLAT_SORTS: FlatSort[] = ['used', 'recent', 'name', 'created']

/** `below`: the column sits under the one before it (sessions share a column of the strip: 2 or 3 stacked).
 *  `wide`: without a set width, its column of the strip takes two shares of the room instead of one.
 *  `half`: its column of the strip takes half the strip's visible width and stays in place while the rest scrolls. */
export type Col = ({ key: string; kind: 'session'; id: string } | { key: string; kind: 'new'; path: string }) & { below?: boolean; wide?: boolean; half?: boolean }

/** Sessions one column of the strip holds at most. */
export const MAX_STACK = 3

/** At most MAX_STACK sessions per column of the strip: the first column is never `below`; only the top session of
 *  a column can be `wide`; `half` only on a session alone in its column, one at most. */
export function normalizeCols(cols: Col[]): Col[] {
  let changed = false
  let run = 0
  const out = cols.map((c, i) => {
    let d = c
    if (d.below && (i === 0 || run >= MAX_STACK)) {
      const { below: _b, ...rest } = d
      d = rest as Col
    }
    if (d.below && (d.wide || d.half)) {
      const { wide: _w, half: _h, ...rest } = d
      d = rest as Col
    }
    run = d.below ? run + 1 : 1
    if (d !== c) changed = true
    return d
  })
  let halves = 0
  const res = out.map((c, i) => {
    if (!c.half) return c
    // stacked (a session under it), or a second one: back to a plain column
    if (!out[i + 1]?.below && !halves++) return c
    changed = true
    const { half: _h, ...rest } = c
    return rest as Col
  })
  return changed ? res : cols
}

/** Index range [start, end] of the strip column (one session or a stack) that holds `cols[i]`. */
export function groupAt(cols: Col[], i: number): [number, number] {
  let start = i
  while (start > 0 && cols[start]?.below) start--
  let end = start
  while (cols[end + 1]?.below) end++
  return [start, end]
}

/** `cols` without `key`; when `key` was the top of a stack, the session under it becomes the top (else it would
 *  slide under whatever column comes before). `wide` / `half` leave with `key`. */
function detach(cols: Col[], key: string): Col[] {
  const i = cols.findIndex((c) => c.key === key)
  if (i < 0) return cols
  const out = cols.filter((c) => c.key !== key)
  const next = cols[i + 1]
  if (!cols[i].below && next?.below) out[i] = (({ below: _b, ...r }) => r as Col)(next)
  return out
}

/** When the other sessions leave and only a stack of two is left, the two go side by side, each on half of the
 *  strip (left = the top one): a stack is there to fit more sessions, not to keep two of them small. */
export function sideBySide(before: Col[], after: Col[], widths: Record<string, number>): { cols: Col[]; widths: Record<string, number> } {
  if (before.length <= 2 || after.length !== 2 || !after[1].below) return { cols: after, widths }
  const cols = after.map(({ below: _b, wide: _w, half: _h, ...c }) => c as Col)
  const { [cols[0].key]: _a, [cols[1].key]: _b2, ...rest } = widths
  return { cols, widths: rest }
}

/** What the strip was when the project filter first hid a session: the session each stacked one sat under, and
 *  the widths. A session comes back under the same one, its column at its width. */
export type HiddenLayout = { above: Record<string, string>; widths: Record<string, number> }

type Filtered = { cols: Col[]; widths: Record<string, number>; hidden: Col[]; hiddenOrder: string[]; hiddenLayout: HiddenLayout; focused: string | null }

/** The project filter (see `showOnly`): the new state, or null when nothing changes. */
export function filterCols(s: Filtered, inside: ((c: Col) => boolean) | null): Filtered | null {
  const out = inside ? s.cols.filter((c) => !inside(c)) : []
  const back = inside ? s.hidden.filter(inside) : s.hidden
  if (!out.length && !back.length) return null
  const first = !s.hidden.length
  const hiddenOrder = first ? s.cols.map((c) => c.key) : s.hiddenOrder
  const layout: HiddenLayout = first
    ? { above: Object.fromEntries(s.cols.flatMap((c, i) => (c.below && i > 0 ? [[c.key, s.cols[i - 1].key]] : []))), widths: { ...s.widths } }
    : s.hiddenLayout
  const rank = new Map(hiddenOrder.map((k, i) => [k, i]))
  let cols = s.cols
  for (const c of out) cols = detach(cols, c.key)
  // back where they were: among the sessions that were open then; the ones opened since stay after them
  const at = (c: Col) => rank.get(c.key) ?? hiddenOrder.length
  const sorted = [...cols, ...back].map((c, i) => ({ c, i })).sort((a, b) => at(a.c) - at(b.c) || a.i - b.i).map((x) => x.c)
  cols = normalizeCols(sorted.map((c, i) => (!c.below && i > 0 && layout.above[c.key] === sorted[i - 1].key ? { ...c, below: true } : c)))
  const widths = { ...s.widths }
  for (const c of cols) if (!c.below && widths[c.key] === undefined && typeof layout.widths[c.key] === 'number') widths[c.key] = layout.widths[c.key]
  const split = sideBySide(s.cols, cols, widths)
  const hidden = [...s.hidden.filter((c) => !back.includes(c)), ...out]
  const focused = split.cols.some((c) => c.key === s.focused) ? s.focused : (split.cols[0]?.key ?? null)
  return { cols: split.cols, widths: split.widths, hidden, hiddenOrder: hidden.length ? hiddenOrder : [],
    hiddenLayout: hidden.length ? layout : { above: {}, widths: {} }, focused }
}

/** Whether `key` can move one strip column to the left (-1) or right (+1): a session of a pair always can (it leaves
 *  the pair on that side). */
function canShift(cols: Col[], key: string, dir: -1 | 1): boolean {
  const i = cols.findIndex((c) => c.key === key)
  if (i < 0) return false
  if (cols[i].below || cols[i + 1]?.below) return true
  return dir < 0 ? i > 0 : i < cols.length - 1
}

export const ROW_SPLIT_MIN = 0.2
export const ROW_SPLIT_MAX = 0.8

type State = {
  cols: Col[]
  focused: string | null
  /** Column width in px by column key (absent = flexible). */
  widths: Record<string, number>
  /** Share of the height given to the top session where two share a column (0.2-0.8); three share it evenly. */
  rowSplit: number
  /** Tree node expanded flags: `p:<project>`, `t:<topic path>`, `a:<topic path>` (archived fold). */
  expanded: Record<string, boolean>
  treeHidden: boolean
  listBy: ListBy
  flatSort: FlatSort
  /** Sort direction of the `flat` layout (true = newest / Z first). */
  flatDesc: boolean
  setListBy: (by: ListBy) => void
  setFlatSort: (sort: FlatSort, desc?: boolean) => void
  /** Tree shows only these sessions (a badge was clicked); not persisted. */
  show: SessionShow | null
  setShow: (show: SessionShow | null) => void
  /** Rows folded by hand while a filter (search, running / unread) unfolds the tree; cleared when the filter changes. */
  narrowFolded: Record<string, boolean>
  setNarrowFolded: (nodes: Record<string, boolean>) => void
  /** Column whose layouts picker was opened from its menu (keyboard); not persisted. */
  layoutPicker: string | null
  setLayoutPicker: (key: string | null) => void
  /** Column being dragged by its grip (the layouts bar shows at the top); not persisted. */
  dragging: string | null
  setDragging: (key: string | null) => void
  /** Session a layout just moved: the strip scrolls smoothly to show it, once; not persisted. */
  reveal: string | null
  /** Drop beside a strip column: the line shows along every session of it (top key and side); not persisted. */
  dropBeside: { top: string; side: 'left' | 'right' } | null
  setDropBeside: (v: { top: string; side: 'left' | 'right' } | null) => void
  /** Session a dragged one would be stacked above / under (the dashed zone). In the store, not in the column: a drag
   *  that ends without a drop there (Escape, released elsewhere) must take the zone away too. */
  dropStack: { key: string; side: 'above' | 'below' } | null
  setDropStack: (v: { key: string; side: 'above' | 'below' } | null) => void
  openSession: (id: string, opts?: { focus?: boolean; after?: string | null }) => string
  openNew: (path: string) => string
  close: (key: string) => void
  closeSession: (id: string) => void
  becomeSession: (key: string, id: string) => void
  setNewPath: (key: string, path: string) => void
  focus: (key: string | null) => void
  move: (key: string, toIndex: number) => void
  /** Put `key` in its own strip column just left or right of the strip column holding `target`. */
  moveBeside: (key: string, target: string, side: 'left' | 'right') => void
  /** One strip column to the left / right (out of its pair first when it is stacked). */
  shift: (key: string, dir: -1 | 1) => void
  setWidth: (key: string, w: number | null) => void
  setRowSplit: (v: number) => void
  /** Put column `key` right under column `under` (whose strip column holds fewer than MAX_STACK). */
  stack: (key: string, under: string) => void
  /** Put column `key` above column `over` (the top of a strip column holding fewer than MAX_STACK): `key` takes its
   *  place, `over` goes under. */
  stackAbove: (key: string, over: string) => void
  /** Give a stacked session its own column again. */
  unstack: (key: string) => void
  /** 2x2: every second column goes under the one before it. */
  toGrid: () => void
  /** Back to one session per column. */
  toColumns: () => void
  /** A ready-made layout (`arrange`); widths go back to even shares. */
  applyLayout: (slots: Slot[], move?: { key: string; zone: number }) => void
  /** Maxxing mode: session `id` alone on the strip (its column kept if it is open); returns its column key. */
  solo: (id: string) => string
  /** Put back a saved arrangement (Maxxing mode off), plus the session on screen if it was not in it. */
  restoreLayout: (saved: { cols: Col[]; widths: Record<string, number> }) => void
  toggle: (node: string, value?: boolean) => void
  /** Set many tree nodes at once (expand / collapse all). */
  setExpanded: (nodes: Record<string, boolean>) => void
  setTreeHidden: (v: boolean) => void
  /** Tabs view: one session on screen, the open ones as chips above it (the columns stay as they are). */
  tabs: boolean
  setTabs: (v: boolean) => void
  /** Open sessions the project filter keeps off the screen (the Windows layout, features/desktop/focus.ts). They
   *  are still open: the same one list as `cols`, shared with the other devices; no filter, they are all in `cols`. */
  hidden: Col[]
  /** The order of every open session when the filter first hid some: they come back where they were. */
  hiddenOrder: string[]
  hiddenLayout: HiddenLayout
  /** The project filter: only the sessions `inside` says yes to stay on screen, the others wait in `hidden`
   *  (null: no filter, everything is back). Nothing is opened nor closed. */
  showOnly: (inside: ((c: Col) => boolean) | null) => void
}

/** A chip above the list: only the sessions running, unread, starred, or the latest ones. */
export type SessionShow = 'running' | 'unread' | 'favorites' | 'recent'

const uid = () => Math.random().toString(36).slice(2, 10)

export const useSessionsUI = create<State>()(
  persist(
    (set, get) => ({
      cols: [],
      focused: null,
      widths: {},
      rowSplit: 0.5,
      expanded: {},
      treeHidden: false,
      listBy: 'project',
      flatSort: 'used',
      flatDesc: true,
      setListBy: (listBy) => set({ listBy }),
      // A new criterion starts in its natural direction: newest first for dates, A to Z for names.
      setFlatSort: (flatSort, desc) => set({ flatSort, flatDesc: desc ?? flatSort !== 'name' }),
      openSession: (id, opts = {}) => {
        const { focus = true } = opts
        const existing = get().cols.find((c) => c.kind === 'session' && c.id === id)
        if (existing) {
          if (focus) set({ focused: existing.key })
          return existing.key
        }
        // one the project filter kept off the screen: asked for, it comes back (its own column)
        const waiting = get().hidden.find((c) => c.kind === 'session' && c.id === id)
        const col: Col = waiting ? { key: waiting.key, kind: 'session', id } : { key: uid(), kind: 'session', id }
        set((s) => {
          const cols = [...s.cols]
          const at = opts.after ? cols.findIndex((c) => c.key === opts.after) : -1
          if (at >= 0) cols.splice(at + 1, 0, col)
          else cols.push(col)
          return { cols, focused: focus ? col.key : s.focused, ...(waiting && { hidden: s.hidden.filter((c) => c !== waiting) }) }
        })
        return col.key
      },
      openNew: (path) => {
        // Reuse an untouched "new" column of the same topic instead of stacking duplicates.
        const existing = get().cols.find((c) => c.kind === 'new' && c.path === path)
        if (existing) {
          set({ focused: existing.key })
          return existing.key
        }
        const col: Col = { key: uid(), kind: 'new', path }
        set((s) => ({ cols: [...s.cols, col], focused: col.key }))
        return col.key
      },
      close: (key) =>
        set((s) => {
          const i = s.cols.findIndex((c) => c.key === key)
          if (i < 0) return s
          const { [key]: _w, ...left } = s.widths
          const { cols, widths } = sideBySide(s.cols, normalizeCols(detach(s.cols, key)), left)
          let focused = s.focused
          if (focused === key) focused = cols[Math.min(i, cols.length - 1)]?.key ?? null
          return { cols, widths, focused }
        }),
      closeSession: (id) => {
        const c = get().cols.find((x) => x.kind === 'session' && x.id === id)
        if (c) get().close(c.key)
        else if (get().hidden.some((x) => x.kind === 'session' && x.id === id)) set((s) => ({ hidden: s.hidden.filter((x) => !(x.kind === 'session' && x.id === id)) }))
      },
      becomeSession: (key, id) =>
        set((s) => {
          // If that session is somehow already open elsewhere, drop the duplicate.
          const dup = s.cols.find((c) => c.kind === 'session' && c.id === id && c.key !== key)
          const cols = normalizeCols(s.cols.filter((c) => c !== dup).map((c) => (c.key === key ? ({ key, kind: 'session', id, ...(c.below && { below: true }), ...(c.wide && { wide: true }), ...(c.half && { half: true }) } as Col) : c)))
          return { cols }
        }),
      setNewPath: (key, path) => {
        // that topic already has a new column (the draft is per topic): this one goes, that one takes the focus
        const other = get().cols.find((c) => c.kind === 'new' && c.path === path && c.key !== key)
        if (other) {
          get().close(key)
          set({ focused: other.key })
          return
        }
        set((s) => ({ cols: s.cols.map((c) => (c.key === key && c.kind === 'new' ? { ...c, path } : c)) }))
      },
      focus: (key) => {
        if (get().focused !== key) set({ focused: key })
      },
      move: (key, toIndex) =>
        set((s) => {
          const from = s.cols.findIndex((c) => c.key === key)
          if (from < 0) return s
          const { below: _b, ...moved } = s.cols[from]   // a moved session gets its own column
          const cols = detach(s.cols, key)
          let to = Math.max(0, Math.min(cols.length, toIndex))
          if (cols[to]?.below) {                            // never inside a stack
            const [start, end] = groupAt(cols, to)
            to = to >= from ? end + 1 : start
          }
          cols.splice(Math.max(0, to), 0, moved as Col)
          return { cols: normalizeCols(cols) }
        }),
      moveBeside: (key, target, side) =>
        set((s) => {
          const c = s.cols.find((x) => x.key === key)
          if (!c || key === target) return s
          const cols = detach(s.cols, key)
          const ti = cols.findIndex((x) => x.key === target)
          if (ti < 0) return s
          const [start, end] = groupAt(cols, ti)
          const { below: _b, ...moved } = c
          cols.splice(side === 'left' ? start : end + 1, 0, moved as Col)
          return { cols: normalizeCols(cols) }
        }),
      shift: (key, dir) => {
        const cols = get().cols
        const i = cols.findIndex((c) => c.key === key)
        if (i < 0 || !canShift(cols, key, dir)) return
        const side = dir < 0 ? 'left' : 'right'
        // in a pair: out of it, on that side of its partner
        if (cols[i].below) return get().moveBeside(key, cols[i - 1].key, side)
        if (cols[i + 1]?.below) return get().moveBeside(key, cols[i + 1].key, side)
        // alone: past the neighbouring strip column (a whole pair counts as one)
        const neighbour = dir < 0 ? groupAt(cols, i - 1)[0] : i + 1
        get().moveBeside(key, cols[neighbour].key, side)
      },
      setRowSplit: (v) => set({ rowSplit: Math.max(ROW_SPLIT_MIN, Math.min(ROW_SPLIT_MAX, v)) }),
      stack: (key, under) =>
        set((s) => {
          const target = s.cols.findIndex((c) => c.key === under)
          const t = s.cols[target]
          if (!t || key === under) return s
          const moving = s.cols.find((c) => c.key === key)
          if (!moving) return s
          const [start, end] = groupAt(s.cols, target)
          const already = s.cols.slice(start, end + 1).some((c) => c.key === key)
          if (!already && end - start + 1 >= MAX_STACK) return s
          const { wide: _w, half: _h, ...m } = moving
          const cols = detach(s.cols, key)
          cols.splice(cols.findIndex((c) => c.key === under) + 1, 0, { ...m, below: true } as Col)
          return { cols: normalizeCols(cols), focused: key }
        }),
      stackAbove: (key, over) =>
        set((s) => {
          const target = s.cols.findIndex((c) => c.key === over)
          const t = s.cols[target]
          if (!t || key === over || t.below) return s
          const moving = s.cols.find((c) => c.key === key)
          if (!moving) return s
          const [start, end] = groupAt(s.cols, target)
          const already = s.cols.slice(start, end + 1).some((c) => c.key === key)
          if (!already && end - start + 1 >= MAX_STACK) return s
          const { wide: _w, half: _h, below: _b, ...m } = moving
          const { wide, half, ...under } = t
          const cols = detach(s.cols, key)
          // `key` takes the strip column of `over` (its `wide` / `half` and saved width, kept under the top key) and `over` goes under it
          cols.splice(cols.findIndex((c) => c.key === over), 1, { ...m, ...(wide && { wide: true }), ...(half && { half: true }) } as Col, { ...under, below: true } as Col)
          const { [key]: _old, [over]: w, ...widths } = s.widths
          return { cols: normalizeCols(cols), widths: w == null ? widths : { ...widths, [key]: w }, focused: key }
        }),
      unstack: (key) => {
        // its own strip column, right after the stack it leaves (the others of the stack stay together)
        const cols = get().cols
        const i = cols.findIndex((c) => c.key === key)
        if (i > 0 && cols[i].below) get().moveBeside(key, cols[groupAt(cols, i)[0]].key, 'right')
        else if (i >= 0 && cols[i + 1]?.below) get().moveBeside(key, cols[i + 1].key, 'left')   // the top one: on its left
      },
      toGrid: () => set((s) => ({ cols: normalizeCols(s.cols.map((c, i) => (i % 2 ? { ...c, below: true } : (({ below: _b, ...r }) => r as Col)(c)))) })),
      toColumns: () => set((s) => ({ cols: s.cols.map((c) => (({ below: _b, ...r }) => r as Col)(c)) })),
      applyLayout: (slots, move) =>
        set((s) => ({ cols: arrange(s.cols, slots, move), widths: {}, focused: move?.key ?? s.focused, reveal: move?.key ?? null })),
      solo: (id) => {
        const { cols, focused } = get()
        // the column on screen is reused (same key: its place stays, only the session in it changes); else the
        // session's own column, else a new one
        const keep = cols.length === 1 ? cols[0] : cols.find((x) => x.kind === 'session' && x.id === id) || cols.find((x) => x.key === focused)
        const col: Col = { key: keep?.key ?? uid(), kind: 'session', id }
        set({ cols: [col], focused: col.key })
        return col.key
      },
      restoreLayout: (saved) =>
        set((s) => {
          const ids = new Set(saved.cols.flatMap((c) => (c.kind === 'session' ? [c.id] : [])))
          const keys = new Set(saved.cols.map((c) => c.key))
          // sessions by id (solo reuses the key of the column on screen for another session), new columns by key;
          // one whose key is taken by the saved layout gets a fresh one
          const renamed: Record<string, string> = {}
          const extra = s.cols
            .filter((c) => (c.kind === 'session' ? !ids.has(c.id) : !keys.has(c.key)))
            .map(({ below: _b, wide: _w, half: _h, ...r }) => {
              if (!keys.has(r.key)) return r as Col
              renamed[r.key] = uid()
              return { ...r, key: renamed[r.key] } as Col
            })
          const cols = normalizeCols([...saved.cols, ...extra])
          const cur = s.cols.find((c) => c.key === s.focused)
          const focused =
            (cur?.kind === 'session' ? cols.find((c) => c.kind === 'session' && c.id === cur.id) : cols.find((c) => c.key === (renamed[s.focused ?? ''] ?? s.focused)))?.key ?? cols[0]?.key ?? null
          return { cols, widths: saved.widths, focused }
        }),
      setWidth: (key, w) =>
        set((s) => {
          const { [key]: _old, ...rest } = s.widths
          return { widths: w == null ? rest : { ...rest, [key]: Math.round(w) } }
        }),
      toggle: (node, value) => set((s) => ({ expanded: { ...s.expanded, [node]: value ?? !s.expanded[node] } })),
      setExpanded: (nodes) => set((s) => ({ expanded: { ...s.expanded, ...nodes } })),
      setTreeHidden: (treeHidden) => set({ treeHidden }),
      tabs: true,
      setTabs: (tabs) => set({ tabs }),
      show: null,
      setShow: (show) => set({ show }),
      narrowFolded: {},
      setNarrowFolded: (narrowFolded) => set({ narrowFolded }),
      layoutPicker: null,
      setLayoutPicker: (layoutPicker) => set({ layoutPicker }),
      dragging: null,
      reveal: null,
      setDragging: (dragging) => set(dragging ? { dragging } : { dragging, dropBeside: null, dropStack: null }),
      dropBeside: null,
      setDropBeside: (dropBeside) => {
        const cur = get().dropBeside
        if (cur?.top !== dropBeside?.top || cur?.side !== dropBeside?.side) set({ dropBeside })
      },
      hidden: [],
      hiddenOrder: [],
      hiddenLayout: { above: {}, widths: {} },
      showOnly: (inside) => set((s) => filterCols(s, inside) ?? s),
      dropStack: null,
      setDropStack: (dropStack) => {
        const cur = get().dropStack
        if (cur?.key !== dropStack?.key || cur?.side !== dropStack?.side) set({ dropStack })
      },
    }),
    {
      name: 'mx-sessions',
      version: 2,
      // v1 had a third layout, `flat` (sessions only): it became the `session` list, most used first.
      migrate: (persisted, version) => {
        const p = (persisted || {}) as Record<string, unknown>
        if (version < 2) {
          if (p.treeMode === 'flat') p.listBy = 'session'
          p.flatSort = 'used'
        }
        return p as unknown as State
      },
      partialize: (s) => ({
        cols: s.cols,
        focused: s.focused,
        widths: s.widths,
        rowSplit: s.rowSplit,
        expanded: s.expanded,
        treeHidden: s.treeHidden,
        tabs: s.tabs,
        listBy: s.listBy,
        flatSort: s.flatSort,
        flatDesc: s.flatDesc,
        hidden: s.hidden,
        hiddenOrder: s.hiddenOrder,
        hiddenLayout: s.hiddenLayout,
      }),
      // Unknown values (older or edited storage) fall back to the defaults.
      merge: (persisted, current) => {
        const p = { ...current, ...(persisted as Partial<State>) }
        // Tabs is the mode of a new browser. One that already stored its sessions keeps its choice; stored before
        // the choice existed, it showed columns: it stays in Zones.
        if (persisted && typeof (persisted as Partial<State>).tabs !== 'boolean') p.tabs = false
        if (p.listBy !== 'session') p.listBy = 'project'
        p.cols = normalizeCols(Array.isArray(p.cols) ? p.cols : [])
        if (typeof p.rowSplit !== 'number' || !(p.rowSplit >= ROW_SPLIT_MIN && p.rowSplit <= ROW_SPLIT_MAX)) p.rowSplit = 0.5
        if (!FLAT_SORTS.includes(p.flatSort)) p.flatSort = 'used'
        p.flatDesc = p.flatSort !== 'name'             // no reverse button: always the natural order
        // (the one-level-at-a-time layout, `treeMode` / `drill`, is gone: the tree only)
        delete (p as { treeMode?: unknown; drill?: unknown }).treeMode
        delete (p as { drill?: unknown }).drill
        // (the Favorites / Recent blocks on top became the chips of the same names: `show`)
        for (const k of ['showFavorites', 'showRecent', 'recentCount']) delete (p as Record<string, unknown>)[k]
        // (the open sessions each project space once kept for itself, `spaces`, are dropped: one list, filtered)
        delete (p as { spaces?: unknown }).spaces
        const open = new Set(p.cols.map((c) => c.key))
        p.hidden = (Array.isArray(p.hidden) ? p.hidden : []).filter((c) => c && typeof c.key === 'string' && !open.has(c.key))
        p.hiddenOrder = Array.isArray(p.hiddenOrder) ? p.hiddenOrder.filter((k) => typeof k === 'string') : []
        const lay = (p.hiddenLayout ?? {}) as Partial<HiddenLayout>
        const rec = (o: unknown, t: string) => Object.fromEntries(Object.entries(o && typeof o === 'object' ? o : {}).filter(([, v]) => typeof v === t))
        p.hiddenLayout = { above: rec(lay.above, 'string') as Record<string, string>, widths: rec(lay.widths, 'number') as Record<string, number> }
        return p
      },
    },
  ),
)

/* ---------------------------------------------------------------- Local "pending" messages
 * Messages sent from this tab that are not in the log yet: shown as an optimistic bubble (sent while
 * idle) or in the queue stack (sent while running), removed when the matching `user` event arrives. */
export type Pending = { lid: string; text: string; attachments: string[]; queued: boolean; at: number; /** Its outbox id, sent as `client_id`: found again in the event's `client_ids`. */ cid?: string; /** A voice message being sent. */ voice?: boolean; /** The @ it names (chips until the log has it). */ mentions?: SentMention[] }

type PendingState = {
  bySession: Record<string, Pending[]>
  add: (sid: string, p: Omit<Pending, 'lid' | 'at'>) => string
  /** The server queued it, or not (the answer of the send): changes it in place (gone if already settled). */
  setQueued: (sid: string, lid: string, queued: boolean) => void
  remove: (sid: string, lid: string) => void
  /** A `user` event arrived: drop every pending it carries (`ids`: the server merges the messages sent while a turn
   *  runs, or held behind a summary, into ONE event with all their ids and the texts joined), else the first one with
   *  the same text. */
  settle: (sid: string, text: string, ids?: string[]) => void
  clearQueued: (sid: string) => void
  trimQueued: (sid: string, keep: number) => void
}

export const usePending = create<PendingState>((set) => ({
  bySession: {},
  add: (sid, p) => {
    const lid = uid()
    set((s) => ({ bySession: { ...s.bySession, [sid]: [...(s.bySession[sid] || []), { ...p, lid, at: Date.now() }] } }))
    return lid
  },
  setQueued: (sid, lid, queued) =>
    set((s) => ({ bySession: { ...s.bySession, [sid]: (s.bySession[sid] || []).map((p) => (p.lid === lid ? { ...p, queued } : p)) } })),
  remove: (sid, lid) => set((s) => ({ bySession: { ...s.bySession, [sid]: (s.bySession[sid] || []).filter((p) => p.lid !== lid) } })),
  settle: (sid, text, ids) =>
    set((s) => {
      const list = s.bySession[sid]
      if (!list?.length) return s
      if (ids?.length) {
        const left = list.filter((p) => !p.cid || !ids.includes(p.cid))
        if (left.length < list.length) return { bySession: { ...s.bySession, [sid]: left } }
      }
      // by text: only a message sent without an id when the event carries ids (one with its own id waits for it)
      const norm = text.trim()
      const i = list.findIndex((p) => p.text.trim() === norm && !(ids?.length && p.cid))
      if (i < 0) return s
      return { bySession: { ...s.bySession, [sid]: list.filter((_, j) => j !== i) } }
    }),
  clearQueued: (sid) => set((s) => ({ bySession: { ...s.bySession, [sid]: (s.bySession[sid] || []).filter((p) => !p.queued) } })),
  trimQueued: (sid, keep) =>
    set((s) => {
      const list = s.bySession[sid] || []
      const queued = list.filter((p) => p.queued)
      if (queued.length <= keep) return s
      const drop = new Set(queued.slice(0, queued.length - keep).map((p) => p.lid))
      return { bySession: { ...s.bySession, [sid]: list.filter((p) => !drop.has(p.lid)) } }
    }),
}))

const EMPTY: Pending[] = []
export const usePendingFor = (sid: string | null) => usePending((s) => (sid ? s.bySession[sid] || EMPTY : EMPTY))

/* ---------------------------------------------------------------- Drafts (localStorage) */
const draftKey = (k: string) => `mx-draft:${k}`
export function loadDraft(k: string): string {
  try {
    return localStorage.getItem(draftKey(k)) || ''
  } catch {
    return ''
  }
}
import { DRAFT_EVENT } from '@/lib/drafts'
export { DRAFT_EVENT }
/* Files that arrive for a composer from outside it (shared to the installed app: pwa/share.ts): they wait here
 * until that composer is there. */
export const FILES_EVENT = 'mx-composer-files'
const waitingFiles = new Map<string, File[]>()
export function giveFiles(k: string, files: File[]) {
  if (!files.length) return
  waitingFiles.set(k, [...(waitingFiles.get(k) || []), ...files])
  window.dispatchEvent(new CustomEvent(FILES_EVENT, { detail: k }))
}
export function takeFiles(k: string): File[] {
  const f = waitingFiles.get(k) || []
  waitingFiles.delete(k)
  return f
}

const PREFILL = 'mx-prefilled:'

/** Types `prompt` in a composer's draft (links such as the dashboard examples). A draft that is still an untouched
 *  earlier prefill is replaced; text the user wrote is kept, the prompt goes after it. */
export function prefillDraft(k: string, prompt: string) {
  const cur = loadDraft(k).trim()
  let prev = ''
  try {
    prev = localStorage.getItem(PREFILL + k) || ''
  } catch {
    /* private mode */
  }
  // already there (the same link again): only tell the open composer, which takes the focus
  if (cur !== prompt.trim()) saveDraft(k, !cur || cur === prev.trim() ? prompt : `${cur}\n\n${prompt}`)
  try {
    localStorage.setItem(PREFILL + k, prompt)
  } catch {
    /* quota / private mode */
  }
  window.dispatchEvent(new CustomEvent(DRAFT_EVENT, { detail: k }))
}

export function saveDraft(k: string, text: string) {
  try {
    if (text) localStorage.setItem(draftKey(k), text)
    else localStorage.removeItem(draftKey(k))
  } catch {
    /* quota / private mode */
  }
}

// Quotes waiting in the composer (Quote on a selected reply): kept with the draft, under their own key.
export function loadQuotes(k: string): string[] {
  try {
    const v = JSON.parse(localStorage.getItem(`${draftKey(k)}:quotes`) || '[]')
    return Array.isArray(v) ? v.filter((q) => typeof q === 'string' && q) : []
  } catch {
    return []
  }
}
// The note typed under each quote (keyed by the quote's text), kept with the draft too.
export function loadQuoteNotes(k: string): Record<string, string> {
  try {
    const v = JSON.parse(localStorage.getItem(`${draftKey(k)}:qnotes`) || '{}')
    return v && typeof v === 'object' && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).filter(([, n]) => typeof n === 'string' && n)) as Record<string, string> : {}
  } catch {
    return {}
  }
}
export function saveQuoteNotes(k: string, notes: Record<string, string>) {
  try {
    const kept = Object.fromEntries(Object.entries(notes).filter(([, n]) => n.trim()))
    if (Object.keys(kept).length) localStorage.setItem(`${draftKey(k)}:qnotes`, JSON.stringify(kept))
    else localStorage.removeItem(`${draftKey(k)}:qnotes`)
  } catch {
    /* quota / private mode */
  }
}
// the quotes card folded (the box writes the message, not the note of the shown quote): kept over a reload
export function loadQuotesFolded(k: string): boolean {
  try {
    return localStorage.getItem(`${draftKey(k)}:qfold`) === '1'
  } catch {
    return false
  }
}
export function saveQuotesFolded(k: string, folded: boolean) {
  try {
    if (folded) localStorage.setItem(`${draftKey(k)}:qfold`, '1')
    else localStorage.removeItem(`${draftKey(k)}:qfold`)
  } catch {
    /* quota / private mode */
  }
}
export function saveQuotes(k: string, quotes: string[]) {
  try {
    if (quotes.length) localStorage.setItem(`${draftKey(k)}:quotes`, JSON.stringify(quotes))
    else localStorage.removeItem(`${draftKey(k)}:quotes`)
  } catch {
    /* quota / private mode */
  }
}

/** Uploaded files attached to a draft (files still uploading cannot be kept: the browser drops them on reload). */
export type DraftAtt = { path: string; name: string; size: number }
export function loadAtts(k: string): DraftAtt[] {
  try {
    const v = JSON.parse(localStorage.getItem(`${draftKey(k)}:atts`) || '[]')
    // every field gets its type: a `name` that is an object crashed the chip (React refuses it as a child)
    return Array.isArray(v)
      ? v
          .filter((a) => a && typeof a.path === 'string' && a.path)
          .map((a) => ({ path: a.path as string, name: typeof a.name === 'string' && a.name ? a.name : (a.path as string).split('/').pop()!, size: Number.isFinite(a.size) ? (a.size as number) : 0 }))
      : []
  } catch {
    return []
  }
}
export function saveAtts(k: string, atts: DraftAtt[]) {
  try {
    if (atts.length) localStorage.setItem(`${draftKey(k)}:atts`, JSON.stringify(atts))
    else localStorage.removeItem(`${draftKey(k)}:atts`)
  } catch {
    /* quota / private mode */
  }
}

/* ---------------------------------------------------------------- Outbox (messages being sent)
 * Written before a send, removed once the server answered: what is left when the page loads was being sent when
 * the page went away (reload, update, closed tab). The column checks whether the server got it, else it comes
 * back into the composer. */
/** `tagged`: its id was sent with it (`client_id`), the server keeps it; older entries are checked on their text. */
/** `page`: the page load that sent it (an open tab's sends are not left over, see `leftOutbox`). */
export type OutboxEntry = { id: string; at: number; text: string; body: string; quotes: string[]; notes?: Record<string, string>; attachments: string[]; tagged?: boolean; page?: string; /** refused, already back in the draft: not brought back again */ restored?: boolean }
const outboxKey = (k: string) => `${draftKey(k)}:out`
function readOutbox(k: string): OutboxEntry[] {
  try {
    const v = JSON.parse(localStorage.getItem(outboxKey(k)) || '[]')
    if (!Array.isArray(v)) return []
    // stored by another version or edited by hand: every field gets its type (a missing `quotes` crashed each load)
    const strings = (x: unknown) => (Array.isArray(x) ? x.filter((s): s is string => typeof s === 'string') : [])
    return v
      .filter((e) => e && typeof e.id === 'string' && typeof e.text === 'string')
      .map((e) => ({
        id: e.id,
        at: Number.isFinite(e.at) ? e.at : 0,
        text: e.text,
        body: typeof e.body === 'string' ? e.body : e.text,
        quotes: strings(e.quotes),
        ...(e.notes && typeof e.notes === 'object' && !Array.isArray(e.notes) ? { notes: Object.fromEntries(Object.entries(e.notes).filter(([, n]) => typeof n === 'string')) as Record<string, string> } : {}),
        attachments: strings(e.attachments),
        ...(e.tagged === true ? { tagged: true } : {}),
        ...(typeof e.page === 'string' ? { page: e.page } : {}),
        ...(e.restored === true ? { restored: true } : {}),
      }))
  } catch {
    return []
  }
}
function writeOutbox(k: string, list: OutboxEntry[]) {
  try {
    if (list.length) localStorage.setItem(outboxKey(k), JSON.stringify(list))
    else localStorage.removeItem(outboxKey(k))
  } catch {
    /* quota / private mode */
  }
}
const mine = new Set<string>() // sent by this page load: still in flight, not left over
// This page load holds a Web Lock named after it until it goes away: another open tab of the same session sees
// that its sends are still in flight, not left over by a reload.
const PAGE = uid()
const pageLock = (page: string) => `mx-page-${page}`
if (typeof navigator !== 'undefined' && navigator.locks) {
  navigator.locks.request(pageLock(PAGE), () => new Promise<void>(() => {})).catch(() => {})
}
export function outboxAdd(k: string, e: Omit<OutboxEntry, 'id' | 'at' | 'tagged' | 'page'>): string {
  const id = uid()
  mine.add(id)
  writeOutbox(k, [...readOutbox(k), { ...e, id, at: Date.now(), tagged: true, page: PAGE }])
  return id
}
// While the page goes away its sends are cut short (they fail): they stay stored for the next load to check.
let leaving = false
if (typeof window !== 'undefined') {
  window.addEventListener('pagehide', () => (leaving = true))
  window.addEventListener('pageshow', () => (leaving = false))
}
export function outboxDone(k: string, id: string) {
  if (leaving) return
  writeOutbox(k, readOutbox(k).filter((e) => e.id !== id))
}
/** The send was refused and its message is back in the draft (`stored`: in the stored draft already, else in the box,
 *  stored with it unless the page goes away now): a load before the entry is removed does not bring it back twice. */
export function outboxRestored(k: string, id: string, stored = false) {
  if (leaving && !stored) return
  writeOutbox(k, readOutbox(k).map((e) => (e.id === id ? { ...e, restored: true } : e)))
}
/** Moves the entries of draft `from` to draft `to` (a new column became a session). */
export function outboxMove(from: string, to: string) {
  const a = readOutbox(from)
  if (!a.length) return
  writeOutbox(from, [])
  writeOutbox(to, [...readOutbox(to), ...a])
}
/** What a previous page load left (sent when the page went away); stays stored until `outboxDone`. The sends of
 * a page still open (another tab) are not left over. */
export async function leftOutbox(k: string): Promise<OutboxEntry[]> {
  const left = readOutbox(k).filter((e) => !mine.has(e.id))
  if (!left.some((e) => e.page) || typeof navigator === 'undefined' || !navigator.locks) return left
  try {
    const held = new Set(((await navigator.locks.query()).held || []).map((l) => l.name))
    return left.filter((e) => !e.page || !held.has(pageLock(e.page)))
  } catch {
    return left
  }
}

/* ---------------------------------------------------------------- Seeds (a message brought back into a composer) */
/** What a message puts back in a composer: Edit on a stopped message, "New session from this message". */
export type Seed = { text: string; quotes: string[]; notes?: Record<string, string>; attachments: string[]; /** quotes added after the others, the last one shown unfolded (a passage quoted from a document) */ append?: boolean }
const SEED_EVENT = 'mx-seed'
const seeds = new Map<string, Seed>()
/** Hands `seed` to the composer of draft `k`: applied at once if it is open, else when it mounts. */
export function seedComposer(k: string, seed: Seed) {
  seeds.set(k, seed)
  window.dispatchEvent(new CustomEvent(SEED_EVENT, { detail: k }))
}
/** The seed waiting for draft `k`, taken once. */
export function takeSeed(k: string): Seed | null {
  const s = seeds.get(k) ?? null
  seeds.delete(k)
  return s
}
export function onSeed(k: string, fn: (s: Seed) => void): () => void {
  const on = (e: Event) => {
    if ((e as CustomEvent<string>).detail !== k) return
    const s = takeSeed(k)
    if (s) fn(s)
  }
  window.addEventListener(SEED_EVENT, on)
  return () => window.removeEventListener(SEED_EVENT, on)
}

/* ---------------------------------------------------------------- Composer registry (focus by column) */
const composers = new Map<string, HTMLTextAreaElement>()
export function registerComposer(key: string, el: HTMLTextAreaElement | null) {
  if (el) composers.set(key, el)
  else composers.delete(key)
}
export function focusComposer(key: string | null) {
  if (!key) return false
  const el = composers.get(key)
  if (!el) return false
  el.focus({ preventScroll: true })
  el.closest('[data-col]')?.scrollIntoView({ block: 'nearest', inline: 'nearest', behavior: 'smooth' })
  return true
}
