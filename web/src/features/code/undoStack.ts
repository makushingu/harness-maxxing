import type { Undo } from './api'

/** The "Undone · Restore" bar: `files` undone, `back` the photos to put back (the newest first). */
export type UndoBar = { id: number; label: string; files: number; back: Undo[] }

/** A second undo while the bar is up joins it instead of replacing it: Restore puts every file back. */
export function stackUndo(bar: UndoBar | null, next: UndoBar): UndoBar {
  return bar ? { ...next, files: bar.files + next.files, back: [...next.back, ...bar.back] } : next
}
