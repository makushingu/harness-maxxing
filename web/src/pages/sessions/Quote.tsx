// Quote: selecting text inside ONE reply of Claude (thread or side-question answer) shows a small "Quote"
// pill above the selection (below it on touch, clear of the native menu); clicking it puts the text in the
// composer's quotes card (with the quoted message element). Hidden on Escape, scroll, a click elsewhere or an empty
// selection. `selector` names the messages that can be quoted (agents and groups: their messages, `[data-quote]`).
// With `onSend` / `onNew`, two smaller actions sit under it: the quote goes to the composer of another session (picked
// in a dialog), or of a new session of the same topic.
import * as React from 'react'
import { createPortal } from 'react-dom'
import { MessageSquarePlus, MessagesSquare, Quote } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'

type Pill = { x: number; y: number; below: boolean; text: string; from: Element; frame?: HTMLIFrameElement }

/** Reply the selection lies entirely in (an element matching `selector` inside `scope`), or null. */
function selectedReply(scope: HTMLElement | null, selector: string): { text: string; rect: DOMRect; from: Element } | null {
  const sel = window.getSelection()
  if (!scope || !sel || sel.isCollapsed || !sel.rangeCount) return null
  const range = sel.getRangeAt(0)
  const node = range.commonAncestorContainer
  const reply = (node instanceof Element ? node : node.parentElement)?.closest(selector)
  if (!reply || !scope.contains(reply)) return null
  const text = sel.toString().trim()
  if (!text) return null
  const rects = range.getClientRects()
  return { from: reply, text, rect: rects.length ? range.getBoundingClientRect() : (reply as HTMLElement).getBoundingClientRect() }
}

type QuotePillProps = {
  scope: React.RefObject<HTMLElement | null>
  onQuote: (text: string, from: Element) => void
  selector?: string
  /** The quote goes to another session (the caller asks which). */
  onSend?: (text: string) => void
  /** The quote starts a new session. */
  onNew?: (text: string) => void
}

export function QuotePill({ scope, onQuote, selector = '.mx-assistant', onSend, onNew }: QuotePillProps) {
  const [pill, setPill] = React.useState<Pill | null>(null)

  React.useEffect(() => {
    let timer = 0
    let dragging = false
    let touch = false
    const update = () => {
      const hit = selectedReply(scope.current, selector)
      if (!hit) return setPill(null)
      const { rect } = hit
      // Above the selection (below on touch, or when there is no room above), clamped to the viewport.
      const below = touch || rect.top < 56
      const x = Math.min(Math.max(rect.left + rect.width / 2, 56), window.innerWidth - 56)
      const y = below ? Math.min(rect.bottom + 8, window.innerHeight - 56) : rect.top - 8
      setPill({ x, y, below, text: hit.text, from: hit.from })
    }
    const later = (ms: number) => {
      window.clearTimeout(timer)
      timer = window.setTimeout(update, ms)
    }
    const onDown = (e: PointerEvent) => {
      touch = e.pointerType !== 'mouse'
      if ((e.target as Element | null)?.closest?.('[data-mx-quote-pill]')) return
      dragging = e.pointerType === 'mouse'
      window.clearTimeout(timer)
      setPill(null)
    }
    const onUp = () => {
      if (!dragging) return
      dragging = false
      later(10)
    }
    // Mouse: shown on release. Touch / keyboard: once the selection has stopped changing.
    const onChange = () => {
      if (dragging) return
      const sel = window.getSelection()
      if (!sel || sel.isCollapsed) {
        window.clearTimeout(timer)
        setPill(null)
        return
      }
      later(touch ? 400 : 200)
    }
    const hide = () => {
      window.clearTimeout(timer)
      setPill(null)
    }
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && hide()
    // A page shown in the thread (ArtifactEmbed) runs in a sandboxed frame: it says what is selected in it.
    const onFrame = (e: MessageEvent) => {
      const d = e.data as { mx?: unknown; text?: unknown; rect?: { x?: unknown; y?: unknown; w?: unknown; h?: unknown } | null } | null
      if (!d || d.mx !== 'quote-selection' || typeof d.text !== 'string') return
      const frame = [...(scope.current?.querySelectorAll<HTMLIFrameElement>('iframe[data-mx-quote-frame]') ?? [])].find((f) => f.contentWindow === e.source)
      if (!frame) return
      window.clearTimeout(timer)
      const text = d.text.trim()
      if (!text) return setPill(null)
      const f = frame.getBoundingClientRect()
      const n = (v: unknown, dflt: number) => (typeof v === 'number' && Number.isFinite(v) ? v : dflt)
      const r = d.rect ?? {}
      const left = f.left + Math.min(Math.max(n(r.x, 0), 0), f.width)
      const top = f.top + Math.min(Math.max(n(r.y, 0), 0), f.height)
      const bottom = Math.min(top + Math.max(n(r.h, 0), 0), f.bottom)
      const width = Math.max(n(r.w, 0), 0)
      const below = touch || top < 56
      const x = Math.min(Math.max(left + width / 2, 56), window.innerWidth - 56)
      const y = below ? Math.min(bottom + 8, window.innerHeight - 56) : top - 8
      setPill({ x, y, below, text, from: frame, frame })
    }
    window.addEventListener('message', onFrame)
    const el = scope.current
    document.addEventListener('pointerdown', onDown, true)
    document.addEventListener('pointerup', onUp, true)
    document.addEventListener('pointercancel', onUp, true)
    document.addEventListener('selectionchange', onChange)
    document.addEventListener('keydown', onKey)
    el?.addEventListener('scroll', hide, true)
    window.addEventListener('resize', hide)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('pointerdown', onDown, true)
      document.removeEventListener('pointerup', onUp, true)
      document.removeEventListener('pointercancel', onUp, true)
      document.removeEventListener('selectionchange', onChange)
      document.removeEventListener('keydown', onKey)
      el?.removeEventListener('scroll', hide, true)
      window.removeEventListener('resize', hide)
      window.removeEventListener('message', onFrame)
    }
  }, [scope, selector])

  // The pill (three rows with Send / New) must stay whole on screen: measured once drawn, then moved back inside.
  const box = React.useRef<HTMLDivElement>(null)
  const [shift, setShift] = React.useState({ x: 0, y: 0 })
  React.useLayoutEffect(() => {
    const el = box.current
    if (!pill || !el) return setShift({ x: 0, y: 0 })
    const b = el.getBoundingClientRect()
    const r = { left: b.left - shown.current.x, right: b.right - shown.current.x, top: b.top - shown.current.y, bottom: b.bottom - shown.current.y } // where it sits unmoved
    const m = 8
    const x = r.left < m ? m - r.left : r.right > window.innerWidth - m ? window.innerWidth - m - r.right : 0
    const y = r.top < m ? m - r.top : r.bottom > window.innerHeight - m ? window.innerHeight - m - r.bottom : 0
    setShift({ x, y })
  }, [pill])
  const shown = React.useRef(shift)
  shown.current = shift

  if (!pill) return null
  const done = (run: (text: string, from: Element) => void) => () => {
    run(pill.text, pill.from)
    pill.frame?.contentWindow?.postMessage({ mx: 'quote-clear' }, '*') // the selection inside the page goes too
    setPill(null)
  }
  return createPortal(
    <div className="pointer-events-none fixed z-50" style={{ left: pill.x + shift.x, top: pill.y + shift.y }}>
      <QuoteActions
        ref={box}
        className={cn('-translate-x-1/2', !pill.below && '-translate-y-full')}
        onQuote={done(onQuote)}
        onSend={onSend && done(onSend)}
        onNew={onNew && done(onNew)}
      />
    </div>,
    document.body,
  )
}

type QuoteActionsProps = {
  onQuote: () => void
  onSend?: () => void
  onNew?: () => void
  className?: string
  ref?: React.Ref<HTMLDivElement>
}

/** The pill itself: "Quote", and under it "Send to a session" / "New session with it" when given. Also the pill of a
 * document of the file viewer (docComments.tsx), so both look the same. Pressing it never moves the selection. */
export function QuoteActions({ onQuote, onSend, onNew, className, ref }: QuoteActionsProps) {
  const t = useT()
  const more = [
    onSend && { key: 'send', icon: MessagesSquare, label: t('sessions.quote.send'), tip: t('sessions.quote.sendTip'), run: onSend },
    onNew && { key: 'new', icon: MessageSquarePlus, label: t('sessions.quote.new'), tip: t('sessions.quote.newTip'), run: onNew },
  ].filter(Boolean) as { key: string; icon: typeof Quote; label: string; tip: string; run: () => void }[]
  const keep = (e: React.SyntheticEvent) => e.preventDefault() // keeps the selection (and the focus) where it is
  const item = 'pointer-events-auto flex items-center whitespace-nowrap focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none'
  return (
    <div
      ref={ref}
      data-mx-quote-pill
      onPointerDown={keep}
      onMouseDown={keep}
      className={cn('mx-queue-in flex flex-col items-stretch gap-0.5', more.length > 0 && 'pointer-events-auto rounded-lg border bg-card p-0.5 shadow-xs', className)}
    >
      <button
        type="button"
        aria-label={t('sessions.quote.tip')}
        title={t('sessions.quote.tip')}
        onPointerDown={keep}
        onMouseDown={keep}
        onClick={onQuote}
        className={cn(
          item,
          'h-8 gap-1.5 rounded-lg px-2.5 text-[13px] font-medium hover:bg-accent pointer-coarse:h-10 pointer-coarse:px-3',
          more.length ? 'rounded-md' : 'border bg-card shadow-xs',
        )}
      >
        <Quote className="size-3.5 text-primary" /> {t('sessions.quote.action')}
      </button>
      {more.map((m) => (
        <button
          key={m.key}
          type="button"
          data-mx-quote-more={m.key}
          title={m.tip}
          onPointerDown={keep}
          onMouseDown={keep}
          onClick={m.run}
          className={cn(item, 'h-8 gap-1.5 rounded-md px-2.5 text-[13px] font-medium hover:bg-accent pointer-coarse:h-10 pointer-coarse:px-3')}
        >
          <m.icon className="size-3.5 text-primary" /> {m.label}
        </button>
      ))}
    </div>
  )
}
