// Installed themes (<workspace>/themes/<id>/theme.json, server/maxxing/themes.py): values of the interface's
// variables per mode, on top of a built-in theme (Solid or Glass). The server sends them checked and cleaned; here
// they become one <style id="mx-theme"> of rules on html[data-theme-id]: what a theme leaves out keeps the built-in
// value. The CSS is kept in the UI store (`customTheme`) so index.html applies it before the first paint.
import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { Accent, Density, Material, Theme, Tint } from '@/stores/ui'
import type { MonoFont, SansFont } from '@/lib/fonts'

export type Label = string | Record<string, string>
export type InstalledTheme = {
  id: string
  name: Label
  description: Label
  author: string
  version: string
  homepage: string
  base: Material
  modes: ('light' | 'dark')[]
  light: Record<string, string>
  dark: Record<string, string>
  options: Partial<{ mode: Theme; accent: Accent; tint: Tint; font: SansFont; mono: MonoFont; density: Density }>
  own_accent: boolean
  own_surfaces: boolean
  wallpaper: { light: string | null; dark: string | null }
  /** A logo shown instead of the Harness one (sidebar, sign-in once signed in, tab icon), per mode. */
  logo: { light: string | null; dark: string | null }
  preview: string | null
  /** Advanced CSS (one field, checked by the server); applied inside html[data-theme-id] only when `css_state` is on. */
  css: string | null
  /** none | on | stale: never checked against this build of the interface, or an update changed its CSS. */
  css_state: 'none' | 'on' | 'stale'
  warnings: string[]
}
export type ThemeList = { themes: InstalledTheme[]; errors: { id: string; error: string }[] }

/** What the store keeps of the theme in use: enough to paint it before the app loads. `extra` = its advanced CSS
 *  (empty unless the server says it was checked against this interface), dropped while `themeCssOff`. */
export type ThemeLook = { id: string; base: Material; mode: 'light' | 'dark' | null; css: string; extra: string; cssState: InstalledTheme['css_state']; ownAccent: boolean; ownSurfaces: boolean; logo: { light: string; dark: string } | null; ui?: string }

/** The interface's own stylesheet (Vite hashes its name: it changes exactly when the interface's CSS does). The
 *  advanced CSS kept by the store is used only on the build it was checked with (index.html does the same). */
export const uiBuild = (): string => (typeof document === 'undefined' ? '' : (document.querySelector('link[rel="stylesheet"][href^="/assets/"]')?.getAttribute('href') ?? ''))

export const label = (l: Label, lang: string) => (typeof l === 'string' ? l : l[lang] || l.en || Object.values(l)[0] || '')

const SAFE = /^[^;{}<>\\"'`@!]*$/
const ID = /^[a-z0-9][a-z0-9-]{1,39}$/

/** A file the server serves for an installed theme (never another URL). */
export const isThemeFile = (u: unknown): u is string => typeof u === 'string' && /^\/api\/themes\/[a-z0-9-]+\/file\/[A-Za-z0-9._-]+$/.test(u)

function rules(sel: string, vars: Record<string, string>, wall: string | null): string {
  const body = Object.entries(vars)
    .filter(([k, v]) => /^[a-z0-9-]+$/.test(k) && SAFE.test(v) && !/url\(/i.test(v))
    .map(([k, v]) => `--${k}:${v};`)
  if (wall && /^\/api\/themes\/[a-z0-9-]+\/file\/[A-Za-z0-9._-]+$/.test(wall)) body.push(`--wall:url("${wall}") center / cover no-repeat;`)
  return body.length ? `${sel}{${body.join('')}}` : ''
}

export function themeLook(t: InstalledTheme): ThemeLook | null {
  if (!ID.test(t.id)) return null
  const sel = (dark: boolean) => `html${dark ? '.dark' : ':not(.dark)'}[data-theme-id="${t.id}"]`
  const css = [rules(sel(false), t.light, t.base === 'glass' ? t.wallpaper.light : null), rules(sel(true), t.dark, t.base === 'glass' ? t.wallpaper.dark : null)].join('\n')
  const state = t.css_state ?? 'none'
  const extra = state === 'on' && t.css && ADVANCED_OK(t.css) ? `html[data-theme-id="${t.id}"]{\n${t.css}\n}` : ''
  const lg = t.logo ?? { light: null, dark: null }
  const logo = isThemeFile(lg.light) && isThemeFile(lg.dark) ? { light: lg.light, dark: lg.dark } : null
  return { id: t.id, base: t.base, mode: t.modes.length === 1 ? t.modes[0] : null, css, extra, cssState: state, ownAccent: t.own_accent, ownSurfaces: t.own_surfaces, logo, ui: uiBuild() }
}

// like themes.py _MOVED: positioned, transformed, stacked, placed in a grid cell or pulled by a negative margin
// (vendor-prefixed aliases too), reflected, `all: inherit`, offset (inset, top...), given a text (`content`) or grown
// (a width, height or padding of 100px or more, in %, em, a viewport unit or var(); a zoom over 1; a border, outline
// or box-shadow of 100px or more or in another unit)
const MOVED =
  /(?<![\w-])(?:-[a-z]+-)?(?:position\s*:(?!\s*static\s*(?:!important\s*)?(?:;|$))|(?:transform|translate|rotate|scale|offset(?:-[a-z-]+)?|z-index|grid-(?:area|row|column)(?:-start|-end)?|box-reflect)\s*:(?!\s*(?:none|auto)\s*(?:!important\s*)?(?:;|$))|all\s*:(?!\s*(?:initial|unset|revert(?:-layer)?)\s*(?:!important\s*)?(?:;|$))|margin(?:-[a-z-]+)?\s*:(?!(?:\s*(?:\d*\.?\d+[a-z%]*|auto)(?=[\s;!]|$))+\s*(?:!important\s*)?(?:;|$))|(?:inset(?:-[a-z-]+)?|top|right|bottom|left)\s*:(?!\s*auto\s*(?:!important\s*)?(?:;|$))|content\s*:(?!\s*(?:none|normal|"")\s*(?:!important\s*)?(?:;|$))|(?:(?:min-)?(?:width|height|inline-size|block-size)|padding(?:-[a-z-]+)?)\s*:(?!(?:\s*(?:auto|0|\d{0,2}(?:\.\d+)?px)(?=[\s;!]|$))+\s*(?:!important\s*)?(?:;|$))|zoom\s*:(?!\s*(?:normal|reset|1|0?\.\d+)\s*(?:!important\s*)?(?:;|$))|(?:border(?![a-z-]*radius)(?:-[a-z-]+)?|outline(?:-[a-z-]+)?|box-shadow)\s*:[^;]*?(?:(?<![\w#.-])\d*\.?\d+(?![\d.]|px|%|deg|g?rad|turn)[a-z]|(?<![\w#.-])\d{3,}(?:\.\d+)?px|(?<![\w-])(?:var|calc|min|max|clamp|env|attr)\s*\()|border-image(?:-outset)?\s*:(?!\s*(?:none|0)\s*(?:!important\s*)?(?:;|$)))/i

/** Second line of defense behind the server (themes.py _css): nothing that loads, nothing that leaves the scope. */
function ADVANCED_OK(css: string): boolean {
  if (/[<\\\x00-\x08\x0b-\x1f\x7f\u2028\u2029]|url\s*\(|image(-set)?\s*\(|@import|expression\s*\(|javascript:|position\s*:\s*(fixed|var\s*\()|(?<![\w-])list-style(?:-type)?\s*:[^;{}]*?(?:["']|var\s*\()|(?<![\w.#-])(?:html|body|:root|&)(?:[.#[:(][^\s,{>+~]*?)?::?(?:before|after|backdrop)\b/i.test(css)) return false
  let depth = 0
  // like themes.py _moves_a_pseudo_element: a positioned or moved pseudo-element (::before, ::scroll-button()...) could cover the app, whatever its selector
  const pseudo = [false]
  let seg = ''
  for (const c of css.replace(/"[^"\n]*"|'[^'\n]*'/g, (m) => (m.length > 2 ? '"x"' : '""'))) {
    if (c !== '{' && c !== '}' && c !== ';') {
      seg += c
      continue
    }
    if (pseudo[pseudo.length - 1] && MOVED.test(seg + ';')) return false
    if (c === '{') {
      depth++
      pseudo.push(pseudo[pseudo.length - 1] || /::[a-z-]|:(?:before|after|first-line|first-letter)\b/i.test(seg))
    } else if (c === '}') {
      if (--depth < 0) return false
      pseudo.pop()
    }
    seg = ''
  }
  return depth === 0 && !(pseudo[pseudo.length - 1] && MOVED.test(seg + ';'))
}

/** The text of <style id="mx-theme"> (index.html repeats it before the first paint). */
export const themeCss = (look: ThemeLook, cssOff: boolean) => (look.extra && !cssOff ? `${look.css}\n${look.extra}` : look.css)

export function applyThemeCss(look: ThemeLook | null, cssOff = false) {
  let el = document.getElementById('mx-theme') as HTMLStyleElement | null
  if (!look) return el?.remove()
  if (!el) {
    el = document.createElement('style')
    el.id = 'mx-theme'
    document.head.appendChild(el)
  }
  const css = themeCss(look, cssOff)
  if (el.textContent !== css) el.textContent = css
}

/** `poll`: read again every 20 s while the page is shown (a theme Claude edits on disk sends no event). */
export function useInstalledThemes(enabled = true, poll = false) {
  return useQuery({ queryKey: ['themes'], queryFn: () => api.get<ThemeList>('/api/themes'), enabled, staleTime: 60_000, refetchInterval: poll ? 20_000 : false })
}
