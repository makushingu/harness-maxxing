import type { Undo } from './api'

/** The "Undone · Restore" bar: `files` undone, `back` the photos to put back (the newest first), `expires` when it
 * closes (an absolute time: a view opened again later never brings back an expired bar). */
export type UndoBar = { id: number; label: string; files: number; back: Undo[]; expires: number }

/** A second undo while the bar is up joins it instead of replacing it: Restore puts every file back. An expired bar
 * is never joined. */
export function stackUndo(bar: UndoBar | null, next: UndoBar, now = Date.now()): UndoBar {
  return bar && bar.expires > now ? { ...next, files: bar.files + next.files, back: [...next.back, ...bar.back] } : next
}
