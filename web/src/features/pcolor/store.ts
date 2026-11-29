// Project colors: the display preferences of this browser (localStorage `mx-pcolor`), applied as attributes of <html>
// that pcolor.css reads. The color of each project lives on the server (`Project.color`, "hue/chroma" in OKLCH).
import type * as React from 'react'
import { create } from 'zustand'
import { persist } from 'zustand/middleware'
import { parse } from './colors'
import './pcolor.css'

export const PC_STYLES = ['A', 'B', 'C', 'D', 'E', '1', '2', '3', '4'] as const
export type PcStyle = (typeof PC_STYLES)[number]
export type PcPalette = 'large' | 'custom'

type PcPrefs = {
  enabled: boolean
  style: PcStyle
  palette: PcPalette
  /** Multiplies the chroma of every project color: 0.4 (soft) to 1.6 (bright). */
  intensity: number
  favorites: boolean
  paleArchives: boolean
}
type PcState = PcPrefs & { set: (p: Partial<PcPrefs>) => void }

const DEFAULTS: PcPrefs = { enabled: true, style: 'E', palette: 'custom', intensity: 1, favorites: true, paleArchives: true }

export const usePc = create<PcState>()(
  persist((set) => ({ ...DEFAULTS, set: (p) => set(p) }), {
    name: 'mx-pcolor',
    partialize: ({ set: _set, ...prefs }) => prefs,
    merge: (persisted, current) => {
      const p = (persisted && typeof persisted === 'object' ? persisted : {}) as Partial<PcPrefs>
      const bool = (v: unknown, d: boolean) => (typeof v === 'boolean' ? v : d)
      const k = Number(p.intensity)
      return {
        ...current,
        enabled: bool(p.enabled, DEFAULTS.enabled),
        style: PC_STYLES.includes(p.style as PcStyle) ? (p.style as PcStyle) : DEFAULTS.style,
        palette: p.palette === 'large' ? 'large' : 'custom',
        intensity: Number.isFinite(k) ? Math.min(1.6, Math.max(0.4, k)) : DEFAULTS.intensity,
        favorites: bool(p.favorites, DEFAULTS.favorites),
        paleArchives: bool(p.paleArchives, DEFAULTS.paleArchives),
      }
    },
  }),
)

function apply(s: PcPrefs) {
  const r = document.documentElement
  const on = (k: string, v: boolean) => (v ? r.setAttribute(k, '') : r.removeAttribute(k))
  on('data-pc', s.enabled)
  r.dataset.pcStyle = s.style
  on('data-pc-favs', s.favorites)
  on('data-pc-arch', s.paleArchives)
  r.style.setProperty('--pc-k', String(s.intensity))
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
