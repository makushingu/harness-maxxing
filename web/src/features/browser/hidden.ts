// The browser line of a session hidden by its x (SessionBrowser): kept for the session, not for the line, which is
// mounted again on each return to the session and would miss a turn begun while it was away.

/** Sessions whose line the user hid, with whether Claude was using the browser then and whether it has stopped since
 * (`gap`). Not the turn count: it goes up at the end of a turn while the session stays running when a message is
 * queued, and `using` stays true up to 15 s after the turn (the server tidies the profile). */
const hidden = new Map<string, { using: boolean; gap: boolean }>()

/** Hide the line of `sid` (its x). Hidden while `using` stays true, during the turn or in the 15 s after it: a use of
 * the browser after a moment without one is a new one and brings the line back. */
export function hideLine(sid: string, using: boolean): void {
  hidden.set(sid, { using, gap: false })
}

/** Whether the line of `sid` stays hidden: it comes back when Claude uses the browser again, after a moment without
 * using it when it was hidden during a use. */
export function lineHidden(sid: string, using: boolean): boolean {
  const h = hidden.get(sid)
  if (h && !using) h.gap = true
  if (h && using && (!h.using || h.gap)) hidden.delete(sid)
  return hidden.has(sid)
}
