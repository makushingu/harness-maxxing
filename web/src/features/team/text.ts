// Pure helpers of the team chat (no imports: tested by Node from server/tests/test_web_logic.py).

const URL_RE = /(https?:\/\/[^\s<>"']+[^\s<>"'.,;:!?)\]])/g

/** `text` split around its web links: even indexes are plain text, odd ones are links. A `)` that
 * closes a `(` opened inside the link (https://en.wikipedia.org/wiki/Foo_(bar)) stays in the link. */
export function linkParts(text: string): string[] {
  const parts = text.split(URL_RE)
  for (let i = 1; i < parts.length; i += 2) {
    const after = parts[i + 1]
    let link = parts[i]
    let n = 0
    while (after[n] === ')' && (link.split('(').length - link.split(')').length) > 0) link += after[n++]
    if (n) { parts[i] = link; parts[i + 1] = after.slice(n) }
  }
  return parts
}

type Clip = { writeText: (s: string) => Promise<void> } | undefined

/** Copy `s` to the clipboard: `ok` once copied, `failed` when the browser refuses (or has no clipboard). */
export function copyText(s: string, ok: () => void, failed: () => void,
  clip: Clip = typeof navigator === 'undefined' ? undefined : navigator.clipboard): Promise<void> {
  if (!clip) { failed(); return Promise.resolve() }
  return clip.writeText(s).then(ok, failed)
}
