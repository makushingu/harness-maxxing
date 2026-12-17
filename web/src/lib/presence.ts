// Enter / leave animations for keyed lists, without a library.
// - usePresence(items, key): the list to render, where an item that just left stays (flag `leaving`) at its
//   place for `ms` so it can animate out; `appear` = the item arrived after the list was first shown
//   (items of the first non-empty render, e.g. the initial load, do not animate).
// - animateIn / animateOut / useFlip: Web Animations, transform and opacity only (no per-frame layout): the
//   leaving element is taken out of the flow and fades, the others slide to their new place (FLIP).
//   Nothing runs under prefers-reduced-motion.
import * as React from 'react'

/** The lists whose intro already played in this tab (useListIntro). */
const introPlayed = new Set<string>()
/** The entrance of a page's list, as on the Sessions tree: true for ~0.9 s once `ready` (its data is there), on the
 *  first visit of the list `id` in this tab: the rows mounted then rise in, staggered (rise); coming back shows them
 *  at once. */
export function useListIntro(id: string, ready: boolean): boolean {
  const [intro, setIntro] = React.useState(() => !introPlayed.has(id))
  React.useEffect(() => {
    if (!ready || !intro) return
    introPlayed.add(id)
    const h = setTimeout(() => setIntro(false), 900)
    return () => clearTimeout(h)
  }, [id, ready, intro])
  return intro
}
/** A page's arrival (Jarvis, Team): true from the mount until `ms` after `ready`, every time the page opens (not only
 *  the first, unlike useListIntro); then the classes go, so later changes do not replay it. */
export function useEnter(ready = true, ms = 1400): boolean {
  const [on, setOn] = React.useState(true)
  React.useEffect(() => {
    if (!ready) return
    const h = setTimeout(() => setOn(false), ms)
    return () => clearTimeout(h)
  }, [ready, ms])
  return on
}
/** Class and style of a block of a page's arrival: it rises softly into place after `delay` ms (`side`: it slides in
 *  from the right, a side panel); `{}` once the arrival is over. */
export const enter = (on: boolean, delay = 0, side = false): { className?: string; style?: React.CSSProperties } =>
  on ? { className: side ? 'mx-enter-side' : 'mx-enter', style: { '--fx': `${delay}ms` } as React.CSSProperties } : {}

/** Class and style of row `i` of a list during its intro (`.mx-rise`, 28 ms apart, --i capped at 10); `{}` after. */
export const rise = (intro: boolean, i: number): { className?: string; style?: React.CSSProperties } =>
  intro ? { className: 'mx-rise', style: { '--i': Math.min(i, 10) } as React.CSSProperties } : {}

export const PRESENCE_MS = 220
export const EASE_OUT = 'cubic-bezier(0.22, 1, 0.36, 1)'
const EASE_IN_OUT = 'cubic-bezier(0.4, 0, 0.2, 1)'

type Presence<T> = { item: T; key: string; leaving: boolean; appear: boolean }
type Gone<T> = { item: T; after: string | null; at: number }

export const reducedMotion = () => typeof window !== 'undefined' && !!window.matchMedia?.('(prefers-reduced-motion: reduce)').matches

/** `ms = 0`: no animation (e.g. while a filter is typed: rows must follow at once). */
export function usePresence<T>(items: readonly T[], keyOf: (t: T) => string, ms = PRESENCE_MS): Presence<T>[] {
  const keys = items.map(keyOf)
  const sig = keys.join('\n')
  const [st, setSt] = React.useState<{ sig: string; items: readonly T[]; keys: string[]; gone: ReadonlyMap<string, Gone<T>> }>(() => ({
    sig,
    items,
    keys,
    gone: new Map(),
  }))
  const appeared = React.useRef(new Map<string, boolean>())
  const ready = React.useRef(false)
  // The newest item of each key: an item can change under the same key (a "new" column that became its session),
  // the one that leaves is the last one shown, not the one of the last change of keys.
  const latest = React.useRef(new Map<string, T>())

  // Derived during render (no commit without the leaving item: it is never unmounted and remounted).
  let cur = st
  if (st.sig !== sig) {
    const now = new Set(keys)
    const gone = new Map([...st.gone].filter(([k]) => !now.has(k)))
    if (ms > 0 && !reducedMotion()) {
      const at = Date.now()
      st.keys.forEach((k, i) => {
        if (!now.has(k)) gone.set(k, { item: latest.current.has(k) ? latest.current.get(k)! : st.items[i], after: i > 0 ? st.keys[i - 1] : null, at })
      })
    }
    cur = { sig, items, keys, gone }
    setSt(cur)
  }
  latest.current = new Map(keys.map((k, i) => [k, items[i]]))

  React.useEffect(() => {
    if (items.length) ready.current = true
  })

  // Leaving items are dropped once their animation is over.
  React.useEffect(() => {
    if (!cur.gone.size) return
    const oldest = Math.min(...[...cur.gone.values()].map((g) => g.at))
    const id = setTimeout(
      () =>
        setSt((s) => {
          const gone = new Map([...s.gone].filter(([, g]) => Date.now() - g.at < ms))
          for (const k of s.gone.keys()) if (!gone.has(k)) appeared.current.delete(k)
          return gone.size === s.gone.size ? s : { ...s, gone }
        }),
      Math.max(0, oldest + ms - Date.now()) + 20,
    )
    return () => clearTimeout(id)
  }, [cur.gone, ms])

  const out: Presence<T>[] = items.map((item, i) => {
    const key = keys[i]
    if (!appeared.current.has(key)) appeared.current.set(key, ready.current && ms > 0)
    return { item, key, leaving: false, appear: appeared.current.get(key)! }
  })
  for (const [key, g] of cur.gone) {
    const at = g.after === null ? 0 : out.findIndex((o) => o.key === g.after) + 1
    out.splice(at > 0 || g.after === null ? at : out.length, 0, { item: g.item, key, leaving: true, appear: false })
  }
  return out
}

/** Entrance: a fade and a short slide (transform + opacity only: nothing is laid out again per frame). */
export function animateIn(el: HTMLElement, axis: 'x' | 'y', ms = PRESENCE_MS) {
  if (reducedMotion()) return
  el.animate([{ opacity: 0, transform: axis === 'x' ? 'translateX(24px)' : 'translateY(-6px)' }, { opacity: 1, transform: 'none' }], {
    duration: ms,
    easing: EASE_OUT,
  })
}

const OUT_STYLES = ['pointerEvents', 'position', 'left', 'top', 'width', 'height', 'margin', 'zIndex'] as const
/** What animateOut changed on an element, to put back if the item comes back before it unmounts. */
const leftStyles = new WeakMap<HTMLElement, { inert: boolean; style: Record<string, string>; anim?: Animation }>()

/** Exit: the element leaves the layout at once (absolute, where it was - its parent must be `relative`) so
 * the others slide over it (useFlip), and fades out; it stays inert until it unmounts, or until animateBack. */
export function animateOut(el: HTMLElement, axis: 'x' | 'y', ms = PRESENCE_MS) {
  if (!leftStyles.has(el)) leftStyles.set(el, { inert: el.inert, style: Object.fromEntries(OUT_STYLES.map((k) => [k, el.style[k]])) })
  el.inert = true
  el.style.pointerEvents = 'none'
  if (reducedMotion()) return
  const { offsetLeft: left, offsetTop: top, offsetWidth: w, offsetHeight: h } = el
  Object.assign(el.style, { position: 'absolute', left: `${left}px`, top: `${top}px`, width: `${w}px`, height: `${h}px`, margin: '0', zIndex: '0' })
  leftStyles.get(el)!.anim = el.animate([{ opacity: 1, transform: 'none' }, { opacity: 0, transform: axis === 'x' ? 'scale(0.97)' : 'translateX(-8px)' }], {
    duration: ms * 0.8,
    easing: EASE_IN_OUT,
    fill: 'forwards',
  })
}

/** The item came back while it was leaving (usePresence keeps its key, React keeps the element): undo animateOut,
 * or the row stays invisible, out of the flow and inert. Nothing when the element was not leaving. */
export function animateBack(el: HTMLElement) {
  const was = leftStyles.get(el)
  if (!was) return
  leftStyles.delete(el)
  was.anim?.cancel()
  el.inert = was.inert
  Object.assign(el.style, was.style)
}

/** Elements that moved since the last layout (reorder, or the others arriving / leaving) slide from where
 * they were (FLIP, transform only). `els` = key → element; new elements animate themselves. Positions are read
 * against the elements' positioned parent (the list, `relative`), not the viewport: scrolling between two changes
 * moves nothing. */
export function useFlip(els: () => Map<string, HTMLElement>, deps: React.DependencyList, axis: 'x' | 'y' = 'x', ms = PRESENCE_MS) {
  // (ms = 0: positions are still recorded, nothing moves)
  const last = React.useRef(new Map<string, number>())
  React.useLayoutEffect(() => {
    const now = new Map<string, number>()
    const map = els()
    for (const [k, el] of map) {
      const r = el.getBoundingClientRect()
      const p = el.offsetParent?.getBoundingClientRect()
      now.set(k, axis === 'x' ? r.left - (p?.left ?? 0) : r.top - (p?.top ?? 0))
    }
    if (ms > 0 && !reducedMotion())
      for (const [k, x] of now) {
        const before = last.current.get(k)
        const el = map.get(k)
        if (before === undefined || !el || Math.abs(before - x) < 1) continue
        el.animate([{ transform: `translate${axis === 'x' ? 'X' : 'Y'}(${before - x}px)` }, { transform: 'none' }], { duration: ms, easing: EASE_OUT })
      }
    last.current = now
  }, deps) // eslint-disable-line react-hooks/exhaustive-deps
}
