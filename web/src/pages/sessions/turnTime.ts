/** The time a result line shows: from the message that started the turn to this result, as the user lived it. Claude Code's
 *  own `duration_ms` only counts its last stretch: a turn woken again by a background sub-agent or command ends on a
 *  second result that says "4 s" after 20 min. A message added to the running turn does not restart it. Without the start
 *  of the turn (an older page not loaded), Claude Code's figure. */
export function turnMs(durationMs: number, at: number | null | undefined, turnAt: number | null | undefined): number {
  const own = durationMs > 0 ? durationMs : 0
  if (!at || !turnAt || at <= turnAt) return own
  return Math.max(own, Math.round((at - turnAt) * 1000))
}
