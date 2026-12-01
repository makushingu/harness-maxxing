// Fingers on the live picture of the Harness Browser (phones, tablets). The mouse keeps the picture's own handlers.
// - a tap = a click where the finger was; a tap on a text field of the page also opens the phone's keyboard: the
//   server lists the visible fields ({"t":"fields"}, browser/live_fields.py) and, when the tap lands in one, a hidden
//   field of this view is focused in that same tap (a phone opens its keyboard only then) and what is typed in it
//   goes to the page (text, Backspace, Enter); then the page scrolls that field into view ({"t":"reveal"}).
// - one finger dragging = the page scrolls (wheel events), with a fling when the finger leaves moving;
// - two fingers = pinch zoom of the picture (and move it); one finger on a zoomed picture moves it, and scrolls the
//   page once the picture's edge is reached.
// The zoom uses the CSS `scale` / `translate` properties of the <img>, so its `transform` (the wheel's preview) is
// untouched, and getBoundingClientRect() still gives the shown box: the click lands where the finger was.
import * as React from 'react'
import './live-touch.css'

type Pt = { x: number; y: number }
type Kind = 'text' | 'password' | 'email' | 'numeric'
type Field = [number, number, number, number, Kind]
type Send = (d: Record<string, unknown>) => void

function byId(list: TouchList, id: number): Touch | undefined {
  for (let i = 0; i < list.length; i++) if (list[i].identifier === id) return list[i]
  return undefined
}

const ZOOM_MAX = 4
const SLOP = 8
const LONG_MS = 600

export function useLiveTouch(pane: React.RefObject<HTMLElement | null>, img: React.RefObject<HTMLImageElement | null>, send: Send, enabled: boolean) {
  const proxy = React.useRef<HTMLInputElement | null>(null)
  const sendRef = React.useRef(send)
  sendRef.current = send
  const on = React.useRef(enabled)
  on.current = enabled
  const fields = React.useRef<{ at: number; list: Field[] }>({ at: 0, list: [] })
  const moved = React.useRef(0) // last time the page scrolled from here: the fields' boxes are older than that
  const typed = React.useRef('')
  const [kind, setKind] = React.useState<Kind>('text')
  const [zoomed, setZoomed] = React.useState(false)
  const view = React.useRef({ s: 1, tx: 0, ty: 0 })

  const ask = React.useCallback(() => {
    if (on.current) sendRef.current({ t: 'fields' })
  }, [])
  const onMessage = React.useCallback((d: { t?: string; rects?: unknown }) => {
    if (d.t !== 'fields' || !Array.isArray(d.rects)) return
    fields.current = { at: Date.now(), list: d.rects as Field[] }
  }, [])

  // the fields' boxes, kept fresh while the person can tap (the page also moves by itself)
  React.useEffect(() => {
    if (!enabled) return
    ask()
    const id = setInterval(ask, 1500)
    return () => clearInterval(id)
  }, [enabled, ask])

  const paint = () => {
    const el = img.current
    if (!el) return
    const { s, tx, ty } = view.current
    const z = s > 1.001
    el.style.transformOrigin = z ? '0 0' : ''
    el.style.scale = z ? String(s) : ''
    el.style.translate = z ? `${tx}px ${ty}px` : ''
    setZoomed(z)
  }
  /** keep the zoomed picture over the pane; returns what could not be moved (px) */
  const clamp = () => {
    const b = pane.current
    const el = img.current
    const v = view.current
    if (!b || !el || v.s <= 1.001) {
      view.current = { s: 1, tx: 0, ty: 0 }
      return { x: 0, y: 0 }
    }
    const axis = (t: number, off: number, size: number, room: number) => {
      const w = size * v.s
      if (w <= room) return (room - w) / 2 - off
      return Math.min(-off, Math.max(room - w - off, t))
    }
    const tx = axis(v.tx, el.offsetLeft, el.offsetWidth, b.clientWidth)
    const ty = axis(v.ty, el.offsetTop, el.offsetHeight, b.clientHeight)
    const rest = { x: v.tx - tx, y: v.ty - ty }
    view.current = { s: v.s, tx, ty }
    return rest
  }
  const fit = React.useCallback(() => {
    view.current = { s: 1, tx: 0, ty: 0 }
    paint()
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  React.useEffect(() => {
    const b = pane.current
    if (!b) return
    let one: { id: number; x0: number; y0: number; x: number; y: number; t0: number; moved: boolean; samples: { x: number; y: number; t: number }[] } | null = null
    let pinch: { d0: number; s0: number; u: Pt } | null = null
    let multi = false
    let acc = { dx: 0, dy: 0, x: 0.5, y: 0.5 }
    let frame = 0
    let fling = 0
    let asked: ReturnType<typeof setTimeout> | undefined

    const rect = () => img.current?.getBoundingClientRect()
    /** a finger put down on the picture: on the <img> itself, or on something laid over it that is not a control
     *  (listened to in the capture phase, so nothing inside the view can keep the touch from us) */
    const onPicture = (e: TouchEvent) => {
      const el = img.current
      const t = e.touches[0]
      if (!el || !t) return false
      if (e.target === el) return true
      if (!(e.target instanceof Element) || e.target.closest('button, a, input, textarea, select, [role=button], [data-testid=browser-dialog], [data-testid=browser-ntp]')) return false
      const r = el.getBoundingClientRect()
      return t.clientX >= r.left && t.clientX <= r.right && t.clientY >= r.top && t.clientY <= r.bottom
    }
    const norm = (p: Pt) => {
      const r = rect()
      return r && r.width && r.height ? { x: (p.x - r.left) / r.width, y: (p.y - r.top) / r.height } : null
    }
    const flush = () => {
      frame = 0
      if (!acc.dx && !acc.dy) return
      sendRef.current({ t: 'wheel', x: acc.x, y: acc.y, dx: Math.round(acc.dx), dy: Math.round(acc.dy) })
      acc.dx = acc.dy = 0
      moved.current = Date.now()
      clearTimeout(asked)
      asked = setTimeout(ask, 300)
    }
    /** the finger moved the page by (dx, dy) screen px: scroll it the other way, in page px */
    const scroll = (dx: number, dy: number, at: Pt) => {
      const r = rect()
      if (!r || !r.width) return
      const k = (b.clientWidth || r.width) / r.width // the page is laid out at the pane's size
      const q = norm(at)
      if (q) acc = { ...acc, x: Math.min(1, Math.max(0, q.x)), y: Math.min(1, Math.max(0, q.y)) }
      acc.dx -= dx * k
      acc.dy -= dy * k
      if (!frame) frame = requestAnimationFrame(flush)
    }
    const local = (p: Pt) => {
      const r = b.getBoundingClientRect()
      return { x: p.x - r.left, y: p.y - r.top }
    }
    const stopFling = () => {
      cancelAnimationFrame(fling)
      fling = 0
    }
    const two = (t: TouchList) => {
      const [a, c] = [t[0], t[1]]
      return { d: Math.hypot(a.clientX - c.clientX, a.clientY - c.clientY) || 1, mid: { x: (a.clientX + c.clientX) / 2, y: (a.clientY + c.clientY) / 2 } }
    }

    const onStart = (e: TouchEvent) => {
      if (!on.current || !onPicture(e)) return
      e.preventDefault()
      stopFling()
      if (e.touches.length === 1) {
        multi = false
        const t = e.touches[0]
        one = { id: t.identifier, x0: t.clientX, y0: t.clientY, x: t.clientX, y: t.clientY, t0: Date.now(), moved: false, samples: [{ x: t.clientX, y: t.clientY, t: Date.now() }] }
      } else if (e.touches.length === 2) {
        multi = true
        one = null
        const el = img.current
        if (!el) return
        const { d, mid } = two(e.touches)
        const q = local(mid)
        const v = view.current
        pinch = { d0: d, s0: v.s, u: { x: (q.x - el.offsetLeft - v.tx) / v.s, y: (q.y - el.offsetTop - v.ty) / v.s } }
      }
    }
    const onMove = (e: TouchEvent) => {
      if (!one && !pinch) return
      e.preventDefault()
      if (pinch && e.touches.length >= 2) {
        const el = img.current
        if (!el) return
        const { d, mid } = two(e.touches)
        const q = local(mid)
        const s = Math.max(1, Math.min(ZOOM_MAX, (pinch.s0 * d) / pinch.d0))
        view.current = { s, tx: q.x - el.offsetLeft - s * pinch.u.x, ty: q.y - el.offsetTop - s * pinch.u.y }
        clamp()
        paint()
        return
      }
      const t = one && byId(e.touches, one.id)
      if (!one || !t) return
      const dx = t.clientX - one.x
      const dy = t.clientY - one.y
      if (!one.moved && Math.hypot(t.clientX - one.x0, t.clientY - one.y0) < SLOP) return
      one.moved = true
      one.x = t.clientX
      one.y = t.clientY
      one.samples.push({ x: t.clientX, y: t.clientY, t: Date.now() })
      if (one.samples.length > 6) one.samples.shift()
      if (view.current.s > 1.001) {
        // a zoomed picture moves first; what is left past its edge scrolls the page
        view.current = { ...view.current, tx: view.current.tx + dx, ty: view.current.ty + dy }
        const rest = clamp()
        paint()
        if (rest.x || rest.y) scroll(rest.x, rest.y, { x: t.clientX, y: t.clientY })
      } else scroll(dx, dy, { x: t.clientX, y: t.clientY })
    }
    const onEnd = (e: TouchEvent) => {
      if (!one && !pinch) return
      e.preventDefault()
      if (pinch) {
        if (e.touches.length < 2) pinch = null
        return
      }
      if (e.touches.length || !one) return
      const g = one
      one = null
      if (multi) return
      if (g.moved) {
        // the finger left moving: the page goes on and slows down (not on a zoomed picture)
        const s = g.samples
        const a = s[0]
        const z = s[s.length - 1]
        const dt = Math.max(1, z.t - a.t)
        let vx = (z.x - a.x) / dt
        let vy = (z.y - a.y) / dt
        if (view.current.s > 1.001 || Date.now() - z.t > 80 || Math.hypot(vx, vy) < 0.3) return
        let last = performance.now()
        const step = (now: number) => {
          const ms = Math.min(40, now - last)
          last = now
          scroll(vx * ms, vy * ms, { x: z.x, y: z.y })
          vx *= Math.pow(0.95, ms / 16)
          vy *= Math.pow(0.95, ms / 16)
          fling = Math.hypot(vx, vy) > 0.05 ? requestAnimationFrame(step) : 0
        }
        fling = requestAnimationFrame(step)
        return
      }
      const p = norm({ x: g.x0, y: g.y0 })
      if (!p || p.x < 0 || p.y < 0 || p.x > 1 || p.y > 1) return
      const long = Date.now() - g.t0 >= LONG_MS
      const button = long ? 'right' : 'left'
      const s = sendRef.current
      s({ t: 'mouse', type: 'move', x: p.x, y: p.y })
      s({ t: 'mouse', type: 'down', x: p.x, y: p.y, button, clicks: 1 })
      s({ t: 'mouse', type: 'up', x: p.x, y: p.y, button, clicks: 1 })
      // a text field under the finger (boxes newer than the last scroll): the keyboard opens, now
      const f = fields.current
      const hit = !long && f.at > moved.current ? f.list.find(([x, y, w, h]) => p.x >= x && p.x <= x + w && p.y >= y && p.y <= y + h) : undefined
      const el = proxy.current
      if (hit && el) {
        typed.current = ''
        el.value = ''
        el.type = hit[4] === 'password' ? 'password' : hit[4] === 'email' ? 'email' : 'text'
        setKind(hit[4])
        el.focus({ preventScroll: true })
        // the keyboard made the view shorter (and the page with it): bring the field back into sight
        setTimeout(() => sendRef.current({ t: 'reveal' }), 900)
      } else if (el && document.activeElement === el) el.blur()
      clearTimeout(asked)
      asked = setTimeout(ask, 400)
    }
    const opts = { passive: false, capture: true } as const
    b.addEventListener('touchstart', onStart, opts)
    b.addEventListener('touchmove', onMove, opts)
    b.addEventListener('touchend', onEnd, opts)
    b.addEventListener('touchcancel', onEnd, opts)
    // a new size of the view: the picture is laid out again, back to fit
    const ro = new ResizeObserver(() => fit())
    ro.observe(b)
    return () => {
      stopFling()
      cancelAnimationFrame(frame)
      clearTimeout(asked)
      ro.disconnect()
      b.removeEventListener('touchstart', onStart, true)
      b.removeEventListener('touchmove', onMove, true)
      b.removeEventListener('touchend', onEnd, true)
      b.removeEventListener('touchcancel', onEnd, true)
    }
  }, [pane, img, ask, fit]) // eslint-disable-line react-hooks/exhaustive-deps

  /** what was typed in the hidden field since last time: Backspaces for what changed, then the new text */
  const onInput = (e: React.FormEvent<HTMLInputElement>) => {
    const v = e.currentTarget.value
    const was = typed.current
    let i = 0
    while (i < v.length && i < was.length && v[i] === was[i]) i++
    const s = sendRef.current
    for (let n = was.length - i; n > 0; n--) {
      s({ t: 'key', type: 'down', key: 'Backspace', code: 'Backspace', keyCode: 8 })
      s({ t: 'key', type: 'up', key: 'Backspace', code: 'Backspace', keyCode: 8 })
    }
    if (v.length > i) s({ t: 'text', text: v.slice(i) })
    typed.current = v
  }
  const key = (k: 'Enter' | 'Backspace' | 'Tab') => {
    const code = { Enter: 13, Backspace: 8, Tab: 9 }[k]
    sendRef.current({ t: 'key', type: 'down', key: k, code: k, keyCode: code, ...(k === 'Enter' ? { text: '\r' } : {}) })
    sendRef.current({ t: 'key', type: 'up', key: k, code: k, keyCode: code })
  }
  const onKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    e.stopPropagation() // the pane's own keyboard handler would send it a second time
    if (e.key === 'Enter') {
      e.preventDefault()
      key('Enter')
      typed.current = ''
      e.currentTarget.value = ''
      setTimeout(ask, 400)
    } else if (e.key === 'Backspace' && !e.currentTarget.value) key('Backspace')
    else if (e.key === 'Tab') {
      e.preventDefault()
      key('Tab')
    }
  }
  const stop = (e: React.SyntheticEvent) => e.stopPropagation()
  const proxyProps = {
    ref: proxy,
    'aria-hidden': true,
    tabIndex: -1,
    // set at once in the tap too (the keyboard opens for the type the field has then); React would drop it if absent
    type: kind === 'password' ? 'password' : kind === 'email' ? 'email' : 'text',
    autoComplete: kind === 'password' ? 'current-password' : kind === 'email' ? 'username' : 'off',
    autoCorrect: 'off',
    autoCapitalize: 'off',
    spellCheck: false,
    inputMode: kind === 'numeric' ? ('numeric' as const) : undefined,
    enterKeyHint: 'go' as const,
    onInput,
    onKeyDown,
    onKeyUp: stop,
    onPaste: stop,
    'data-testid': 'browser-touch-keys',
    // invisible, at the top of the view (the phone does not scroll anything to show it), 16 px (no zoom on focus)
    className: 'pointer-events-none absolute top-0 left-0 h-8 w-8 border-0 bg-transparent p-0 text-[16px] text-transparent caret-transparent opacity-0 outline-none',
  }
  return { proxyProps, onMessage, zoomed, fit }
}
