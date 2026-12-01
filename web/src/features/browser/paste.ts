// A paste into the live view goes to the page as typed text, in pieces the server accepts (2000 characters a
// message), cut between characters: never in the middle of an emoji (a surrogate pair). Capped at PASTE_MAX.
export const PASTE_MAX = 100_000

export function pasteChunks(text: string, size = 2000): string[] {
  const out: string[] = []
  let part = ''
  let total = 0
  for (const ch of text) {
    if (total + ch.length > PASTE_MAX) break
    if (part.length + ch.length > size) {
      out.push(part)
      part = ''
    }
    part += ch
    total += ch.length
  }
  if (part) out.push(part)
  return out
}
