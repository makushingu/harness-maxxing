/* The task a new session is started for (Tasks -> Start a session): linked to that session once it exists
 * (pages/sessions/Column.tsx), when its first message still carries the title of the task - the user may have
 * started something else in that new session. Keyed like the drafts: `new:<topic path>`. Kept for the tab
 * (sessionStorage): a reload before the first message keeps the link. */
const waiting = new Map<string, { id: string; title: string }>()
const stored = (k: string) => `mx-task-start:${k}`
function read(k: string): { id: string; title: string } | null {
  const w = waiting.get(k)
  if (w) return w
  try {
    const v = JSON.parse(sessionStorage.getItem(stored(k)) || 'null')
    return v && typeof v.id === 'string' && typeof v.title === 'string' ? { id: v.id, title: v.title } : null
  } catch {
    return null
  }
}
export function giveTask(k: string, id: string, title: string) {
  waiting.set(k, { id, title })
  try {
    sessionStorage.setItem(stored(k), JSON.stringify({ id, title }))
  } catch {
    /* private mode: this page load only */
  }
}
export const hasTask = (k: string) => read(k) !== null
export function takeTask(k: string, message: string): string | null {
  const w = read(k)
  waiting.delete(k)
  try {
    sessionStorage.removeItem(stored(k))
  } catch {
    /* private mode */
  }
  return w && message.includes(w.title) ? w.id : null
}
