/** The security that follows the port typed in the account dialog (AccountDialog). A well-known port (993, 465, 587…)
 * sets its own; the security it replaced is kept with that port and given back only while the user types through it
 * ("25" on the way to "2525"). A known port the user stopped on, then corrected (587 -> 58 -> 588), keeps its security. */
export type KeptTls<T extends string> = { tls: T; port: string }

export function portTls<T extends string>(
  v: string,
  tls: T,
  kept: KeptTls<T> | undefined,
  known: Record<string, T>,
): { tls: T; kept: KeptTls<T> | undefined } {
  const n = portNumber(v)
  const port = n === null ? v.trim() : String(n)    // "0465" is the port 465 the form sends
  const k = Object.prototype.hasOwnProperty.call(known, port) ? known[port] : undefined
  // a known port that does not go on from the kept one: the security on screen now is the one given back, not an
  // older one kept from an unrelated port
  if (k) return { tls: k, kept: kept && port.startsWith(kept.port) ? kept : { tls, port } }
  if (kept && port.length > kept.port.length && port.startsWith(kept.port)) return { tls: kept.tls, kept: undefined }
  return { tls, kept: undefined }
}

/** The port a field holds: 1 to 65535 written in digits only, else null (empty, "abc", "0x3e1", "1e3" are refused
 * rather than replaced by a default the chosen security does not match). */
export function portNumber(v: string): number | null {
  const s = v.trim()
  if (!/^\d{1,5}$/.test(s)) return null
  const n = Number(s)
  return n >= 1 && n <= 65535 ? n : null
}
