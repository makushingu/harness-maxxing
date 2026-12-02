// One menu or small window open at a time: opening one (a ⋯, a right click, a long press, a session's
// options) closes the one already open, whatever opened it, so two never stack on screen.
import * as React from 'react'

let current: { id: object; close: () => void } | null = null

/** Register an open/close pair: when `open` turns true, the menu open elsewhere closes. */
export function useOnlyOneOpen(open: boolean, close: () => void) {
  const id = React.useRef({}).current
  const closeRef = React.useRef(close)
  closeRef.current = close
  React.useEffect(() => {
    if (!open) return
    if (current && current.id !== id) current.close()
    current = { id, close: () => closeRef.current() }
    return () => {
      if (current?.id === id) current = null
    }
  }, [open, id])
}
