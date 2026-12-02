// Project colors: the display preferences of this browser (localStorage `mx-pcolor`), applied as attributes of <html>
// that pcolor.css reads. The color of each project lives on the server (`Project.color`).
import type * as React from 'react'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { parse } from './colors'
import './pcolor.css'

export const PC_STYLES = ['soft', 'band', 'edge'] as const
export type PcStyle = (typeof PC_STYLES)[number]
type PcPrefs = { enabled: boolean; favorites: boolean; style: PcStyle }
export const usePc = create<PcPrefs & { set: (p: Partial<PcPrefs>) => void }>()(
  persist((set) => ({ enabled: true, favorites: true, style: 'band' as PcStyle, set: (p) => set(p) }), {
    name: 'mx-pcolor',
    partialize: ({ set: _set, ...prefs }) => prefs,
    merge: (persisted, current) => {
      const p = (persisted && typeof persisted === 'object' ? persisted : {}) as Partial<PcPrefs>
      return {
        ...current,
        enabled: typeof p.enabled === 'boolean' ? p.enabled : current.enabled,
        favorites: typeof p.favorites === 'boolean' ? p.favorites : current.favorites,
        style: PC_STYLES.includes(p.style as PcStyle) ? (p.style as PcStyle) : current.style,
      }
    },
  }),
)

function apply(s: PcPrefs) {
  const r = document.documentElement
  const on = (k: string, v: boolean) => (v ? r.setAttribute(k, '') : r.removeAttribute(k))
  on('data-pc', s.enabled)
  on('data-pc-favs', s.favorites)
  r.dataset.pcStyle = s.style
}
if (typeof document !== 'undefined') {
  apply(usePc.getState())
  usePc.subscribe(apply)
}

/** "150/0.16" -> the CSS variables of a project color (none when it has no color). */
export function pcVars(color: string | undefined | null): React.CSSProperties | undefined {
  const c = parse(color || '')
  return c ? ({ '--pc-h': String(c.h), '--pc-c': String(c.c) } as React.CSSProperties) : undefined
}

/** Data attribute + style of a project's group in the tree. */
export function pcGroup(color: string | undefined | null): { 'data-pc-group'?: ''; style?: React.CSSProperties } {
  const style = pcVars(color)
  return style ? { 'data-pc-group': '', style } : {}
}
