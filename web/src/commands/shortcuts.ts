// Global keyboard shortcuts. Listed in the help dialog (`?`). Pages can add their own with
// useHotkey(); add them to PAGE_SHORTCUTS docs in DESIGN.md.
import * as React from 'react'
import { matchStep } from './hotkeyMatch'

function isEditable(el: EventTarget | null): boolean {
  const e = el as HTMLElement | null
  if (!e) return false
  return e.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(e.tagName) || !!e.closest?.('[role="textbox"], .cm-editor')
}

/**
 * useHotkey('mod+k', handler) — `mod` = ⌘ on Mac, Ctrl elsewhere. Single keys ('?', 'shift+p') are
 * ignored while typing in a field. Sequences: 'g s' (press g then s within 1 s).
 * `repeat: false` for a toggle: a key held down (auto-repeat) runs it once, not on every repeat.
 */
/** Whether the shortcuts of the components below answer. Everywhere true, except in a window of the Windows
 *  layout (features/desktop) that is not the front one: several pages are on screen, one takes the keys. */
export const HotkeyScope = React.createContext<() => boolean>(() => true)

export function useHotkey(combo: string, handler: (e: KeyboardEvent) => void, opts: { enabled?: boolean; allowInInput?: boolean; repeat?: boolean } = {}) {
  const ref = React.useRef(handler)
  ref.current = handler
  const scope = React.useContext(HotkeyScope)
  const active = React.useRef(scope)
  active.current = scope
  const { enabled = true, allowInInput, repeat = true } = opts
  React.useEffect(() => {
    if (!enabled) return
    const steps = combo.toLowerCase().split(' ')
    let idx = 0
    let timer: ReturnType<typeof setTimeout> | undefined
    const match = matchStep
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.isComposing || !active.current()) return
      const hasMod = steps[0].includes('mod+')
      if (!allowInInput && !hasMod && isEditable(e.target)) return
      if (e.repeat && !repeat) {
        if (idx === steps.length - 1 && match(e, steps[idx])) e.preventDefault()   // still the shortcut's key
        return
      }
      if (match(e, steps[idx])) {
        if (idx === steps.length - 1) {
          idx = 0
          clearTimeout(timer)
          e.preventDefault()
          ref.current(e)
        } else {
          idx++
          clearTimeout(timer)
          timer = setTimeout(() => (idx = 0), 1000)
        }
      } else if (idx > 0) {
        idx = 0
      }
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
      clearTimeout(timer)
    }
  }, [combo, enabled, allowInInput, repeat])
}
