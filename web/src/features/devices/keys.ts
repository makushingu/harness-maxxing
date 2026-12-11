// A key pressed on the live picture of a computer -> what Harness Link plays: typed text, or a key with its modifiers
// ("ctrl+shift+t"). Shift is part of the combination with an other modifier or a named key; alone with a character,
// the character already says it (Shift+a = "A").
export const KEYS: Record<string, string> = {
  Enter: 'enter', Tab: 'tab', Escape: 'escape', Backspace: 'backspace', Delete: 'delete', ArrowUp: 'up', ArrowDown: 'down',
  ArrowLeft: 'left', ArrowRight: 'right', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown', ' ': 'space',
}

type KeyLike = {
  key: string; ctrlKey: boolean; altKey: boolean; metaKey: boolean; shiftKey: boolean
  getModifierState?: (key: 'AltGraph') => boolean
}

/** A character made with AltGr (Ctrl+Alt in the browser on Windows) or Option (Alt on a Mac): @ # € [ ... is text to
 *  type, not a shortcut (a letter or a digit with Alt stays one: Alt+F, Ctrl+Alt+T). */
const altChar = (e: KeyLike) =>
  e.key.length === 1 && e.key !== ' ' && !e.metaKey &&
  (!!e.getModifierState?.('AltGraph') || (e.altKey && !/^[a-z0-9]$/i.test(e.key)))

export function keyInput(e: KeyLike): { a: 'type'; text: string } | { a: 'key'; keys: string } | null {
  const mods = [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.metaKey && 'cmd'].filter(Boolean) as string[]
  if (e.key.length === 1 && (!mods.length || altChar(e))) return { a: 'type', text: e.key }
  const k = KEYS[e.key] || (e.key.length === 1 ? e.key.toLowerCase() : '')
  if (!k) return null
  const shift = e.shiftKey && (e.key.length > 1 || mods.length > 0)
  return { a: 'key', keys: [...mods, shift ? 'shift' : '', k].filter(Boolean).join('+') }
}
