// Text zoom (markdown preview + text editor, saved in this browser) and the reading position of each text file:
// where you were in it, so switching Preview / Edit / Split or opening the file again lands on the same place.
// No React here: also used by the lazy CodeMirror chunk.
import { create } from 'zustand'
import { persist } from 'zustand/middleware'

const TEXT_ZOOMS = [0.75, 0.85, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5] as const

type ZoomState = { zoom: number; setZoom: (z: number) => void; step: (dir: 1 | -1) => void }

const nearest = (z: number) => TEXT_ZOOMS.reduce((a, b) => (Math.abs(b - z) < Math.abs(a - z) ? b : a), 1 as number)

export const useTextZoom = create<ZoomState>()(
  persist(
    (set, get) => ({
      zoom: 1,
      setZoom: (z) => {
        const n = nearest(z)
        if (n !== get().zoom) set({ zoom: n })
      },
      step: (dir) => {
        const i = TEXT_ZOOMS.indexOf(nearest(get().zoom) as (typeof TEXT_ZOOMS)[number])
        set({ zoom: TEXT_ZOOMS[Math.max(0, Math.min(TEXT_ZOOMS.length - 1, i + dir))] })
      },
    }),
    { name: 'mx-text-zoom', partialize: (s) => ({ zoom: s.zoom }), merge: (p, c) => ({ ...c, zoom: nearest(Number((p as Partial<ZoomState>)?.zoom) || 1) }) },
  ),
)

/**
 * Where the top of the view is. `view` says which one wrote it: the same view restores it exactly (`line` for the
 * editor, `block` = index of the top block of the rendered page + how far into it), the other one goes through the
 * markdown headings (`h` = index of the heading above, `within` = how far towards the next one), else `frac`.
 */
export type ReadPos = { view: 'src' | 'md'; frac: number; line?: number; block?: { i: number; r: number }; h?: { i: number; within: number } }

const KEY = 'mx-read-pos'
const MAX = 100
let cache: Map<string, ReadPos & { at: number }> | null = null
let timer: ReturnType<typeof setTimeout> | null = null

const int = (n: unknown) => Number.isInteger(n) && (n as number) >= 0
const num = (n: unknown) => typeof n === 'number' && Number.isFinite(n)

/** A position read back from storage (edited by hand, an older version…): every field checked, or dropped. */
function validReadPos(v: unknown): v is ReadPos {
  if (!v || typeof v !== 'object') return false
  const p = v as Partial<ReadPos>
  if ((p.view !== 'src' && p.view !== 'md') || !num(p.frac)) return false
  if (p.line !== undefined && !(int(p.line) && p.line > 0)) return false
  if (p.block !== undefined && !(p.block && typeof p.block === 'object' && int(p.block.i) && num(p.block.r))) return false
  if (p.h !== undefined && !(p.h && typeof p.h === 'object' && int(p.h.i) && num(p.h.within))) return false
  return true
}

function load() {
  if (cache) return cache
  cache = new Map()
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || '{}')
    if (raw && typeof raw === 'object') for (const [k, v] of Object.entries(raw)) if (validReadPos(v)) cache.set(k, v as ReadPos & { at: number })
  } catch {
    /* unreadable storage: start empty */
  }
  return cache
}

export function getReadPos(path: string): ReadPos | null {
  return load().get(path) ?? null
}

export function setReadPos(path: string, pos: ReadPos) {
  const m = load()
  m.delete(path)
  m.set(path, { ...pos, at: Date.now() })
  while (m.size > MAX) m.delete(m.keys().next().value!)
  if (timer) clearTimeout(timer)
  timer = setTimeout(() => {
    try {
      // another tab saved its own positions since this one read them: merge (the newest of each path wins)
      const raw = JSON.parse(localStorage.getItem(KEY) || '{}')
      if (raw && typeof raw === 'object')
        for (const [k, v] of Object.entries(raw)) {
          const mine = m.get(k)
          const at = (v as { at?: unknown } | null)?.at
          if (validReadPos(v) && typeof at === 'number' && Number.isFinite(at) && (!mine || at > mine.at)) m.set(k, { ...v, at })
        }
      const kept = [...m.entries()].sort((a, b) => a[1].at - b[1].at).slice(-MAX)
      m.clear()
      for (const [k, v] of kept) m.set(k, v)
      localStorage.setItem(KEY, JSON.stringify(Object.fromEntries(m)))
    } catch {
      /* full or private mode: the position stays for this tab */
    }
  }, 400)
}

/** 1-based line numbers of the markdown headings (ATX `#` and setext, outside fenced code), in order. */
export function sourceHeadings(text: string): number[] {
  // the headings the preview draws (CommonMark): ATX "# x" and setext (a paragraph underlined with === or ---), never
  // inside a code block, which only a fence of the same character, at least as long and without info text closes
  const out: number[] = []
  let fence: { c: string; n: number } | null = null
  let para = -1 // first line of the paragraph being read (-1: none), the line a setext heading starts on
  let other = false // in a list, a quote, a table...: its lines (even lazy ones) never make a setext heading
  const lines = text.split('\n')
  for (let i = 0; i < lines.length; i++) {
    const l = lines[i].replace(/\r$/, '')
    if (fence) {
      const close = /^ {0,3}(`{3,}|~{3,})[ \t]*$/.exec(l)
      if (close && close[1][0] === fence.c && close[1].length >= fence.n) fence = null
      continue
    }
    const open = /^ {0,3}(`{3,}|~{3,})(.*)$/.exec(l)
    if (open && !(open[1][0] === '`' && open[2].includes('`'))) {
      fence = { c: open[1][0], n: open[1].length }
      para = -1
      other = false
      continue
    }
    if (/^ {0,3}#{1,6}(\s|$)/.test(l)) {
      out.push(i + 1)
      para = -1
      other = false
      continue
    }
    if (para >= 0 && /^ {0,3}(=+|-+)[ \t]*$/.test(l)) {
      out.push(para + 1)
      para = -1
      continue
    }
    if (!l.trim()) {
      para = -1
      other = false
    } else if (para >= 0) {
      // lines that interrupt a paragraph (CommonMark): after them a --- is a rule or a list item, not an underline
      if (/^ {0,3}(>|[-+*](\s|$)|1[.)](\s|$)|<\/?(address|article|aside|blockquote|details|div|dl|fieldset|figure|footer|form|h[1-6]|header|hr|li|main|nav|ol|p|pre|section|table|ul)(\s|\/?>|$))/i.test(l)) {
        para = -1
        other = true
      } else if (/^ {0,3}([-*_])( *\1){2,} *$/.test(l)) para = -1
    } else if (para < 0 && !other) {
      if (/^( {4}|\t| {0,3}(([-+*]|\d{1,9}[.)])(\s|$)|[>|]|<[a-zA-Z/!?]))/.test(l)) other = true
      else if (!/^ {0,3}([-*_])( *\1){2,} *$/.test(l)) para = i
    }
  }
  return out
}

/** Heading index + progress towards the next heading for a position given in the same unit as `starts`. */
export function headingAt(starts: number[], at: number, end: number): ReadPos['h'] {
  let i = -1
  for (let k = 0; k < starts.length && starts[k] <= at; k++) i = k
  if (i < 0) return undefined
  const from = starts[i]
  const to = i + 1 < starts.length ? starts[i + 1] : end
  return { i, within: to > from ? Math.min(1, Math.max(0, (at - from) / (to - from))) : 0 }
}

/** The inverse: a position in the unit of `starts` (null when the heading does not exist there). */
export function fromHeading(starts: number[], h: NonNullable<ReadPos['h']>, end: number): number | null {
  if (h.i >= starts.length) return null
  const from = starts[h.i]
  const to = h.i + 1 < starts.length ? starts[h.i + 1] : end
  return from + h.within * (to - from)
}
