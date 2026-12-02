// Project colors: a color is "hue/chroma" in OKLCH (the server's rule); its lightness comes from the theme (pcolor.css).
// The palette = the 6 accents of Settings -> Appearance, the cyan of the Harness gradient, indigo, teal, pink, lime and a
// grey; any other one from the custom sliders.
export const PALETTE: { id: string; color: string }[] = [
  { id: 'blue', color: '256/0.2' },
  { id: 'cyan', color: '215/0.13' },
  { id: 'violet', color: '312/0.22' },
  { id: 'green', color: '142/0.16' },
  { id: 'amber', color: '85/0.15' },
  { id: 'clay', color: '58/0.15' },
  { id: 'rose', color: '30/0.2' },
  { id: 'indigo', color: '280/0.18' },
  { id: 'teal', color: '180/0.12' },
  { id: 'pink', color: '345/0.19' },
  { id: 'lime', color: '120/0.17' },
  { id: 'grey', color: '286/0.02' },
]

export function parse(color: string): { h: number; c: number } | null {
  const m = /^(\d{1,3})\/(0(?:\.\d{1,3})?)$/.exec(color || '')
  return m ? { h: +m[1], c: +m[2] } : null
}

/** A vivid color whose hue stays away from the other projects' colors (when possible). */
export function randomColor(taken: string[], current = ''): string {
  const hs = taken.map((t) => parse(t)?.h).filter((h): h is number => h != null)
  const far = (h: number, gap: number) => hs.every((o) => Math.min(Math.abs(h - o), 360 - Math.abs(h - o)) >= gap)
  for (const gap of [30, 20, 12, 0]) {
    const ok = Array.from({ length: 360 }, (_, h) => h).filter((h) => far(h, gap) && `${h}/0.16` !== current)
    if (ok.length) return `${ok[Math.floor(Math.random() * ok.length)]}/0.16`
  }
  return `${Math.floor(Math.random() * 360)}/0.16`
}

/** The canonical text of a hue and a chroma, as the server stores it ("7/0.1"). */
export function format(h: number, c: number): string {
  return `${Math.round(h) % 360}/${+c.toFixed(3)}`
}

/** The agents' outfit colour (blue, clay, violet, green, amber, rose) nearest to a project color; null without one or
 *  for a grey, so the Agents page and the Office follow the project's color. */
export function nearestAccent(color: string): string | null {
  const c = parse(color)
  if (!c || c.c < 0.05) return null
  const d = (h: number) => Math.min(Math.abs(h - c.h), 360 - Math.abs(h - c.h))
  const best = PALETTE.filter((x) => ['blue', 'clay', 'violet', 'green', 'amber', 'rose'].includes(x.id)).sort((a, b) => d(parse(a.color)!.h) - d(parse(b.color)!.h))[0]
  return best.id
}
