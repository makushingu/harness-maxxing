// What sits on the desktop itself, under the windows: the folders (every project; in a project's space, its topics)
// that open in the Files page, and the widgets of the dashboard the user keeps there (the home page's own card,
// `pages/dashboard/WidgetCard`, in a box that is moved by its title line and resized by its corner; their boxes are
// saved on the server with the dashboard's layout: GET / PUT /api/dashboard/desk).
import * as React from 'react'
import { useNavigate } from 'react-router'
import { Folder, FolderOpen, MessageSquare, Plus, Target, X } from 'lucide-react'
import { Button, DropdownMenuItem, Sensitive, Tooltip, useContextMenu, useMask } from '@/components/ui'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { useT } from '@/i18n'
import { useDashboard, useDesk, useFillPendingWidgets, useSaveDesk, useWorkspace } from '@/lib/queries'
import type { DeskWidget, Widget } from '@/lib/types'
import { pcVars } from '@/features/pcolor'
import { WidgetCard } from '@/pages/dashboard/WidgetCard'
import { useFocusProject } from './focus'
import { chooseFocusProject } from './unsaved'

type Area = { w: number; h: number }
/** Room kept for the dock under what sits on the desktop. */
const DOCK_ROOM = 76

/** `/files?path=` of a folder of the workspace. */
export const filesAt = (root: string | undefined, rel: string) => `/files?path=${encodeURIComponent(`${(root || '').replace(/\/$/, '')}/${rel}`)}`

type FolderItem = { key: string; label: string; emoji: string; color: string; files: string; project: string; topic: string | null }

function FolderIcon({ f }: { f: FolderItem }) {
  const t = useT()
  const navigate = useNavigate()
  const { data: ws } = useWorkspace()
  const ctx = useContextMenu()
  const mask = useMask()
  const open = () => navigate(f.files)
  const items = (
    <>
      <DropdownMenuItem onSelect={open}>
        <FolderOpen /> {t('desktop.openFiles')}
      </DropdownMenuItem>
      {f.topic ? (
        <>
          <DropdownMenuItem onSelect={() => navigate(`/sessions?path=${encodeURIComponent(f.topic!)}`)}>
            <MessageSquare /> {t('desktop.sessions')}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => navigate(`/sessions?path=${encodeURIComponent(f.topic!)}&new=1`)}>
            <Plus /> {t('desktop.newSession')}
          </DropdownMenuItem>
        </>
      ) : (
        <DropdownMenuItem onSelect={() => void chooseFocusProject(f.project, ws, t)}>
          <Target /> {t('desktop.focus')}
        </DropdownMenuItem>
      )}
    </>
  )
  return (
    <li {...ctx.props}>
      <button type="button" className="mx-desk-folder" data-folder={f.key} style={pcVars(f.color)} data-pc-chip={f.color ? '' : undefined} onDoubleClick={open} onKeyDown={(e) => e.key === 'Enter' && open()} title={mask(f.label, 8)}>
        <span className="mx-desk-folder-ico">
          <Folder strokeWidth={1.4} />
          {f.emoji && <span aria-hidden>{f.emoji}</span>}
        </span>
        <span className="mx-desk-folder-name">
          <Sensitive length={8}>{f.label}</Sensitive>
        </span>
      </button>
      {ctx.menu(items)}
    </li>
  )
}

/** The folders of the desktop, in columns from the top left: the projects, or the topics of the project in focus. */
function Folders() {
  const t = useT()
  const { data: ws } = useWorkspace()
  const focus = useFocusProject()
  const folders = React.useMemo<FolderItem[]>(() => {
    const projects = ws?.projects || []
    const p = focus ? projects.find((x) => x.name === focus) : null
    if (p) return p.topics.map((tp) => ({ key: tp.path, label: tp.name, emoji: '', color: p.color, files: filesAt(ws?.root, tp.path), project: p.name, topic: tp.path }))
    return projects.map((x) => ({ key: x.path, label: x.name, emoji: x.emoji, color: x.color, files: filesAt(ws?.root, x.path), project: x.name, topic: null }))
  }, [ws, focus])
  if (!folders.length) return null
  return (
    <ul className="mx-desk-folders" aria-label={t('desktop.folders')} data-testid="desk-folders">
      {folders.map((f) => (
        <FolderIcon key={f.key} f={f} />
      ))}
    </ul>
  )
}

const W_MIN = 220
const H_MIN = 140

function DeskCard({ it, w, index, area, onChange, onRemove }: { it: DeskWidget; w: Widget; index: number; area: Area; onChange: (box: DeskWidget) => void; onRemove: () => void }) {
  const t = useT()
  const el = React.useRef<HTMLDivElement>(null)
  // kept reachable whatever the size of the desktop today
  const box = { w: Math.min(it.w, area.w), h: Math.min(it.h, Math.max(H_MIN, area.h - DOCK_ROOM)) }
  const x = Math.max(0, Math.min(it.x, area.w - box.w))
  const y = Math.max(0, Math.min(it.y, Math.max(0, area.h - DOCK_ROOM - box.h)))

  const drag = (mode: 'move' | 'size') => (e: React.PointerEvent<HTMLElement>) => {
    if (e.button !== 0 || (mode === 'move' && (e.target as Element).closest('button, a'))) return
    const node = el.current
    if (!node) return
    if (mode === 'size') e.preventDefault()
    const handle = e.currentTarget
    // taken at once: a pointer that leaves the small handle before the 5 px of a drag still sends its moves and its release here
    handle.setPointerCapture(e.pointerId)
    const sx = e.clientX
    const sy = e.clientY
    let cur = { x, y, ...box }
    let moved = false
    let raf = 0
    const paint = () => {
      raf = 0
      Object.assign(node.style, { left: `${cur.x}px`, top: `${cur.y}px`, width: `${cur.w}px`, height: `${cur.h}px` })
    }
    const onMove = (ev: PointerEvent) => {
      const dx = ev.clientX - sx
      const dy = ev.clientY - sy
      if (!moved) {
        if (Math.abs(dx) + Math.abs(dy) < 5) return
        moved = true
        node.dataset.drag = ''
      }
      cur =
        mode === 'move'
          ? { ...cur, x: Math.max(0, Math.min(x + dx, area.w - box.w)), y: Math.max(0, Math.min(y + dy, area.h - 48)) }
          : { ...cur, w: Math.max(W_MIN, Math.min(box.w + dx, area.w - x)), h: Math.max(H_MIN, Math.min(box.h + dy, area.h - y)) }
      if (!raf) raf = requestAnimationFrame(paint)
    }
    const onUp = () => {
      handle.removeEventListener('pointermove', onMove)
      handle.removeEventListener('pointerup', onUp)
      handle.removeEventListener('pointercancel', onUp)
      cancelAnimationFrame(raf)
      delete node.dataset.drag
      if (moved) onChange({ id: it.id, x: Math.round(cur.x), y: Math.round(cur.y), w: Math.round(cur.w), h: Math.round(cur.h) })
    }
    handle.addEventListener('pointermove', onMove)
    handle.addEventListener('pointerup', onUp)
    handle.addEventListener('pointercancel', onUp)
  }

  return (
    <div ref={el} className="mx-desk-widget group/dw" data-testid="desk-widget" data-widget={it.id} style={{ left: x, top: y, width: box.w, height: box.h }}>
      <ErrorBoundary variant="card" resetKey={w.card?.updated} className="h-full rounded-xl border bg-card">
        <WidgetCard
          w={w}
          index={index}
          fill
          onHeadPointerDown={drag('move')}
          tools={
            <Tooltip content={t('desktop.widgetOff')}>
              <Button variant="ghost" size="icon-sm" className="size-7 text-muted-foreground opacity-0 transition-opacity group-hover/dw:opacity-100 focus-visible:opacity-100" onClick={onRemove} aria-label={`${t('desktop.widgetOff')} · ${w.title}`} data-testid="desk-widget-off">
                <X className="size-3.5" />
              </Button>
            </Tooltip>
          }
        />
      </ErrorBoundary>
      <i className="mx-desk-widget-corner" onPointerDown={drag('size')} aria-hidden />
    </div>
  )
}

/** The widgets kept on the desktop. The dashboard (its cards) is asked only when there is one. */
function Widgets({ area }: { area: Area }) {
  const items = useDesk().data?.items
  const { data } = useDashboard(!!items?.length)
  const save = useSaveDesk()
  const shown = React.useMemo(() => (items || []).map((it) => ({ it, w: data?.widgets.find((x) => x.id === it.id) })).filter((x): x is { it: DeskWidget; w: Widget } => !!x.w), [items, data])
  useFillPendingWidgets(React.useMemo(() => shown.map((x) => x.w), [shown]))
  if (!items?.length) return null
  return (
    <>
      {shown.map(({ it, w }, i) => (
        <DeskCard key={it.id} it={it} w={w} index={i} area={area} onChange={(box) => save.mutate(items.map((x) => (x.id === box.id ? box : x)))} onRemove={() => save.mutate(items.filter((x) => x.id !== it.id))} />
      ))}
    </>
  )
}

export function Surface({ area }: { area: Area }) {
  return (
    <>
      <Folders />
      <Widgets area={area} />
    </>
  )
}
