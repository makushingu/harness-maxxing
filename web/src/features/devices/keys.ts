// A key pressed on the live picture of a computer -> what Harness Link plays: typed text, or a key with its modifiers
// ("ctrl+shift+t"). Shift is part of the combination with an other modifier or a named key; alone with a character,
// the character already says it (Shift+a = "A").
export const KEYS: Record<string, string> = {
  Enter: 'enter', Tab: 'tab', Escape: 'escape', Backspace: 'backspace', Delete: 'delete', ArrowUp: 'up', ArrowDown: 'down',
  ArrowLeft: 'left', ArrowRight: 'right', Home: 'home', End: 'end', PageUp: 'pageup', PageDown: 'pagedown', ' ': 'space',
  Insert: 'insert', ...Object.fromEntries(Array.from({ length: 12 }, (_, i) => [`F${i + 1}`, `f${i + 1}`])),
}

type KeyLike = {
  key: string; code?: string; ctrlKey: boolean; altKey: boolean; metaKey: boolean; shiftKey: boolean; isComposing?: boolean
  altGraph?: boolean; getModifierState?: (key: 'AltGraph') => boolean
}

// The browser's own platform (lib/utils isMac, kept here so the module has no import): Option composes characters
// there; on Windows and Linux Alt+. Alt+- Alt+[ are real shortcuts (bash, tmux, VS Code).
const IS_MAC = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform || '')

/** A character made with AltGr (the AltGraph state, Ctrl+Alt in the browser on Windows) or Option (Alt without Ctrl,
 *  on a Mac only): @ # € [ ... is text to type, not a shortcut (a letter or a digit with Alt stays one: Alt+F,
 *  Ctrl+Alt+T; elsewhere Alt+. stays the shortcut "alt+."). Off a Mac, Ctrl+Alt without the AltGraph state (left
 *  Ctrl+Alt used as AltGr, a remote desktop) made the character when it is not ASCII (€ £ §) or comes from a
 *  letter or digit key (@ on AZERTY Digit0): Ctrl+Alt+- on its own key stays the shortcut. */
const altChar = (e: KeyLike, mac: boolean) =>
  e.key.length === 1 && e.key !== ' ' && !e.metaKey &&
  (!!e.altGraph || !!e.getModifierState?.('AltGraph') || (mac && e.altKey && !e.ctrlKey && !/^[a-z0-9]$/i.test(e.key)) ||
    (!mac && e.ctrlKey && e.altKey && !/[\p{L}\p{N}]/u.test(e.key) && (e.key > '\x7f' || /^(Key|Digit)/.test(e.code || ''))))

/** `mac`: whether this browser runs on a Mac (a parameter for the tests). */
export function keyInput(e: KeyLike, mac = IS_MAC): { a: 'type'; text: string } | { a: 'key'; keys: string } | null {
  if (e.isComposing) return null // a dead key or an IME is composing: its text comes with composedText()
  const mods = [e.ctrlKey && 'ctrl', e.altKey && 'alt', e.metaKey && 'cmd'].filter(Boolean) as string[]
  if (e.key.length === 1 && (!mods.length || altChar(e, mac))) return { a: 'type', text: e.key }
  const k = KEYS[e.key] || (e.key.length === 1 ? e.key.toLowerCase() : '')
  if (!k) return null
  const shift = e.shiftKey && (e.key.length > 1 || mods.length > 0)
  return { a: 'key', keys: [...mods, shift ? 'shift' : '', k].filter(Boolean).join('+') }
}

/** The text the browser composed in the keyboard field of the picture (a dead key: ^ then e = "ê", an IME), once the
 *  composition is over; null while it goes on or when nothing is left to send. */
export function composedText(value: string, composing: boolean): { a: 'type'; text: string } | null {
  return composing || !value ? null : { a: 'type', text: value }
}
