// Quotes from a document of the file viewer, for the session it was opened from: select a passage, "Quote" (the
// same pill as in a reply), add a note if you like, Enter. The passage goes into the quotes card of that session's
// message box, like a passage quoted from a reply, its note under it and the file it comes from on its last line;
// nothing is sent. "Send to a session" / "New session with it" put it in the message box of another session or of a
// new session of the same topic instead, like the pill of a reply. The passages already quoted are marked with the CSS Custom Highlight API (no change to the
// rendered document).
import * as React from 'react'
import { create } from 'zustand'
import { useNavigate } from 'react-router'
import { Button, toast } from '@/components/ui'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { useSession } from '@/lib/queries/sessions'
import { QuoteActions } from '@/pages/sessions/Quote'
import { QuoteSendDialog } from '@/pages/sessions/QuoteSend'
import { loadQuotes, seedComposer } from '@/pages/sessions/store'
import { QUOTE_BAR } from '@/pages/sessions/util'
import { useFileViewer } from './viewerStore'

/** Session the viewer was opened from (a link in its conversation), null otherwise. */
const useQuoteSession = create<{ sid: string | null }>()(() => ({ sid: null }))

/** Called when a conversation opens the viewer: its quotes go to that session. */
export const setCommentSession = (sid: string | null) => useQuoteSession.setState({ sid })
// Opened from anywhere else (Files page...) after being closed: no session to quote into.
useFileViewer.subscribe((s, prev) => {
  if (prev.open && !s.open) setCommentSession(null)
})

const HL = 'mx-doc-comment'
/** Last line of a passage quoted from `path`: where it comes from. */
const source = (path: string) => `\n📎 ${path}`

/** Ranges of `quote` in the text of `root` (first occurrence; whitespace may differ from the selection's). */
function findRange(root: HTMLElement, quote: string): Range | null {
  const nodes: { node: Text; start: number }[] = []
  let text = ''
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  for (let n = walk.nextNode(); n; n = walk.nextNode()) {
    if ((n.parentElement as HTMLElement | null)?.closest('[data-mx-doc-comments]')) continue
    nodes.push({ node: n as Text, start: text.length })
    text += n.nodeValue || ''
  }
  // search with every run of whitespace collapsed, then map back to the raw offsets
  const map: number[] = []
  let flat = ''
  for (let i = 0; i < text.length; i++) {
    if (/\s/.test(text[i])) {
      if (flat.endsWith(' ')) continue
      flat += ' '
    } else flat += text[i]
    map.push(i)
  }
  const q = quote.replace(/\s+/g, ' ').trim()
  const at = q ? flat.indexOf(q) : -1
  if (at < 0) return null
  const from = map[at]
  const to = map[at + q.length - 1] + 1
  const pos = (off: number) => {
    let k = nodes.length - 1
    while (k > 0 && nodes[k].start > off) k--
    return { node: nodes[k].node, offset: Math.min(off - nodes[k].start, nodes[k].node.length) }
  }
  const a = pos(from)
  const b = pos(to)
  const r = document.createRange()
  r.setStart(a.node, a.offset)
  r.setEnd(b.node, b.offset)
  return r
}

type Pick = { x: number; y: number; text: string }

export function DocComments({ path, scope }: { path: string; scope: React.RefObject<HTMLElement | null> }) {
  const t = useT()
  const sid = useQuoteSession((s) => s.sid)
  const [pick, setPick] = React.useState<Pick | null>(null)
  const [editing, setEditing] = React.useState(false)
  const [note, setNote] = React.useState('')
  const [added, setAdded] = React.useState(0) // re-reads the quoted passages after one is added
  const [sending, setSending] = React.useState<string | null>(null) // Send to a session: the quote, dialog open
  const topic = useSession(sid).data?.path
  const navigate = useNavigate()
  const closeViewer = useFileViewer((s) => s.close)
  const live = React.useRef({ editing, note })
  live.current = { editing, note }

  // A selection inside the document -> the "Quote" pill under it.
  React.useEffect(() => {
    if (!sid) return
    let timer = 0
    const update = () => {
      const root = scope.current
      const sel = window.getSelection()
      if (!root || !sel || sel.isCollapsed || !sel.rangeCount) {
        if (!live.current.editing) setPick(null)
        return
      }
      const range = sel.getRangeAt(0)
      const node = range.commonAncestorContainer
      const el = node instanceof Element ? node : node.parentElement
      if (!el || !root.contains(el) || el.closest('[data-mx-doc-comments]')) return
      const text = sel.toString().trim()
      if (!text) return
      const box = root.getBoundingClientRect()
      const r = range.getBoundingClientRect()
      setPick({ x: Math.max(8, Math.min(r.left - box.left, box.width - 288)), y: r.bottom - box.top + 6, text })
      setEditing(false)
      setNote('')
    }
    const onUp = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(update, 10)
    }
    const onSel = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(update, 400) // touch: the selection handles move, no mouseup
    }
    document.addEventListener('pointerup', onUp)
    document.addEventListener('selectionchange', onSel)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('pointerup', onUp)
      document.removeEventListener('selectionchange', onSel)
    }
  }, [sid, scope])

  React.useEffect(() => {
    setPick(null)
    setEditing(false)
  }, [path])

  // A click anywhere else closes it (a note being typed stays open: Escape or Cancel drops it).
  React.useEffect(() => {
    if (!pick) return
    const onDown = (e: PointerEvent) => {
      if ((e.target as Element | null)?.closest?.('[data-mx-doc-pop]')) return
      if (live.current.editing && live.current.note.trim()) return
      setPick(null)
      setEditing(false)
    }
    document.addEventListener('pointerdown', onDown, true)
    return () => document.removeEventListener('pointerdown', onDown, true)
  }, [pick])

  // Mark the passages of this file already in the session's quotes (and again when the document re-renders).
  React.useEffect(() => {
    const root = scope.current
    const hl = (CSS as unknown as { highlights?: Map<string, unknown> }).highlights
    const H = (window as unknown as { Highlight?: new (...r: Range[]) => unknown }).Highlight
    if (!root || !hl || !H || !sid) return
    const end = source(path)
    const mine = loadQuotes(sid).filter((q) => q.endsWith(end)).map((q) => q.slice(0, -end.length))
    let timer = 0
    const paint = () => {
      const ranges = mine.map((q) => findRange(root, q)).filter((r): r is Range => !!r)
      if (ranges.length) hl.set(HL, new H(...ranges))
      else hl.delete(HL)
    }
    paint()
    const obs = new MutationObserver(() => {
      window.clearTimeout(timer)
      timer = window.setTimeout(paint, 150)
    })
    obs.observe(root, { childList: true, subtree: true, characterData: true })
    return () => {
      obs.disconnect()
      window.clearTimeout(timer)
      hl.delete(HL)
    }
  }, [sid, path, scope, added])

  if (!sid) return null

  const drop = () => {
    window.getSelection()?.removeAllRanges()
    setPick(null)
    setEditing(false)
    setNote('')
  }
  const newSession = (q: string) => {
    if (!topic) return
    drop()
    seedComposer(`new:${topic}`, { text: '', quotes: [q], attachments: [] })
    closeViewer()
    navigate(`/sessions?path=${encodeURIComponent(topic)}&new=1`, { state: { mxPushed: true } })
  }

  const save = () => {
    if (!pick) return
    const q = pick.text + source(path)
    const n = note.trim()
    seedComposer(sid, { text: '', quotes: [q], notes: n ? { [q]: n } : undefined, attachments: [], append: true })
    window.getSelection()?.removeAllRanges()
    setPick(null)
    setEditing(false)
    setNote('')
    window.setTimeout(() => setAdded((x) => x + 1), 50) // the composer has stored it
    toast.success(t('viewer.comments.sent'))
  }

  return (
    <>
      <style>{`::highlight(${HL}){background-color:color-mix(in oklch,var(--primary) 32%,transparent);color:inherit}`}</style>
      <QuoteSendDialog text={sending} from={sid} onClose={() => setSending(null)} onSent={closeViewer} />
      {pick && (
        <div
          data-mx-doc-comments
          data-mx-doc-pop
          className={cn('absolute z-20', editing && 'w-[min(280px,calc(100%-16px))] rounded-lg border bg-card p-2 shadow-xs')}
          style={{ left: pick.x, top: pick.y }}
          onPointerUp={(e) => e.stopPropagation()}
        >
          {editing ? (
            <>
              <blockquote className={cn('mb-1.5 line-clamp-3 pl-2 text-xs whitespace-pre-wrap text-muted-foreground', QUOTE_BAR)}>{pick.text}</blockquote>
              <textarea
                autoFocus
                value={note}
                onChange={(e) => setNote(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault()
                    save()
                  } else if (e.key === 'Escape') {
                    e.stopPropagation()
                    setPick(null)
                  }
                }}
                placeholder={t('viewer.comments.placeholder')}
                rows={2}
                className="block w-full resize-none rounded-md border bg-background px-2 py-1.5 text-[13px] outline-none focus:border-primary"
              />
              <div className="mt-1.5 flex justify-end gap-1">
                <Button variant="ghost" size="sm" onClick={() => setPick(null)}>
                  {t('common.cancel')}
                </Button>
                <Button size="sm" onClick={save}>
                  {t('viewer.comments.add')}
                </Button>
              </div>
            </>
          ) : (
            // the Quote pill of a reply (QuotePill), the same component
            <QuoteActions
              onQuote={() => setEditing(true)}
              onSend={() => {
                const q = pick.text + source(path)
                drop()
                setSending(q)
              }}
              onNew={topic ? () => newSession(pick.text + source(path)) : undefined}
            />
          )}
        </div>
      )}
    </>
  )
}
