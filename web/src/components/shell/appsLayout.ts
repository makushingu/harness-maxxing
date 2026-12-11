// The Apps panel's layout (settings `apps_layout`): two sections, Features (page routes like /files) and Extensions
// (extension pages /x/<id>), that never mix. Each has its base group (id `features` / `extensions`, no title, shown
// first) and the sub-groups the user creates in it, with a title. The sidebar follows the panel's order: its pages and
// its pinned extension pages (`sidebar_order` and the pin order are rewritten from it on each change).
import type { AppGroup } from '@/lib/types'

export type { AppGroup }
export type Kind = AppGroup['kind']

export const BASE: Record<Kind, string> = { features: 'features', extensions: 'extensions' }
export const KINDS: Kind[] = ['features', 'extensions']

/** The section of an app. */
export const kindOf = (route: string): Kind => (route.startsWith('/x/') ? 'extensions' : 'features')

/** The layout to show, in its canonical order (Features base, its sub-groups, Extensions base, its sub-groups): the
 *  saved groups with only the apps that exist and belong to their section; an app not placed yet (a page switched on
 *  later, a new extension) at the end of its section's base group. */
export function resolveLayout(saved: AppGroup[] | undefined, pages: string[], exts: string[]): AppGroup[] {
  const known = new Set([...pages, ...exts])
  const seen = new Set<string>()
  const clean = (saved || []).map((g) => {
    // a base group keeps to its own section, whatever kind it was saved with (it would show twice otherwise)
    const kind: Kind = g.id === BASE.features ? 'features' : g.kind === 'extensions' || g.id === BASE.extensions ? 'extensions' : 'features'
    const items = g.items.filter((r) => known.has(r) && kindOf(r) === kind && !seen.has(r))
    items.forEach((r) => seen.add(r))
    return { ...g, kind, items }
  })
  const out: AppGroup[] = []
  for (const kind of KINDS) {
    const base = clean.find((g) => g.id === BASE[kind]) || { id: BASE[kind], title: '', kind, items: [] }
    base.items = [...base.items, ...(kind === 'features' ? pages : exts).filter((r) => !seen.has(r))]
    out.push({ ...base, title: '' }, ...clean.filter((g) => g.kind === kind && g.id !== BASE[kind]))
  }
  return out
}

/** Every app of the layout in its order. */
export const flat = (l: AppGroup[]) => l.flatMap((g) => g.items)

/** `l` with the apps of `order` (dragged in the sidebar) put in that order, in the slots they already hold. */
export function reslot(l: AppGroup[], order: string[]): AppGroup[] {
  const set = new Set(order)
  const queue = order.filter((r) => flat(l).includes(r))
  return l.map((g) => ({ ...g, items: g.items.map((r) => (set.has(r) && queue.length ? queue.shift()! : r)) }))
}

/** `l` with app `id` moved into group `group` (of its own section only), before `before` (null = at the end). */
export function moveApp(l: AppGroup[], id: string, group: string, before: string | null): AppGroup[] {
  const target = l.find((x) => x.id === group)
  if (!target || target.kind !== kindOf(id)) return l
  const out = l.map((g) => ({ ...g, items: g.items.filter((r) => r !== id) }))
  const g = out.find((x) => x.id === group)!
  const at = before ? g.items.indexOf(before) : -1
  g.items.splice(at < 0 ? g.items.length : at, 0, id)
  return out
}

/** `l` with sub-group `id` moved before sub-group `before` of the same section (null = last of the section). */
export function moveGroup(l: AppGroup[], id: string, before: string | null): AppGroup[] {
  const g = l.find((x) => x.id === id)
  const b = before ? l.find((x) => x.id === before) : null
  if (!g || id === before || g.id === BASE[g.kind] || (b && (b.kind !== g.kind || b.id === BASE[b.kind]))) return l
  const out = l.filter((x) => x.id !== id)
  let at = b ? out.indexOf(b) : out.map((x) => x.kind).lastIndexOf(g.kind) + 1
  if (at < 0) at = out.length
  out.splice(at, 0, g)
  return out
}

export const sameLayout = (a: AppGroup[], b: AppGroup[]) => JSON.stringify(a) === JSON.stringify(b)

/** A new group id, not used yet. */
export const newGroupId = (l: AppGroup[]) => {
  for (let i = 1; ; i++) if (!l.some((g) => g.id === `g${i}`)) return `g${i}`
}

/** The sub-group of each app placed in one (the sidebar shows its title above its first app); base groups have none. */
export function subGroups(l: AppGroup[] | undefined): Map<string, AppGroup> {
  const out = new Map<string, AppGroup>()
  for (const g of l || []) if (g.id !== BASE[g.kind]) for (const r of g.items) if (!out.has(r)) out.set(r, g)
  return out
}
