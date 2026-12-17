// The Files window holds a file with unsaved edits: closing the window, or a project space that sends it to another
// folder, unmounts the editor before any navigation, so the leave guard of FileView never runs. These ask first.
import type { TFn, TVars } from '@/i18n'
import type { WorkspaceTree } from '@/lib/types'
import { confirm } from '@/components/ui'
import { basename } from '@/features/files/kinds'
import { useUnsaved } from '@/pages/files/state'
import { setFocusProject } from './focus'
import { addressIn } from './paths'
import { useDesktop } from './store'

/** True when nothing is unsaved, or the person chose to discard it (the same question as FileView's). */
export async function filesMayLeave(t: TFn): Promise<boolean> {
  const dirty = Object.entries(useUnsaved.getState().paths).filter(([, on]) => on).map(([p]) => p)
  if (!dirty.length) return true
  const vars: TVars = { name: dirty.map((p) => basename(p)).join(', ') }
  return confirm({ title: t('files.unsavedTitle'), description: t('files.unsavedDesc', vars), destructive: true, confirmText: t('files.discard'), cancelText: t('files.keepEditing') })
}

/** Close a window; the Files window asks first when a file in it is not saved. */
export async function closeWindow(id: string, t: TFn) {
  if (id === '/files' && !(await filesMayLeave(t))) return
  useDesktop.getState().close(id)
}

/** setFocusProject, asked from a click: the Files window asks first when the new space sends it to another folder. */
export async function chooseFocusProject(project: string | null, ws: WorkspaceTree | null | undefined, t: TFn) {
  const s = useDesktop.getState()
  const to = project || ''
  const files = s.wins.find((w) => w.id === '/files')
  if (files && to !== s.space) {
    const p = to ? ws?.projects.find((x) => x.name === to) : null
    const folder = p && ws?.root ? `${ws.root.replace(/\/$/, '')}/${p.path}` : null
    if (addressIn(files.path, to, folder) !== files.path && !(await filesMayLeave(t))) return
  }
  setFocusProject(project, ws)
}
