// The Apps panel (the Apps row of the sidebar): every page of Harness and every page extension as tiles, in groups
// with a title that the user creates, renames, deletes and orders (settings `apps_layout`, appsLayout.ts), with a
// search filter, like an app drawer. No edit mode: a click opens the app, a drag moves it (a finger: press, then
// move), a right click (a finger: press and release) opens its menu (open, in the sidebar or not - `sidebar_hidden`
// for the pages, `sidebar_added` for Settings, `pinned` for the extensions -, customize). A dot marks what is in the
// sidebar. The sidebar follows the panel's order. Pages switched off in Settings -> Features are
// not shown.
import * as React from 'react'
import { createPortal } from 'react-dom'
import { useLocation, useNavigate } from 'react-router'
import { ArrowUpRight, Command, Download, FolderPlus, GripVertical, ImageUp, Palette, Pin, PinOff, RotateCcw, Search, Trash2 } from 'lucide-react'
import { useT } from '@/i18n'
import { openPalette } from '@/commands/registry'
import { Dialog, DialogContent, DialogDescription, DialogTitle, DropdownMenuItem, NamedIcon, Segmented, Switch } from '@/components/ui'
import { useContextMenu } from '@/components/ui/context-menu'
import { ICON_NAMES, isEmojiIcon, isImageIcon } from '@/components/ui/icon'
import { useExtensions, useOrderPins, usePinExtension, useSaveSettings, useSettings } from '@/lib/queries'
import type { Settings } from '@/lib/types'
import { cn } from '@/lib/utils'
import { NAV, orderNav } from './nav'
import { useAppsPanel } from './dialog-stores'
import { useCompact } from '@/stores/media'
import { useDesktopOn } from '@/features/desktop/on'
import { installApp, useInstallMode } from '@/pwa'
import { StatusBlock } from './HealthIndicator'
import { HelpMenu } from './HelpMenu'
import { UpdateIndicator } from './UpdateIndicator'
import { AgentsNavExtra, HomeNavExtra, TeamNavExtra } from './Sidebar'
import { BASE, KINDS, flat, kindOf, moveApp, moveGroup, newGroupId, resolveLayout, sameLayout, type AppGroup, type Kind } from './appsLayout'

type Tile = {
  key: string
  name: string
  icon: React.ReactNode
  on: boolean
  pinned: boolean
  open: () => void
  pin: () => void
  /** the icon at the size of a sidebar row (the preview of the side panel) */
  small: React.ReactNode
  /** the icon the user picked (NamedIcon name or emoji), undefined = its own */
  picked?: string
  setIcon: (name: string | null) => void
}

const fold = (s: string) => s.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()

/** Saves a new layout, with the sidebar's page order and pin order that follow from it. */
function useSaveLayout() {
  const save = useSaveSettings()
  const orderPins = useOrderPins()
  const { data: exts } = useExtensions()
  return (l: AppGroup[], extra: Partial<Settings> = {}) => {
    const all = flat(l)
    save.mutate({ ...extra, apps_layout: l, sidebar_order: all.filter((r) => !r.startsWith('/x/')) })
    const pinned = new Set((exts || []).filter((e) => e.pinned).map((e) => e.id))
    const pins = all.filter((r) => r.startsWith('/x/')).map((r) => r.slice(3)).filter((id) => pinned.has(id))
    if (pins.length > 1) orderPins.mutate(pins)
  }
}

export function AppsPanel() {
  const t = useT()
  const navigate = useNavigate()
  const { open, setOpen } = useAppsPanel()
  const full = useDesktopOn()
  const touch = useCompact()
  const install = useInstallMode()
  // a page opened from inside the panel (the status card's links, Help -> Docs) leaves it
  const { pathname } = useLocation()
  React.useEffect(() => setOpen(false), [pathname, setOpen])
  const [q, setQ] = React.useState('')
  // the group whose title is being renamed
  const [editing, setEditing] = React.useState<string | null>(null)
  // the app whose details (Customize) show in a dialog over the panel
  const [selected, setSelected] = React.useState<string | null>(null)
  const { data: s } = useSettings()
  const { data: exts } = useExtensions()
  const save = useSaveSettings()
  const saveLayout = useSaveLayout()
  const pinExt = usePinExtension()
  React.useEffect(() => {
    if (!open) {
      setQ('')
      setSelected(null)
      setEditing(null)
    }
  }, [open])

  const hidden = s?.sidebar_hidden || []
  const added = s?.sidebar_added || []
  const icons = s?.app_icons || {}
  const setIcon = (route: string) => (name: string | null) => {
    const next = { ...icons }
    if (name) next[route] = name
    else delete next[route]
    save.mutate({ app_icons: next })
  }
  const go = (to: string) => {
    setOpen(false)
    navigate(to)
  }
  const tiles = new Map<string, Tile>()
  // the pages, Settings included (out of the sidebar's list until added: it keeps its button in the last line)
  for (const n of orderNav(NAV, s?.sidebar_order)) {
    const optIn = n.group !== 'main'
    const on = !n.setting || (s ? !!s[n.setting] : !!n.defaultOn)
    const Icon = n.icon
    tiles.set(n.to, {
      key: n.to,
      name: t(n.label),
      icon: icons[n.to] ? <NamedIcon name={icons[n.to]} className="size-6" strokeWidth={1.7} /> : <Icon className="size-6" strokeWidth={1.7} />,
      small: icons[n.to] ? <NamedIcon name={icons[n.to]} className="size-[18px]" strokeWidth={1.7} /> : <Icon className="size-[18px]" strokeWidth={1.7} />,
      picked: icons[n.to],
      setIcon: setIcon(n.to),
      on,
      pinned: optIn ? added.includes(n.to) : !hidden.includes(n.to),
      open: () => go(n.to),
      pin: () =>
        save.mutate(
          optIn
            ? { sidebar_added: added.includes(n.to) ? added.filter((r) => r !== n.to) : [...added, n.to] }
            : { sidebar_hidden: hidden.includes(n.to) ? hidden.filter((r) => r !== n.to) : [...hidden, n.to] },
        ),
    })
  }
  for (const e of (exts || []).filter((e) => e.type === 'page' && e.enabled && !e.error).sort((a, b) => a.name.localeCompare(b.name)))
    tiles.set(`/x/${e.id}`, {
      key: `/x/${e.id}`,
      name: e.name,
      icon: <NamedIcon name={icons[`/x/${e.id}`] || e.icon} className="size-6" />,
      small: <NamedIcon name={icons[`/x/${e.id}`] || e.icon} className="size-[18px]" strokeWidth={1.7} />,
      picked: icons[`/x/${e.id}`],
      setIcon: setIcon(`/x/${e.id}`),
      on: true,
      pinned: !!e.pinned,
      open: () => go(`/x/${e.id}`),
      pin: () => pinExt.mutate({ id: e.id, pinned: !e.pinned }),
    })
  const routes = [...tiles.keys()]
  const layout = resolveLayout(
    s?.apps_layout,
    routes.filter((r) => !r.startsWith('/x/')),
    routes.filter((r) => r.startsWith('/x/')),
  )

  // Drag and drop, with pointer events so a finger does it too: a mouse drags once it moved a few pixels, a finger
  // after a short press (a quick swipe still scrolls). The layout as it would be on release shows live; it is saved
  // on release, Escape or a cancelled touch gives it back.
  const [live, setLive] = React.useState<AppGroup[] | null>(null)
  const liveRef = React.useRef<AppGroup[] | null>(null)
  const dragged = React.useRef<{ kind: 'app' | 'group'; id: string } | null>(null)
  const [ghost, setGhost] = React.useState<{ x: number; y: number; id: string; kind: 'app' | 'group' } | null>(null)
  const scroller = React.useRef<HTMLDivElement>(null)
  // a drag ends with a click on the tile under the pointer: that one is swallowed
  const swallow = React.useRef(false)
  // a finger's long press lifted still: its menu, opened by the click that follows (or soon after if none comes)
  const held = React.useRef<(() => void) | null>(null)
  const takeHeld = () => {
    const f = held.current
    held.current = null
    return f
  }
  const setL = (l: AppGroup[] | null) => {
    liveRef.current = l
    setLive(l)
  }
  const shown = live ?? layout
  const searching = !!q.trim()
  const canDrag = !searching && editing === null
  const layoutRef = React.useRef(layout)
  layoutRef.current = layout
  const over = (l: AppGroup[]) => {
    if (!sameLayout(l, liveRef.current ?? layoutRef.current)) setL(l)
  }
  // The pointer at (x, y): over a tile of its section, the dragged app goes before it (after it past its middle);
  // over a group elsewhere, to its end. A sub-group goes before another of its section (after it past its middle).
  const hover = (x: number, y: number) => {
    const d = dragged.current
    if (!d) return
    const el = document.elementFromPoint(x, y)
    const sec = el?.closest<HTMLElement>('[data-group]')
    if (!sec) return
    const group = sec.dataset.group!
    const cur = liveRef.current ?? layoutRef.current
    const target = cur.find((g) => g.id === group)
    if (!target) return
    if (d.kind === 'app') {
      if (target.kind !== kindOf(d.id)) return // the other section: not a drop target
      const tile = el?.closest<HTMLElement>('[data-app]')
      const id = tile?.dataset.app
      if (tile && id && sec.contains(tile)) {
        if (id === d.id) return
        const r = tile.getBoundingClientRect()
        const items = target.items.filter((r) => r !== d.id)
        return over(moveApp(cur, d.id, group, x > r.left + r.width / 2 ? (items[items.indexOf(id) + 1] ?? null) : id))
      }
      if (!target.items.includes(d.id)) over(moveApp(cur, d.id, group, null))
      return
    }
    const g = cur.find((x) => x.id === d.id)
    if (!g || g.kind !== target.kind || d.id === group || target.id === BASE[target.kind]) return
    const r = sec.getBoundingClientRect()
    const rest = cur.filter((x) => x.id !== d.id && x.kind === g.kind)
    const i = rest.findIndex((x) => x.id === group)
    over(moveGroup(cur, d.id, y > r.top + r.height / 2 ? (rest[i + 1]?.id ?? null) : group))
  }
  // `hold`: a finger pressed long then lifted without moving (the app's menu); pressed long then moved, it drags
  const press = (kind: 'app' | 'group', id: string, hold?: (x: number, y: number) => void) => (e: React.PointerEvent) => {
    if (e.button !== 0 || dragged.current) return
    const touch = e.pointerType !== 'mouse'
    if (!canDrag && !(touch && hold)) return
    const x0 = e.clientX
    const y0 = e.clientY
    let at = { x: x0, y: y0 }
    let on = false
    let armed = false
    let timer = 0
    let raf = 0
    const begin = () => {
      on = true
      dragged.current = { kind, id }
      setL(layoutRef.current)
      setGhost({ ...at, id, kind })
      navigator.vibrate?.(10)
      // near the top or the bottom of the panel, it scrolls
      const tick = () => {
        const box = scroller.current?.getBoundingClientRect()
        if (box && scroller.current) {
          const edge = 56
          const dy = at.y < box.top + edge ? -12 : at.y > box.bottom - edge ? 12 : 0
          if (dy) {
            scroller.current.scrollTop += dy
            hover(at.x, at.y)
          }
        }
        raf = requestAnimationFrame(tick)
      }
      raf = requestAnimationFrame(tick)
    }
    const move = (ev: PointerEvent) => {
      at = { x: ev.clientX, y: ev.clientY }
      if (!on) {
        const far = Math.hypot(at.x - x0, at.y - y0) > (touch ? 10 : 5)
        if (!far) return
        if (touch && !armed) return finish(false) // a finger that moves before the press is long enough scrolls
        if (!canDrag) return finish(false)
        begin()
      }
      setGhost({ ...at, id, kind })
      hover(at.x, at.y)
    }
    // while a finger holds or drags, the page must not scroll
    const still = (ev: TouchEvent) => (on || armed) && ev.cancelable && ev.preventDefault()
    const key = (ev: KeyboardEvent) => {
      if (ev.key !== 'Escape' || !on) return
      ev.preventDefault()
      ev.stopPropagation()
      finish(false)
    }
    const finish = (keep: boolean) => {
      clearTimeout(timer)
      cancelAnimationFrame(raf)
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
      window.removeEventListener('pointercancel', cancel)
      window.removeEventListener('touchmove', still)
      window.removeEventListener('keydown', key, true)
      if (!on) {
        // the menu opens on the click that follows the lift (opened before it, that click would close it again)
        if (keep && armed && hold) {
          const p = at
          held.current = () => hold(p.x, p.y)
          setTimeout(() => takeHeld()?.(), 300)
        }
        return
      }
      swallow.current = true
      setTimeout(() => (swallow.current = false), 400) // a finger's click comes a moment after it lifts
      const l = liveRef.current
      dragged.current = null
      setGhost(null)
      setL(null)
      if (keep && l && !sameLayout(l, layoutRef.current)) saveLayout(l)
    }
    const up = () => finish(true)
    const cancel = () => finish(false)
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    window.addEventListener('pointercancel', cancel)
    window.addEventListener('touchmove', still, { passive: false })
    window.addEventListener('keydown', key, true)
    if (touch)
      timer = window.setTimeout(() => {
        armed = true
        navigator.vibrate?.(10)
      }, 350)
  }
  const drag = (id: string): DragProps => ({ press: (hold) => press('app', id, hold), canDrag, dragging: !!live && dragged.current?.id === id })

  const addGroup = (kind: Kind) => {
    const id = newGroupId(layout)
    saveLayout(moveGroup([...layout, { id, title: t('apps.newGroupTitle'), kind, items: [] }], id, null))
    setEditing(id)
  }
  const rename = (id: string, title: string) => {
    setEditing(null)
    const l = layout.map((g) => (g.id === id ? { ...g, title: title.trim().slice(0, 60) || t('apps.newGroupTitle') } : g))
    if (!sameLayout(l, layout)) saveLayout(l)
  }
  // a deleted sub-group gives its apps back to its section's base group
  const remove = (id: string) => {
    const g = layout.find((x) => x.id === id)
    if (!g || g.id === BASE[g.kind]) return
    saveLayout(layout.filter((x) => x.id !== id).map((x) => (x.id === BASE[g.kind] ? { ...x, items: [...x.items, ...g.items] } : x)))
  }

  // a page switched off in Settings -> Features is not shown (it keeps its place in the layout for when it comes back)
  const match = (x: Tile) => x.on && (!searching || fold(x.name).includes(fold(q.trim())))
  const groups = shown.map((g) => ({ g, items: g.items.map((r) => tiles.get(r)!).filter((x) => x && match(x)) }))
  const first = groups.flatMap((x) => x.items).at(0)
  const extensionCount = routes.filter((r) => kindOf(r) === 'extensions').length
  const draggingGroup = live && dragged.current?.kind === 'group' ? dragged.current.id : null

  const grid = (g: AppGroup, items: Tile[]) =>
    items.length ? (
      <div className="grid grid-cols-3 gap-x-3 gap-y-4 sm:grid-cols-4 md:grid-cols-5 lg:grid-cols-6">
        {items.map((x) => (
          <AppTile
            key={x.key}
            tile={x}
            onCustomize={() => setSelected(x.key)}
            drag={drag(x.key)}
            swallow={swallow}
            takeHeld={takeHeld}
          />
        ))}
      </div>
    ) : searching ? null : (
      <p className="mt-1 rounded-xl border border-dashed px-3 py-6 text-center text-sm text-muted-foreground">
        {g.id === BASE.extensions && !live && !extensionCount ? t('apps.noExtensions') : t('apps.dropHere')}
      </p>
    )

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent
        className={cn(
          'gap-0 p-0 md:flex md:p-0',
          // Windows layout: the whole screen over a blurred desktop (above the dock), like a launcher
          full ? 'mx-launchpad md:inset-0 md:h-auto md:max-h-none md:w-auto md:max-w-none md:translate-x-0 md:translate-y-0 md:rounded-none' : 'md:h-[min(88dvh,960px)] md:max-h-none md:max-w-5xl',
        )}
        data-testid="apps-panel"
        data-full={full || undefined}
        onEscapeKeyDown={(e) => editing !== null && e.preventDefault()}
        // touch: no focus in the search on opening, or the keyboard comes up over the apps
        onOpenAutoFocus={(e) => touch && e.preventDefault()}
      >
        <DialogTitle className="sr-only">{t('apps.title')}</DialogTitle>
        <DialogDescription className="sr-only">{t('apps.description')}</DialogDescription>
        <div className={cn('flex shrink-0 items-center gap-3 px-5 py-3.5 md:px-8 md:pr-14', full ? 'mx-auto mt-10 w-full max-w-2xl rounded-2xl border bg-popover/70 md:pr-8' : 'border-b')}>
          <Search className="size-5 shrink-0 text-muted-foreground" strokeWidth={1.7} />
          <input
            autoFocus={!touch}
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && first) first.open()
            }}
            placeholder={t('apps.search')}
            aria-label={t('apps.search')}
            className="h-9 min-w-0 flex-1 bg-transparent text-base outline-none placeholder:text-muted-foreground"
          />
          {touch && (
            // touch: the way to the search of everything (files, sessions, settings, actions), the menu's field before
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                openPalette()
              }}
              data-tour="palette"
              data-testid="apps-palette"
              aria-label={t('palette.open')}
              className="-mr-2 flex size-10 shrink-0 items-center justify-center rounded-xl text-muted-foreground outline-none active:bg-accent [&_svg]:size-5"
            >
              <Command strokeWidth={1.7} />
            </button>
          )}
        </div>
        <div
          ref={scroller}
          // full screen: a click on the empty background closes, like a launcher
          onClick={(e) => full && e.target === e.currentTarget && setOpen(false)}
          className={cn('min-h-0 flex-1 overflow-y-auto overscroll-contain px-5 pt-5 pb-[calc(2rem+var(--safe-bottom))] md:px-8 md:pb-8', full && 'md:pt-8 [&>*]:mx-auto [&>*]:max-w-5xl')}
        >
          {KINDS.map((kind) => {
            const mine = groups.filter((x) => x.g.kind === kind)
            if (searching && !mine.some((x) => x.items.length)) return null
            const [base, ...subs] = mine
            return (
              <div key={kind} data-section={kind} className="mt-10 first:mt-0">
                <div className="flex h-9 items-center gap-2 pb-2">
                  <h3 className="flex-1 truncate text-base font-semibold text-foreground">{kind === 'features' ? t('apps.features') : t('ext.hubTitle')}</h3>
                  {!searching && (
                    <button
                      type="button"
                      onClick={() => addGroup(kind)}
                      data-testid={`apps-new-group-${kind}`}
                      className="flex h-8 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-sm text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring"
                    >
                      <FolderPlus className="size-4" strokeWidth={1.7} />
                      {t('apps.newGroup')}
                    </button>
                  )}
                </div>
                <section data-group={base.g.id}>
                  {grid(base.g, base.items)}
                </section>
                {subs.map(({ g, items }) =>
                  searching && !items.length ? null : (
                    <section
                      key={g.id}
                      data-group={g.id}
                      className={cn('group/sec mt-6 border-l-2 pl-5', draggingGroup === g.id && 'opacity-50')}
                    >
                      <div className="flex h-9 items-center gap-1 pb-2">
                        {canDrag && (
                          <span onPointerDown={press('group', g.id)} className="-ml-2 flex size-8 shrink-0 cursor-grab touch-none items-center justify-center text-muted-foreground opacity-0 transition-opacity group-hover/sec:opacity-100 pointer-coarse:opacity-100" aria-hidden>
                            <GripVertical className="size-4" />
                          </span>
                        )}
                        {editing === g.id ? (
                          <input
                            autoFocus
                            defaultValue={g.title}
                            maxLength={60}
                            aria-label={t('apps.groupTitle')}
                            onFocus={(e) => e.currentTarget.select()}
                            onBlur={(e) => rename(g.id, e.currentTarget.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') e.currentTarget.blur()
                              if (e.key === 'Escape') {
                                e.preventDefault()
                                setEditing(null)
                              }
                            }}
                            className="h-8 min-w-0 flex-1 rounded-md border bg-fill-1 px-2 text-sm font-medium outline-none focus-visible:ring-2 focus-visible:ring-ring"
                          />
                        ) : (
                          <button
                            type="button"
                            onClick={() => !searching && setEditing(g.id)}
                            title={searching ? undefined : t('apps.rename')}
                            className={cn('min-w-0 truncate rounded px-1 text-left text-sm font-medium text-foreground/80 outline-none focus-visible:ring-2 focus-visible:ring-ring', !searching && 'hover:text-foreground hover:underline')}
                          >
                            {g.title || t('apps.newGroupTitle')}
                          </button>
                        )}
                        <span className="flex-1" />
                        {!searching && editing !== g.id && (
                          <button
                            type="button"
                            onClick={() => remove(g.id)}
                            title={t('apps.deleteGroup')}
                            aria-label={`${t('apps.deleteGroup')}: ${g.title}`}
                            className="flex size-8 items-center justify-center rounded-md text-muted-foreground opacity-0 outline-none transition group-hover/sec:opacity-100 hover:bg-accent hover:text-foreground focus-visible:opacity-100 focus-visible:ring-2 focus-visible:ring-ring pointer-coarse:opacity-100"
                          >
                            <Trash2 className="size-4" />
                          </button>
                        )}
                      </div>
                      {grid(g, items)}
                    </section>
                  ),
                )}
              </div>
            )
          })}
          {searching && !groups.some((x) => x.items.length) && <p className="py-10 text-center text-sm text-muted-foreground">{t('apps.nothing')}</p>}
          {touch && install && !searching && (
            // touch: the tab bar replaced the menu drawer that offered it
            <button
              type="button"
              onClick={() => {
                setOpen(false)
                void installApp()
              }}
              className="mt-8 flex h-11 w-full items-center justify-center gap-2.5 rounded-xl border text-sm text-muted-foreground outline-none active:bg-accent"
              data-testid="apps-install"
            >
              <Download className="size-[18px]" /> {t('pwa.install')}
            </button>
          )}
          {touch && !searching && (
            // touch: the status block of the sidebar (update, health, CPU / RAM / disk, Claude plan, theme, help), that
            // the dot on the Apps tab points to
            <div className="mx-frame mt-8 overflow-hidden rounded-2xl border [&>[data-testid=sidebar-status]]:border-t-0 [&>[data-testid=sidebar-status]]:pb-3" data-testid="apps-status">
              <div className="px-3 pt-2 empty:hidden">
                <UpdateIndicator />
              </div>
              <StatusBlock tail={<HelpMenu collapsed={false} compact />} />
            </div>
          )}
        </div>
        {ghost &&
          createPortal(
            // what is dragged follows the pointer (the dialog's transform would shift a fixed element inside it)
            <div className="pointer-events-none fixed z-[100] -translate-x-1/2 -translate-y-1/2" style={{ left: ghost.x, top: ghost.y }} data-testid="apps-ghost">
              {ghost.kind === 'app' ? (
                <span className="flex size-16 scale-110 items-center justify-center overflow-hidden rounded-[22px] border bg-popover text-foreground shadow-pop [&>svg]:size-7 [&>img]:size-full [&>img]:rounded-none">{tiles.get(ghost.id)?.icon}</span>
              ) : (
                <span className="flex h-9 items-center rounded-lg border bg-popover px-3 text-sm font-medium shadow-pop">{layout.find((g) => g.id === ghost.id)?.title}</span>
              )}
            </div>,
            document.body,
          )}
        {selected && tiles.get(selected) && <AppInspector key={selected} tile={tiles.get(selected)!} onClose={() => setSelected(null)} />}
      </DialogContent>
    </Dialog>
  )
}

type DragProps = { press: (hold: (x: number, y: number) => void) => (e: React.PointerEvent) => void; canDrag: boolean; dragging: boolean }

function AppTile({ tile, drag, swallow, takeHeld, onCustomize }: { tile: Tile; drag: DragProps; swallow: React.RefObject<boolean>; takeHeld: () => (() => void) | null; onCustomize: () => void }) {
  const t = useT()
  const touch = useCompact()
  // right click with a mouse; a finger's long press is handled with the drag (lifted still = this menu, moved = drag)
  const ctx = useContextMenu({ touch: false })
  const items = (
    <>
      <DropdownMenuItem onSelect={tile.open}>
        <ArrowUpRight /> {t('apps.open')}
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={tile.pin}>
        {tile.pinned ? <PinOff /> : <Pin />} {tile.pinned ? t('apps.unpin') : t('apps.pin')}
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={onCustomize}>
        <Palette /> {t('apps.customize')}
      </DropdownMenuItem>
    </>
  )
  return (
    <>
      <div
        {...ctx.props}
        onPointerDown={drag.press(ctx.openAt)}
        onDragStart={(e) => e.preventDefault()}
        className={cn('relative select-none [-webkit-touch-callout:none]', drag.dragging && 'opacity-30', drag.canDrag && 'cursor-grab')}
        data-app={tile.key}
        data-pinned={tile.pinned || undefined}
      >
        <button
          type="button"
          onClick={() => {
            const menu = takeHeld()
            if (menu) menu()
            else if (!swallow.current) tile.open()
          }}
          className="group/tile flex w-full flex-col items-center gap-2.5 rounded-2xl px-2 pt-4 pb-3 outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring"
        >
          <span className="relative">
            <span
              className={cn(
                'flex size-16 items-center justify-center overflow-hidden rounded-[22px] border bg-fill-1 text-foreground shadow-xs transition [&>svg]:size-7 [&>img]:size-full [&>img]:rounded-none group-hover/tile:scale-105',
              )}
            >
              {tile.icon}
            </span>
            {/* touch (no sidebar): the counters of its rows - unread notifications on Home, chats, agents */}
            {touch && TILE_COUNT[tile.key] && <span className="pointer-events-none absolute -top-1.5 -right-2 flex">{TILE_COUNT[tile.key]}</span>}
            {/* in the sidebar (touch has none: the dot read as an unread badge on every app) */}
            {!touch && tile.pinned && <span className="absolute -right-0.5 -bottom-0.5 size-3 rounded-full border-2 border-background bg-primary" title={t('apps.inSidebar')} data-testid="apps-pinned-dot" />}
          </span>
          <span className="w-full truncate text-center text-sm font-medium text-foreground">{tile.name}</span>
        </button>
      </div>
      {ctx.menu(items, { className: 'w-60' })}
    </>
  )
}

const TILE_COUNT: Record<string, React.ReactNode> = {
  '/': <HomeNavExtra collapsed={false} />,
  '/team': <TeamNavExtra collapsed={false} />,
  '/agents': <AgentsNavExtra collapsed={false} />,
}

/** An uploaded image as an icon: drawn on a 128 px square (cover), kept as a small WebP data URL (PNG where the
 *  browser cannot encode WebP). SVG files too: the browser rasterizes them, so no script of theirs ever runs. */
function imageIcon(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(file)
    const img = new Image()
    img.onload = () => {
      const n = 128
      const c = document.createElement('canvas')
      c.width = c.height = n
      const g = c.getContext('2d')!
      const w = img.naturalWidth || n
      const h = img.naturalHeight || n
      const k = Math.max(n / w, n / h)
      g.drawImage(img, (n - w * k) / 2, (n - h * k) / 2, w * k, h * k)
      URL.revokeObjectURL(url)
      const webp = c.toDataURL('image/webp', 0.85)
      resolve(webp.startsWith('data:image/webp') ? webp : c.toDataURL('image/png'))
    }
    img.onerror = () => {
      URL.revokeObjectURL(url)
      reject(new Error('image'))
    }
    img.src = url
  })
}

const EMOJI = ['🚀', '⭐', '🔥', '💡', '🎯', '📈', '📊', '💬', '📬', '📁', '🗂️', '🧠', '🤖', '🛠️', '⚙️', '🔒', '🌐', '🛰️', '📡', '🧪', '🎨', '🎬', '🎵', '📷', '🛒', '💰', '💳', '🏠', '📅', '⏰', '✅', '📝', '📚', '🔍', '🌿', '🌙', '☀️', '⚡', '🧩', '🎮', '🏆', '❤️']

/** Edit mode: the details of the app picked in the grid, in a dialog over the panel: how its
 *  sidebar row will look, whether it is in the sidebar, and its icon - one of the icon set, an emoji or an image of
 *  your own - shown everywhere the app is. */
function AppInspector({ tile, onClose }: { tile: Tile; onClose: () => void }) {
  const t = useT()
  const [tab, setTab] = React.useState<'icons' | 'emoji' | 'image'>(isImageIcon(tile.picked) ? 'image' : isEmojiIcon(tile.picked) ? 'emoji' : 'icons')
  const [q, setQ] = React.useState('')
  const [typed, setTyped] = React.useState('')
  const [bad, setBad] = React.useState(false)
  const [over, setOver] = React.useState(false)
  const file = React.useRef<HTMLInputElement>(null)
  const query = q.trim().toLowerCase()
  const names = ICON_NAMES.filter((n) => !query || n.includes(query))
  const upload = async (f: File | undefined) => {
    if (!f) return
    setBad(false)
    try {
      tile.setIcon(await imageIcon(f))
    } catch {
      setBad(true)
    }
  }
  const cell = (on: boolean) =>
    cn('flex aspect-square items-center justify-center rounded-lg text-foreground outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring', on && 'bg-accent ring-1 ring-border')
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent data-testid="apps-inspector" onDragOver={(e) => e.stopPropagation()} className="gap-0 p-0 md:h-[min(80dvh,720px)] md:max-w-md md:p-0 max-md:pb-[var(--safe-bottom)]">
      <div className="flex shrink-0 items-center gap-3 border-b px-5 py-4 md:pr-12">
        <span className="flex size-10 shrink-0 items-center justify-center overflow-hidden rounded-xl border bg-fill-1 [&>svg]:size-5 [&>img]:size-full [&>img]:rounded-none">{tile.icon}</span>
        <DialogTitle className="min-w-0 flex-1 truncate">{tile.name}</DialogTitle>
        <DialogDescription className="sr-only">{t('apps.iconHint')}</DialogDescription>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain max-md:overflow-visible">
        {/* how its row of the sidebar will look */}
        <div className="px-4 pt-4">
          <div className="flex h-11 items-center gap-3 rounded-lg border bg-fill-1 px-3 text-sm font-medium [&_svg]:size-[18px] [&_img]:size-[18px] [&>span:first-child>span]:size-[18px]" data-testid="apps-preview">
            <span className="flex size-[18px] shrink-0 items-center justify-center">{tile.small}</span>
            <span className="truncate">{tile.name}</span>
          </div>
        </div>
        <label className="flex cursor-pointer items-center gap-3 px-4 py-4">
          <span className="flex-1">
            <span className="block text-sm font-medium">{t('apps.inSidebar')}</span>
          </span>
          <Switch checked={tile.pinned} onCheckedChange={() => tile.pin()} data-testid="apps-pin" />
        </label>
        <div className="border-t px-4 pt-4">
          <p className="pb-2 text-sm font-medium">{t('apps.iconTitle')}</p>
          <Segmented
            size="sm"
            value={tab}
            onChange={setTab}
            aria-label={t('apps.iconTitle')}
            options={[
              { value: 'icons', label: t('apps.tabIcon') },
              { value: 'emoji', label: t('apps.tabEmoji') },
              { value: 'image', label: t('apps.tabImage') },
            ]}
          />
        </div>
        {tab === 'icons' && (
          <div className="px-4 pt-3 pb-4">
            <div className="flex items-center gap-2 rounded-md border px-2.5">
              <Search className="size-4 shrink-0 text-muted-foreground" strokeWidth={1.7} />
              <input
                value={q}
                onChange={(e) => setQ(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && names[0]) tile.setIcon(names[0])
                }}
                placeholder={t('apps.iconSearch')}
                aria-label={t('apps.iconSearch')}
                className="h-8 min-w-0 flex-1 bg-transparent text-sm outline-none placeholder:text-muted-foreground"
              />
            </div>
            <div className="grid grid-cols-7 gap-1 pt-2">
              {names.map((n) => (
                <button type="button" key={n} title={n} onClick={() => tile.setIcon(n)} className={cell(tile.picked === n)}>
                  <NamedIcon name={n} className="size-5" strokeWidth={1.7} />
                </button>
              ))}
            </div>
          </div>
        )}
        {tab === 'emoji' && (
          <div className="px-4 pt-3 pb-4">
            <input
              value={typed}
              onChange={(e) => {
                setTyped(e.target.value)
                const v = e.target.value.trim()
                if (isEmojiIcon(v)) tile.setIcon(v)
              }}
              placeholder={t('apps.emojiType')}
              aria-label={t('apps.emojiType')}
              className="h-9 w-full rounded-md border bg-transparent px-2.5 text-sm outline-none placeholder:text-muted-foreground focus-visible:ring-2 focus-visible:ring-ring"
            />
            <div className="grid grid-cols-7 gap-1 pt-2">
              {EMOJI.map((e) => (
                <button type="button" key={e} onClick={() => tile.setIcon(e)} className={cn(cell(tile.picked === e), 'text-xl')}>
                  {e}
                </button>
              ))}
            </div>
          </div>
        )}
        {tab === 'image' && (
          <div className="px-4 pt-3 pb-4">
            <input ref={file} type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/svg+xml" className="hidden" onChange={(e) => upload(e.target.files?.[0])} data-testid="apps-image-input" />
            <button
              type="button"
              onClick={() => file.current?.click()}
              onDragOver={(e) => {
                e.preventDefault()
                e.stopPropagation()
                setOver(true)
              }}
              onDragLeave={() => setOver(false)}
              onDrop={(e) => {
                e.preventDefault()
                e.stopPropagation()
                setOver(false)
                upload(e.dataTransfer.files?.[0])
              }}
              className={cn(
                'flex w-full flex-col items-center gap-3 rounded-xl border border-dashed px-4 py-8 text-center text-sm text-muted-foreground outline-none transition-colors hover:bg-accent hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
                over && 'border-ring bg-accent text-foreground',
              )}
            >
              {isImageIcon(tile.picked) ? <NamedIcon name={tile.picked} className="size-16 rounded-2xl" /> : <ImageUp className="size-7" strokeWidth={1.7} />}
              {t('apps.imagePick')}
            </button>
            {bad && <p className="pt-2 text-xs text-destructive">{t('apps.imageBad')}</p>}
          </div>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-2 border-t px-4 py-2.5">
        <p className="flex-1 text-xs text-muted-foreground">{t('apps.iconHint')}</p>
        {tile.picked && (
          <button type="button" onClick={() => tile.setIcon(null)} className="flex h-8 shrink-0 items-center gap-1.5 rounded-md px-2.5 text-xs text-muted-foreground hover:bg-accent hover:text-foreground">
            <RotateCcw className="size-3.5" />
            {t('apps.iconReset')}
          </button>
        )}
      </div>
      </DialogContent>
    </Dialog>
  )
}
