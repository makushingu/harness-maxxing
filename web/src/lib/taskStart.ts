/* The task a new session is started for (Tasks -> Start a session): linked to that session once it exists
 * (pages/sessions/Column.tsx), when its first message still carries the title of the task - the user may have
 * started something else in that new session. Keyed like the drafts: `new:<topic path>`. Kept for the tab
 * (sessionStorage): a reload before the first message keeps the link. Forgotten after TTL: a draft left
 * aside never ties the task to a later session of the topic. */
type Waiting = { id: string; title: string; at: number }
const TTL = 15 * 60_000
const waiting = new Map<string, Waiting>()
const stored = (k: string) => `mx-task-start:${k}`
function read(k: string): Waiting | null {
  let w: Waiting | null = waiting.get(k) ?? null
  if (!w) {
    try {
      const v = JSON.parse(sessionStorage.getItem(stored(k)) || 'null')
      w = v && typeof v.id === 'string' && typeof v.title === 'string' && typeof v.at === 'number' ? { id: v.id, title: v.title, at: v.at } : null
    } catch {
      w = null
    }
  }
  return w && Date.now() - w.at < TTL ? w : null
}
export function giveTask(k: string, id: string, title: string) {
  const w = { id, title, at: Date.now() }
  waiting.set(k, w)
  try {
    sessionStorage.setItem(stored(k), JSON.stringify(w))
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
  return w && message.trimStart().startsWith(w.title.trim()) ? w.id : null   // the draft starts with the title
}
