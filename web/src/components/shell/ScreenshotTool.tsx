// The Screenshot tool (Settings -> Features -> Screenshot, an entry of the Help menu): the element under the pointer is
// outlined (the wheel or Up / Down takes the bigger / smaller one around it) and a click downloads it as a PNG. "Whole
// screen" takes what is on screen; "Whole session" the whole conversation of the session pointed at last (else the
// first one), its earlier messages loaded first, cut into several images when it is too tall for one canvas.
// Everything happens in the browser (modern-screenshot, loaded on the first capture): nothing is sent to the server.
// Presentation mode on: extension pages (`data-capture-private`) are left out, as in Feedback.
import * as React from 'react'
import { createPortal } from 'react-dom'
import { useT } from '@/i18n'
import { Button, Spinner, toast } from '@/components/ui'
import { useUI } from '@/stores/ui'
import { inIosApp } from '@/features/files/download'
import { useScreenshotTool } from './dialog-stores'

type Box = { x: number; y: number; w: number; h: number }

const sleep = (ms: number) => new Promise<void>((ok) => window.setTimeout(ok, ms))
const finePointer = () => window.matchMedia?.('(pointer: fine)').matches ?? true
const SAFARI = /^((?!chrome|android).)*safari/i.test(navigator.userAgent)
const dpr = () => Math.min(window.devicePixelRatio || 1, 2)
/** Tallest canvas side and area every browser draws (Safari: 16 384 px, about 16.7 M pixels on iOS). */
const MAX_SIDE = 16000
const MAX_AREA = 16_000_000

/** The element worth taking at a point: past the tool's own layer, an icon or a word grows to what holds it. */
function baseAt(x: number, y: number, layer: HTMLElement | null): Element | null {
  let el = document.elementsFromPoint(x, y).find((n) => !layer?.contains(n) && getComputedStyle(n).opacity !== '0') ?? null
  if (el && el.closest('svg')) el = el.closest('svg')!.parentElement
  while (el && el !== document.body) {
    const r = el.getBoundingClientRect()
    if (r.width >= 48 && r.height >= 28) break
    el = el.parentElement
  }
  return el && el !== document.body && el !== document.documentElement ? el : null
}

/** The element and the ones around it that look different (an ancestor of the same size would outline the same box). */
function chainOf(el: Element): Element[] {
  const out: Element[] = []
  let prev: DOMRect | null = null
  for (let n: Element | null = el; n && n !== document.body && n !== document.documentElement; n = n.parentElement) {
    const r = n.getBoundingClientRect()
    if (!prev || Math.abs(r.width - prev.width) > 2 || Math.abs(r.height - prev.height) > 2 || Math.abs(r.x - prev.x) > 2 || Math.abs(r.y - prev.y) > 2) out.push(n)
    prev = r
  }
  return out
}

const boxOf = (el: Element): Box | null => {
  const r = el.getBoundingClientRect()
  const x = Math.max(0, r.left), y = Math.max(0, r.top)
  const w = Math.min(innerWidth, r.right) - x, h = Math.min(innerHeight, r.bottom) - y
  return w >= 4 && h >= 4 ? { x, y, w, h } : null
}

/** Left out of a capture: the tool's own layer, the toasts ("Screenshot downloaded" of the previous one), a tooltip (the
 *  Help button's, focused again when its menu closes), the extension pages in presentation mode, what is not displayed
 *  (`display: contents` has no box but its children show), and the inside of what lies wholly out of `clip` (it keeps
 *  its size: its computed height is copied, so nothing moves). On a session page those last two are most of the nodes,
 *  and each one cloned costs its whole computed style: a whole screen went from 16 s to 3 s. */
function keep(clip: DOMRect) {
  const cut = new WeakSet<Element>()
  return (n: Node) => {
    if (n.parentElement && cut.has(n.parentElement)) return false
    if (!(n instanceof Element)) return true
    if (n.hasAttribute('data-capture-skip') || n.hasAttribute('data-sonner-toaster') || (n.hasAttribute('data-radix-popper-content-wrapper') && n.querySelector('[role=tooltip]')) || (useUI.getState().presentation && n.hasAttribute('data-capture-private'))) return false
    if (!n.checkVisibility()) return getComputedStyle(n).display === 'contents'
    const r = n.getBoundingClientRect()
    if ((r.width || r.height) && (r.bottom < clip.top || r.top > clip.bottom || r.right < clip.left || r.left > clip.right)) cut.add(n)
    return true
  }
}

/** The first background that is not transparent, from `el` up (a capture of a transparent element would have none). */
function bgOf(el: Element | null): string {
  for (; el; el = el.parentElement) {
    const c = getComputedStyle(el).backgroundColor
    if (c && c !== 'transparent' && !/^rgba\(.*,\s*0\)$/.test(c)) return c
  }
  return '#fff'
}

/** `node` drawn at its size (w x h CSS px; the viewport for the body), as PNGs: one, or slices when it is taller than a
 *  canvas can be. The page is cloned once; each slice is the same SVG with another viewBox. */
async function render(node: Element, w: number, h: number): Promise<Blob[]> {
  const { domToForeignObjectSvg } = await import('modern-screenshot')
  // the menu that opened the tool is still fading out: its end first (a spinner never ends: 400 ms at most)
  await Promise.race([Promise.allSettled(document.getAnimations().map((a) => a.finished)), sleep(400)])
  const bg = bgOf(node)
  const svg = await domToForeignObjectSvg(node, { width: w, height: h, backgroundColor: bg, filter: keep(node === document.body ? new DOMRect(0, 0, innerWidth, innerHeight) : node.getBoundingClientRect()), features: { restoreScrollPosition: true } })
  const fo = svg.querySelector('foreignObject')!
  fo.setAttribute('width', String(w))
  fo.setAttribute('height', String(h))     // was 100 %: of the slice's viewBox, not of the whole
  const s = Math.min(dpr(), MAX_SIDE / w)
  const part = Math.max(400, Math.floor(Math.min(MAX_SIDE / s, MAX_AREA / (w * s * s))))
  const out: Blob[] = []
  for (let top = 0; top < h; top += part) {
    const ph = Math.min(part, h - top)
    svg.setAttribute('height', String(ph))
    svg.setAttribute('viewBox', `0 ${top} ${w} ${ph}`)
    const img = new Image()
    img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(new XMLSerializer().serializeToString(svg))}`
    await img.decode()
    const c = document.createElement('canvas')
    c.width = Math.round(w * s)
    c.height = Math.round(ph * s)
    const g = c.getContext('2d')!
    // Safari decodes the images inside an SVG late: drawn again a moment later (each draw rasterizes the whole page)
    for (const wait of SAFARI ? [0, 100] : [0]) {
      await sleep(wait)
      g.fillStyle = bg
      g.fillRect(0, 0, c.width, c.height)
      g.drawImage(img, 0, 0, c.width, c.height)
    }
    out.push(await new Promise<Blob>((ok, fail) => c.toBlob((b) => (b ? ok(b) : fail(new Error('capture failed'))), 'image/png')))
  }
  return out
}

/** The whole conversation of a thread (`[data-thread]`): its "Show earlier" row (Thread.tsx) is pressed until there is
 *  none (local pages, then the server's), then its content is drawn. `partial`: the start could not be loaded
 *  (the history is in error, or still has earlier messages after 2 minutes): what is shown is drawn anyway. */
async function shootThread(thread: Element, loaded: () => void, partial: () => void): Promise<Blob[]> {
  const until = Date.now() + 120_000
  let gone = 0
  while (gone < 3 && Date.now() < until) {
    const btn = thread.querySelector<HTMLButtonElement>('[data-capture-earlier] button')
    // no button counts only once the history is loaded (it is absent too while it loads or after an error)
    gone = btn || thread.getAttribute('data-status') !== 'ready' ? 0 : gone + 1
    if (btn && !btn.disabled) btn.click()
    if (thread.getAttribute('data-status') === 'error') break
    await new Promise(requestAnimationFrame)
  }
  if (gone < 3) partial()
  loaded()
  const content = thread.firstElementChild!
  return render(content, content.scrollWidth, content.scrollHeight)
}

const stamp = () => {
  const d = new Date(), p = (n: number) => String(n).padStart(2, '0')
  return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`
}

function save(file: File) {
  const url = URL.createObjectURL(file)
  const a = document.createElement('a')
  a.href = url
  a.download = file.name
  document.body.appendChild(a)
  a.click()
  a.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export function ScreenshotTool() {
  const t = useT()
  const close = () => useScreenshotTool.getState().setOpen(false)
  const layer = React.useRef<HTMLDivElement>(null)
  const [chain, setChain] = React.useState<Element[]>([])
  const [depth, setDepth] = React.useState(0)
  const [busy, setBusy] = React.useState<null | 'shot' | 'loading'>(null)
  const [hasThread] = React.useState(() => !!document.querySelector('[data-thread]'))
  const lastThread = React.useRef<Element | null>(null)
  const last = React.useRef<{ x: number; y: number } | null>(null)
  const target = chain[Math.min(depth, chain.length - 1)]
  const box = React.useMemo(() => (target ? boxOf(target) : null), [target])

  const run = async (job: () => Promise<Blob[]>, base: string, partial?: { current: boolean }) => {
    if (busy) return
    setBusy('shot')
    try {
      const blobs = await job()
      if (partial?.current) toast.info(t('shot.partial'))
      const names = blobs.map((_, i) => (blobs.length > 1 ? `${base}-${i + 1}.png` : `${base}.png`))
      const files = blobs.map((b, i) => new File([b], names[i], { type: 'image/png' }))
      close()
      // iPhone / iPad home-screen app: a download link does nothing there, the images go to the share sheet
      if (inIosApp() && navigator.canShare?.({ files })) return toast.action(t('shot.ready'), names[0], { label: t('shot.save'), onClick: () => void navigator.share({ files }).catch(() => {}) }, 30_000)
      files.forEach(save)
      toast.success(blobs.length > 1 ? t('shot.doneParts', { count: blobs.length }) : t('shot.done'))
    } catch (e) {
      setBusy(null)
      toast.error(t('shot.failed'), e instanceof Error ? e.message : undefined)
    }
  }

  const takeElement = (el: Element | undefined) => {
    // a live session re-renders its rows: the element picked may have been replaced since, the one now at that spot
    if (el && !el.isConnected && last.current) {
      const now = baseAt(last.current.x, last.current.y, layer.current)
      el = now ? chainOf(now)[depth] ?? now : undefined
    }
    const r = el?.getBoundingClientRect()
    if (el && r && r.width >= 4 && r.height >= 4) void run(() => render(el, Math.ceil(r.width), Math.ceil(r.height)), `harness-${stamp()}`)
  }
  const takeScreen = () => void run(() => render(document.body, innerWidth, innerHeight), `harness-${stamp()}`)
  const takeSession = () => {
    // the thread last pointed at, else the first one shown (in tabs mode the other sessions stay mounted, hidden)
    const shown = [...document.querySelectorAll('[data-thread]')].find((el) => !el.closest('.mx-tab-off') && el.getClientRects().length > 0)
    const th = lastThread.current?.isConnected ? lastThread.current : shown
    const partial = { current: false }
    if (th)
      void run(
        () => {
          setBusy('loading')
          return shootThread(th, () => setBusy('shot'), () => (partial.current = true))
        },
        `harness-session-${(th.getAttribute('data-sid') || 'x').slice(0, 8)}-${stamp()}`,
        partial,
      )
  }

  const pointAt = (x: number, y: number) => {
    last.current = { x, y }
    const base = baseAt(x, y, layer.current)
    const th = base?.closest('[data-thread]')
    if (th) lastThread.current = th
    if (base === chain[0]) return
    setChain(base ? chainOf(base) : [])
    setDepth(0)
  }

  // Every element answers elementsFromPoint while the tool is open, even under an open dialog (Radix sets
  // `pointer-events: none` on the body) or with its own `pointer-events: none`: the layer above takes the clicks.
  React.useEffect(() => {
    const st = document.createElement('style')
    st.textContent = 'body *:not([data-capture-skip]):not([data-capture-skip] *) { pointer-events: auto !important }'
    document.head.appendChild(st)
    return () => st.remove()
  }, [])

  // keys and the wheel (not passive: the page under the layer must not scroll)
  React.useEffect(() => {
    const key = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); if (!busy) close() }
      else if (e.key === 'ArrowUp') { e.preventDefault(); setDepth((d) => Math.min(d + 1, chain.length - 1)) }
      else if (e.key === 'ArrowDown') { e.preventDefault(); setDepth((d) => Math.max(d - 1, 0)) }
      // Enter on a button of the tool (Cancel, Whole screen...) presses that button, it does not take the target
      else if (e.key === 'Enter' && target && !(e.target instanceof Element && e.target.closest('button, a, input, select, textarea'))) { e.preventDefault(); takeElement(target) }
    }
    const wheel = (e: WheelEvent) => {
      e.preventDefault()
      if (Math.abs(e.deltaY) < 4) return
      setDepth((d) => (e.deltaY < 0 ? Math.min(d + 1, chain.length - 1) : Math.max(d - 1, 0)))
    }
    const el = layer.current
    window.addEventListener('keydown', key, true)
    el?.addEventListener('wheel', wheel, { passive: false })
    return () => {
      window.removeEventListener('keydown', key, true)
      el?.removeEventListener('wheel', wheel)
    }
  })

  const fine = finePointer()
  return createPortal(
    <div
      ref={layer}
      data-capture-skip
      data-testid="screenshot-tool"
      className={busy ? 'fixed inset-0 cursor-progress' : 'fixed inset-0 cursor-crosshair touch-none select-none'}
      style={{ zIndex: 2147483000, pointerEvents: 'auto' }}
      onContextMenu={(e) => { e.preventDefault(); if (!busy) close() }}
      onPointerMove={(e) => { if (!busy && e.pointerType !== 'touch') pointAt(e.clientX, e.clientY) }}
      onPointerDown={(e) => { if (!busy && e.button === 0 && e.target === e.currentTarget && e.pointerType === 'touch') pointAt(e.clientX, e.clientY) }}
      onClick={(e) => {
        if (busy || e.target !== e.currentTarget || !fine) return
        takeElement(target)
      }}
    >
      {box && !busy && (
        <div
          className="pointer-events-none absolute rounded-sm border-2 border-primary bg-primary/10 transition-[left,top,width,height] duration-75"
          style={{ left: box.x, top: box.y, width: box.w, height: box.h }}
        >
          <span className="absolute -top-6 left-0 rounded bg-primary px-1.5 py-0.5 text-[11px] font-medium whitespace-nowrap text-primary-foreground tabular-nums">
            {Math.round(box.w)} × {Math.round(box.h)}
          </span>
        </div>
      )}
      <div className="pointer-events-none absolute inset-x-0 flex justify-center px-4" style={{ top: 'max(1rem, env(safe-area-inset-top))' }}>
        <div
          className="pointer-events-auto flex flex-wrap items-center justify-center gap-x-3 gap-y-2 rounded-2xl bg-popover px-4 py-2 text-center text-sm text-popover-foreground shadow-lg"
          onPointerMove={(e) => e.stopPropagation()}
          onClick={(e) => e.stopPropagation()}
        >
          {busy ? (
            <span className="flex items-center gap-2" data-testid="screenshot-busy">
              <Spinner className="size-4" /> {busy === 'loading' ? t('shot.loading') : t('shot.working')}
            </span>
          ) : (
            <>
              <span>{t(fine ? 'shot.hint' : 'shot.hintTouch')}</span>
              <span className="flex flex-wrap justify-center gap-2">
                {!fine && (
                  <Button type="button" size="sm" disabled={!target} onClick={() => takeElement(target)}>
                    {t('shot.capture')}
                  </Button>
                )}
                <Button type="button" size="sm" variant="outline" onClick={takeScreen} data-testid="screenshot-screen">
                  {t('shot.screen')}
                </Button>
                {hasThread && (
                  <Button type="button" size="sm" variant="outline" onClick={takeSession} data-testid="screenshot-session">
                    {t('shot.session')}
                  </Button>
                )}
                <Button type="button" size="sm" variant="ghost" onClick={close}>
                  {t('common.cancel')}
                </Button>
              </span>
            </>
          )}
        </div>
      </div>
    </div>,
    document.body,
  )
}
