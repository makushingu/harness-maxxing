// Project colors: the palettes offered for a project. A color is "hue/chroma" in OKLCH (hue 0-359, chroma 0-0.4, the
// server's rule); its lightness comes from the theme (pcolor.css), so one color reads well in light and dark.
const hues = (n: number, from = 0) => Array.from({ length: n }, (_, i) => Math.round(from + (i * 360) / n) % 360)
const c = (h: number, ch: number) => `${h}/${ch}`

export const LARGE: { group: 'vivid' | 'soft' | 'neutral'; colors: string[] }[] = [
  { group: 'vivid', colors: hues(24).map((h) => c(h, 0.16)) },
  { group: 'soft', colors: hues(24).map((h) => c(h, 0.07)) },
  { group: 'neutral', colors: hues(12, 15).map((h) => c(h, 0.025)) },
]
export const COMPACT: string[] = [...hues(21).map((h) => c(h, 0.16)), ...[0, 60, 120, 180, 240, 300, 30].map((h) => c(h, 0.07)), c(250, 0.02), c(60, 0.02)]

/** Well spread vivid colors for "Color all automatically": golden-angle hues. */
export function autoColors(n: number): string[] {
  return Array.from({ length: n }, (_, i) => c(Math.round((150 + i * 137.508) % 360) % 360, 0.16))
}

/** A random vivid color whose hue stays away from the other projects' colors (when possible). */
export function randomColor(taken: string[], current = ''): string {
  const hs = taken.map((t) => parse(t)?.h).filter((h): h is number => h != null)
  const far = (h: number, gap: number) => hs.every((o) => Math.min(Math.abs(h - o), 360 - Math.abs(h - o)) >= gap)
  for (const gap of [30, 20, 12, 0]) {
    const ok = Array.from({ length: 360 }, (_, h) => h).filter((h) => far(h, gap) && c(h, 0.16) !== current)
    if (ok.length) return c(ok[Math.floor(Math.random() * ok.length)], 0.16)
  }
  return c(Math.floor(Math.random() * 360), 0.16)
}

/** The canonical text of a hue and a chroma, as the server stores it ("7/0.1"). */
export function format(h: number, ch: number): string {
  return c(Math.round(h) % 360, +ch.toFixed(3))
}

export function parse(color: string): { h: number; c: number } | null {
  const m = /^(\d{1,3})\/(0(?:\.\d{1,3})?)$/.exec(color || '')
  return m && +m[1] < 360 && +m[2] <= 0.4 ? { h: +m[1], c: +m[2] } : null
}
