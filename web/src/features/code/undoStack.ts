import type { Undo } from './api'

/** The "Undone · Restore" bar: `files` undone, `back` the photos to put back (the newest first), `expires` when it
 * closes (an absolute time: a view opened again later never brings back an expired bar). */
export type UndoBar = { id: number; /** the session whose changes were undone */ sid: string; label: string; files: number; back: Undo[]; expires: number }

/** A second undo of the same session while the bar is up joins it instead of replacing it: Restore puts every file
 * back. An expired bar, or another session's, is never joined. */
export function stackUndo(bar: UndoBar | null, next: UndoBar, now = Date.now()): UndoBar {
  return bar && bar.expires > now && bar.sid === next.sid ? { ...next, files: bar.files + next.files, back: [...next.back, ...bar.back] } : next
}

/** The server puts back at most 20 repositories per call (`/api/code/undo`): more are sent in batches. */
export function undoBatches<T>(repos: T[], size = 20): T[][] {
  const out: T[][] = []
  for (let i = 0; i < repos.length; i += size) out.push(repos.slice(i, i + size))
  return out
}
