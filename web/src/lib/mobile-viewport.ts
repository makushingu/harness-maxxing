// Touch screens: no page zoom, and keep the layout steady around the on-screen keyboard (iOS home-screen apps above all).
// - html[data-kbd] while a field has the focus: the tab bar steps aside and the bottom insets drop to 0
//   (the keyboard covers the home indicator), so nothing floats above the keys.
// - html[data-kbd-open] while the keyboard is really on screen: the visual viewport is more than KBD_MIN px shorter
//   than the tallest it was at this width. A field keeps the focus when the keyboard is put away (Android's back
//   button, iOS's Done): what folds away for typing (the tabs, the place row) comes back with that, not on the blur.
// - --kbd-inset = how much of the layout viewport the keyboard hides at the bottom (iOS does not resize the
//   page for it, Android does and the value stays 0): bottom sheets sit on top of the keyboard instead of under it.
// - --vvh / --vv-top = the visual viewport (height, offset in the layout viewport): the touch shell (.mx-shell,
//   globals.css) and a session's full-screen layer (pages/sessions MobileOverlay) are pinned to it, so their header
//   stays on screen while iOS slides the page up for the keyboard.
// - iOS scrolls the whole document to show a focused field and sometimes leaves it there once the keyboard
//   is gone (also after the app comes back from the background): the fixed bars then float a few pixels up
//   until the next scroll. The document itself never scrolls in this app, so it is put back at 0.
import * as React from 'react'
import { PINCH_ATTR } from './touch-zoom'

const FIELD = 'input:not([type=checkbox],[type=radio],[type=range],[type=button],[type=submit],[type=reset],[type=file],[type=color]), textarea, select'
const isField = (el: Element | null) => el instanceof HTMLElement && (el.matches(FIELD) || el.isContentEditable)
/** A keyboard is 200 px high at least; the address bar of a phone browser that hides or shows moves ~60 px. */
const KBD_MIN = 150

/** iOS Safari ignores `user-scalable=no` in a browser tab: its pinch is cancelled here (gesture events, and any
 *  move with two fingers). Android follows the viewport and `touch-action`. A surface marked `data-pinch` (image,
 *  diagram, text: lib/touch-zoom.ts) zooms its own content with two fingers and cancels those moves itself; the
 *  gesture events stay cancelled everywhere, the touch events still reach it. */
function useNoPinchZoom() {
  React.useEffect(() => {
    if (!window.matchMedia('(pointer: coarse)').matches) return
    const stop = (e: Event) => e.preventDefault()
    const twoFingers = (e: TouchEvent) => {
      if (e.touches.length < 2 || e.defaultPrevented) return
      if (e.target instanceof Element && e.target.closest(`[${PINCH_ATTR}]`)) return
      e.preventDefault()
    }
    const opts = { passive: false } as const
    document.addEventListener('gesturestart', stop, opts)
    document.addEventListener('gesturechange', stop, opts)
    document.addEventListener('touchmove', twoFingers, opts)
    return () => {
      document.removeEventListener('gesturestart', stop)
      document.removeEventListener('gesturechange', stop)
      document.removeEventListener('touchmove', twoFingers)
    }
  }, [])
}

/** The page itself never scrolls here, but iOS still drags the whole document (and bounces it) when a finger moves on
 *  something that does not scroll: the tab bar, a header, an empty area. Such a move is cancelled when nothing under
 *  the finger can scroll along its axis; a list, a chat, a text field, a pinch surface or a two-finger move keep
 *  theirs (the gestures coded in JS - swipes, drawers, drags - still get every touch event). */
function useNoPageDrag() {
  React.useEffect(() => {
    if (!window.matchMedia('(pointer: coarse)').matches) return
    let x = 0
    let y = 0
    let axis: 'x' | 'y' | null = null
    let free = false // this touch started on something that scrolls (or edits) along the axis: leave it alone
    const scrolls = (el: Element, a: 'x' | 'y') => {
      const st = getComputedStyle(el)
      const o = a === 'y' ? st.overflowY : st.overflowX
      if (o !== 'auto' && o !== 'scroll') return false
      return a === 'y' ? el.scrollHeight > el.clientHeight + 1 : el.scrollWidth > el.clientWidth + 1
    }
    const canMove = (start: EventTarget | null, a: 'x' | 'y') => {
      for (let el = start instanceof Element ? start : null; el && el !== document.body; el = el.parentElement) {
        if (isField(el) || el.matches(`input, [${PINCH_ATTR}]`)) return true
        if (scrolls(el, a)) return true
      }
      return false
    }
    const onStart = (e: TouchEvent) => {
      const t = e.touches[0]
      x = t.clientX
      y = t.clientY
      axis = null
      free = false
    }
    const onMove = (e: TouchEvent) => {
      if (e.touches.length !== 1 || !e.cancelable) return
      if (!axis) {
        const t = e.touches[0]
        const dx = Math.abs(t.clientX - x)
        const dy = Math.abs(t.clientY - y)
        if (dx < 3 && dy < 3) return
        axis = dx > dy ? 'x' : 'y'
        free = canMove(e.target, axis)
      }
      if (!free) e.preventDefault()
    }
    const opts = { passive: false } as const
    document.addEventListener('touchstart', onStart, { passive: true })
    document.addEventListener('touchmove', onMove, opts)
    return () => {
      document.removeEventListener('touchstart', onStart)
      document.removeEventListener('touchmove', onMove)
    }
  }, [])
}

export function useMobileViewport() {
  useNoPinchZoom()
  useNoPageDrag()
  React.useEffect(() => {
    if (!window.matchMedia('(pointer: coarse)').matches) return
    const root = document.documentElement
    const vv = window.visualViewport
    let frame = 0
    let timer = 0
    let full = 0 // the tallest visual viewport seen at this width (no keyboard)
    let width = 0
    const markOpen = () => {
      const open = root.hasAttribute('data-kbd') && !!vv && full - vv.height > KBD_MIN
      if (open !== root.hasAttribute('data-kbd-open')) root.toggleAttribute('data-kbd-open', open)
    }
    const settle = () => {
      if (!root.hasAttribute('data-kbd') && (window.scrollY || window.scrollX)) window.scrollTo(0, 0)
    }
    const set: Record<string, string> = {}
    const put = (k: string, v: string) => {
      if (set[k] === v) return
      set[k] = v
      root.style.setProperty(k, v)
    }
    const measure = () => {
      frame = 0
      if (!vv) return
      const inset = Math.max(0, Math.round(window.innerHeight - vv.height - vv.offsetTop))
      // only what changed: a custom property of the root restyles the whole page, and the visual viewport fires on
      // every move of the address bar or the keyboard
      put('--kbd-inset', `${inset}px`)
      put('--vvh', `${Math.round(vv.height)}px`)
      put('--vv-top', `${Math.round(vv.offsetTop)}px`)
      if (window.innerWidth !== width) {
        width = window.innerWidth // turned: another tallest height
        full = vv.height
      }
      full = Math.max(full, vv.height)
      markOpen()
      if (inset < 40) settle()
    }
    const onViewport = () => {
      if (!frame) frame = requestAnimationFrame(measure)
    }
    const onFocusIn = (e: FocusEvent) => {
      if (!isField(e.target as Element)) return
      window.clearTimeout(timer)
      root.setAttribute('data-kbd', '')
      markOpen()
    }
    const onFocusOut = () => {
      // The focus may jump straight to the next field: decide once it has landed.
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (isField(document.activeElement)) return
        root.removeAttribute('data-kbd')
        markOpen()
        settle()
      }, 120)
    }
    const onVisible = () => {
      if (document.visibilityState === 'visible') {
        onViewport()
        settle()
      }
    }
    measure()
    vv?.addEventListener('resize', onViewport)
    vv?.addEventListener('scroll', onViewport)
    document.addEventListener('focusin', onFocusIn)
    document.addEventListener('focusout', onFocusOut)
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('pageshow', onVisible)
    window.addEventListener('orientationchange', onViewport)
    return () => {
      cancelAnimationFrame(frame)
      window.clearTimeout(timer)
      vv?.removeEventListener('resize', onViewport)
      vv?.removeEventListener('scroll', onViewport)
      document.removeEventListener('focusin', onFocusIn)
      document.removeEventListener('focusout', onFocusOut)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('pageshow', onVisible)
      window.removeEventListener('orientationchange', onViewport)
      root.removeAttribute('data-kbd')
      root.removeAttribute('data-kbd-open')
    }
  }, [])
}
