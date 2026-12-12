// The browser line of a session hidden by its x (SessionBrowser): kept for the session, not for the line, which is
// mounted again on each return to the session and would miss a turn begun while it was away.

/** Sessions whose line the user hid, with whether Claude was using the browser then and the session's turn count. */
const hidden = new Map<string, { using: boolean; turns: number }>()

/** Hide the line of `sid` (its x). Hidden between turns while `using` is still true (the server tidies the profile
 * up to 15 s after the turn): the next turn is a new one, its use of the browser brings the line back. */
export function hideLine(sid: string, using: boolean, turns: number, running: boolean): void {
  hidden.set(sid, { using, turns: using && !running ? turns + 1 : turns })
}

/** Whether the line of `sid` stays hidden: it comes back when Claude uses the browser again, in a later turn when it
 * was hidden during one. Only a running session counts a new turn: the count goes up at the end of the turn while
 * `using` stays true until the server tidies the profile (up to 15 s), which would bring the line back at once. */
export function lineHidden(sid: string, using: boolean, turns: number, running: boolean): boolean {
  const h = hidden.get(sid)
  if (h && using && (!h.using || (running && turns !== h.turns))) hidden.delete(sid)
  return hidden.has(sid)
}
