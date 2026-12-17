// The noVNC display of a profile (its display is "vnc": Chromium with a real window on a virtual screen of the
// server, browser/vnc.py), as a part of Harness and not a page of its own: the screen is drawn here by noVNC's client
// (its `core/rfb.js`, served by this server and loaded when the window opens), with around it what the Harness live
// view offers -
//   - Claude's request while it waits for the person, a word for it, "Hand back to Harness" / Skip; the same bar
//     while the person has the hand on a tab (a key or a click in the screen takes it);
//   - copy / paste with the person's own clipboard, both ways: Ctrl+V (Cmd+V on a Mac) in the screen or the Paste
//     button (the text is typed in the browser), Ctrl+C / Ctrl+X (Cmd on a Mac) put the page's selection in the person's clipboard. On a Mac the Cmd
//     shortcuts (A, C, X, V, Z, Y, F, R, L) are sent as Ctrl ones, what the server's Chromium understands;
//   - the files a page asks for (its file input), picked on the person's device;
//   - a field to type on a phone (no physical keyboard), memory, Stop;
//   - the link of this screen (the one Claude writes in chats), the Harness live view of the same browser, minimize.
// Opening it starts the profile. The screen is lost when the profile sleeps or restarts: it connects again.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Check, ClipboardPaste, Copy, ExternalLink, Hand, Keyboard, Loader2, Maximize, Minimize, Minus, MonitorPlay, Paperclip, RotateCw, SkipForward, Square } from 'lucide-react'
import { useT } from '@/i18n'
import { browserLiveToken, giveBrowserFiles, useProfileAction, useVncState, vncDo, vncState, type VncState } from '@/lib/queries'
import { fmtBytes } from '@/lib/format'
import { ApiError } from '@/lib/api'
import { cn, copyText } from '@/lib/utils'
import { Button, Input, Sensitive, useMask } from '@/components/ui'
import { pasteChunks } from './paste'
import { vncLoop, type VncPhase } from './vncReconnect'
import { ProfileTag, useProfileLook } from './where'

/** a change of height under this share of the window keeps its size (a phone's address bar, a bar shown): scaled */
const VNC_KEEP_H = 0.2
/** the smallest window the server makes (browser/vnc.py VNC_MIN: a phone held upright) */
const VNC_MIN: [number, number] = [480, 400]

/** The size of the remote window for a place of cw x ch: the place's own size while it fits in the tile (one pixel of
 * the page = one pixel here), else the largest window of its shape; always of the place's shape when the server's
 * limits allow one (so the picture fills it), else the closest shape (a very wide or very tall place keeps margins). */
export function vncFit(cw: number, ch: number, tile: [number, number]): [number, number] {
  if (cw < 50 || ch < 50) return [0, 0]
  const [maxW, maxH] = tile
  const [minW, minH] = VNC_MIN
  const a = cw / ch
  // the heights whose width, at this shape, stays within the limits
  const lo = Math.max(minH, minW / a)
  const hi = Math.min(maxH, maxW / a)
  if (lo > hi) return a > maxW / minH ? [maxW, minH] : [minW, maxH]
  const h = Math.min(hi, Math.max(lo, ch))
  return [Math.max(minW, Math.min(maxW, Math.round(a * h))), Math.round(h)]
}

/** The link of a navigator's screen (the server sends it to this window, after the sign-in when needed). */
export const vncLink = (profile: string, nav: string) => `/api/browser/vnc/${encodeURIComponent(profile)}?nav=${encodeURIComponent(nav)}`

/** What we use of noVNC's client (core/rfb.js). */
type Rfb = EventTarget & {
  scaleViewport: boolean
  resizeSession: boolean
  focusOnClick: boolean
  background: string
  qualityLevel: number
  compressionLevel: number
  sendKey: (keysym: number, code: string | null, down?: boolean) => void
  clipboardPasteFrom: (text: string) => void
  focus: (o?: { preventScroll?: boolean }) => void
  disconnect: () => void
}
type RfbClass = new (target: HTMLElement, urlOrChannel: string | WebSocket, options?: Record<string, unknown>) => Rfb

// X keysyms (a Latin-1 character's keysym is its code)
const XK_CONTROL = 0xffe3
const XK_RETURN = 0xff0d
/** Cmd shortcuts of a Mac sent as Ctrl ones to the server's Chromium (V is a paste: handled apart). */
const MAC_KEYS = new Set(['a', 'c', 'x', 'z', 'y', 'f', 'r', 'l'])
/** A text typed key by key in the screen: one short line of plain ASCII (every key exists on the server's keyboard). */
const typed = (text: string) => text.length <= 400 && !/[^\u0020-\u007e]/.test(text)

let rfbModule: Promise<RfbClass> | null = null
/** noVNC's client, from this server (not bundled: the installed noVNC is the one of the server's display). */
function loadRfb(): Promise<RfbClass> {
  rfbModule ||= import(/* @vite-ignore */ `${window.location.origin}/api/browser/novnc/core/rfb.js`).then((m) => m.default as RfbClass)
  rfbModule.catch(() => (rfbModule = null))
  return rfbModule
}

export function VncView({ profile, nav, who, onMinimize, maximized, onMaximize, className }: {
  profile: string
  nav: string
  who?: string
  onMinimize?: () => void
  /** the window takes the whole page of Harness (its owner's state); without it the button asks the browser's full screen */
  maximized?: boolean
  onMaximize?: () => void
  className?: string
}) {
  const t = useT()
  const { data: st } = useVncState(profile, nav)
  const look = useProfileLook(profile)
  const action = useProfileAction()
  const [copied, setCopied] = React.useState(false)
  const [phase, setPhase] = React.useState<'loading' | VncPhase>('loading')
  const mask = useMask()
  const [note, setNote] = React.useState('')
  const [busy, setBusy] = React.useState(false)
  const [typing, setTyping] = React.useState('')
  const [sending, setSending] = React.useState(false)
  const [info, setInfo] = React.useState<string | null>(null)
  /** a text copied in the browser that could not be written to the person's clipboard by itself (no gesture) */
  const [pending, setPending] = React.useState<string | null>(null)
  const screen = React.useRef<HTMLDivElement>(null)
  const rfb = React.useRef<Rfb | null>(null)
  /** the whole window (bars + screen), shown full screen by its button */
  const root = React.useRef<HTMLDivElement>(null)
  const [full, setFull] = React.useState(false)
  /** connects the screen again (the buttons shown when another session took its place, it stopped, it failed) */
  const again = React.useRef<() => void>(() => {})
  const filePick = React.useRef<HTMLInputElement>(null)
  // full screen: the state follows the browser (Esc leaves it too)
  React.useEffect(() => {
    const on = () => setFull(document.fullscreenElement === root.current)
    document.addEventListener('fullscreenchange', on)
    return () => document.removeEventListener('fullscreenchange', on)
  }, [])
  // the window of the remote Chromium always takes the shape of the place this view has for it, so the page fills
  // that place up to its borders (no bands beside the picture). No choice: one way, the person's window.
  // A resize makes the page lay itself out again (it jumps, a menu closes): only a real change of the person's window
  // does it. Nothing above or below the screen comes and goes (Claude's request and Hand back live in the dock, always
  // there); a small change of height (a phone's address bar hiding while the person scrolls) keeps the size: scaled.
  const area = React.useRef<HTMLDivElement>(null)
  const [box, setBox] = React.useState<[number, number]>([0, 0])
  React.useEffect(() => {
    const el = area.current
    if (!el) return
    const ro = new ResizeObserver(() => setBox([el.clientWidth, el.clientHeight]))
    ro.observe(el)
    setBox([el.clientWidth, el.clientHeight])
    return () => ro.disconnect()
  }, [])
  const tile = st?.tile ?? [1440, 900]
  const win = st?.win ?? tile
  const want = React.useMemo(() => vncFit(box[0], box[1], tile), [box, tile[0], tile[1]]) // eslint-disable-line react-hooks/exhaustive-deps
  // the place (the area's own size, not the remote one: a small change of height must not change the remote width)
  // of the size last asked, and of the one the server last confirmed
  const asked = React.useRef<[number, number] | null>(null)
  const done = React.useRef<[number, number] | null>(null)
  /** the latest size request (an answer to an older one, or of another connection, is ignored) */
  const seq = React.useRef(0)
  const fails = React.useRef(0)
  const settle = React.useRef<number | undefined>(undefined)
  const [sizeTry, setSizeTry] = React.useState(0)
  // the screen is shown once the window has taken its size: before, a loading screen (no window seen jumping from
  // the screen's own size to the person's)
  const [ready, setReady] = React.useState(false)
  const qc = useQueryClient()
  React.useEffect(() => {
    if (phase !== 'connected') {
      setReady(false)
      return
    }
    const timer = window.setTimeout(() => setReady(true), 3000)      // whatever happens, never stuck on it
    return () => window.clearTimeout(timer)
  }, [phase])
  React.useEffect(() => {
    if (phase !== 'connected') {
      // a new connection asks again, and what the old one asked no longer counts
      asked.current = done.current = null
      seq.current++
      fails.current = 0
      window.clearTimeout(settle.current)
      return
    }
    if (!want[0]) return
    const last = asked.current ?? done.current
    if (last && Math.abs(box[0] - last[0]) <= 8 && Math.abs(box[1] - last[1]) <= last[1] * VNC_KEEP_H) return
    // the first one at once; then after the resizing stops (a window dragged larger sends one request, not fifty)
    const place: [number, number] = [box[0], box[1]]
    const timer = window.setTimeout(() => {
      const n = ++seq.current
      asked.current = place
      void vncDo(profile, nav, 'size', { w: want[0], h: want[1] })
        .then((r) => {
          if (n !== seq.current) return
          done.current = place
          fails.current = 0
          const w = (r as { win?: [number, number] }).win
          if (w) qc.setQueryData<VncState>(['browser', 'vnc-state', profile, nav], (o) => (o ? { ...o, win: w } : o))
          window.clearTimeout(settle.current)
          settle.current = window.setTimeout(() => setReady(true), 400)   // the time for Chromium to draw at its size
        })
        .catch(() => {
          if (n !== seq.current) return
          asked.current = null                     // not done: asked again, a few times
          if (++fails.current <= 3) window.setTimeout(() => n === seq.current && setSizeTry((v) => v + 1), 1500)
        })
    }, last ? 300 : 0)
    return () => window.clearTimeout(timer)
  }, [phase, profile, nav, want[0], want[1], sizeTry]) // eslint-disable-line react-hooks/exhaustive-deps
  React.useEffect(() => () => window.clearTimeout(settle.current), [])
  // the picture noVNC receives is the whole tile: it is scaled so that the window's part fills this place, and the
  // rest of the tile (empty) is cut off
  const scale = box[0] > 50 ? Math.min(box[0] / win[0], box[1] / win[1]) : 1
  const toggleFull = () => {
    if (document.fullscreenElement) void document.exitFullscreen().catch(() => {})
    else void root.current?.requestFullscreen?.().catch(() => {})
  }
  /** when the page's selection was last read by Harness (the VNC clipboard, which loses accents, is then ignored) */
  const copiedAt = React.useRef(0)
  const mac = React.useMemo(() => /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent), [])

  const b = st?.browser
  const ask = st?.asks[0]
  const me = !!st?.me
  const chooser = b?.state === 'running' ? b?.chooser : undefined
  const [open, setOpen] = React.useState(false)
  // the whole text of the dock, opened above it by a tap (a long request is cut to one line in the dock); Claude's
  // request stays there while a page's file window takes the line
  const dockText = ask ? `${who ? t('browser.ask.whoNeeds', { name: mask(who, 8) }) : t('browser.ask.title')} ${mask(ask.reason, 16)}` : null
  React.useEffect(() => setOpen(false), [ask?.reason, chooser])
  // the word for Claude belongs to its request: another request starts with an empty one
  React.useEffect(() => setNote(''), [ask?.id])
  const link = vncLink(profile, nav)

  const say = React.useCallback((text: string | null) => {
    setInfo(text)
    if (text) window.setTimeout(() => setInfo((v) => (v === text ? null : v)), 4000)
  }, [])

  /** A text of the browser into the person's clipboard (by a button when the browser refuses it without a gesture). */
  const toClipboard = React.useCallback(async (text: string) => {
    if (!text) return
    try {
      await navigator.clipboard.writeText(text)
      setPending(null)
    } catch {
      setPending(text)
    }
  }, [])

  /** Ctrl+<letter> in the server's Chromium. */
  const ctrl = React.useCallback((letter: string, code: string) => {
    const r = rfb.current
    if (!r) return
    r.sendKey(XK_CONTROL, 'ControlLeft', true)
    r.sendKey(letter.charCodeAt(0), code, true)
    r.sendKey(letter.charCodeAt(0), code, false)
    r.sendKey(XK_CONTROL, 'ControlLeft', false)
  }, [])

  /** The person's text into the browser. A short line of plain ASCII is typed key by key in the screen: it works
   * everywhere, Chromium's own fields too (the address bar), and does not need the server's clipboard (x11vnc does
   * not take it right after a start, and loses accents). Anything else is typed in the page by Harness (any
   * character, any length). */
  const paste = React.useCallback(async (text: string) => {
    if (!text) return
    const r = rfb.current
    if (r && typed(text)) {
      r.sendKey(XK_CONTROL, 'ControlLeft', false)        // the Ctrl of a Ctrl+V still held: these are plain keys
      for (const ch of text) r.sendKey(ch.charCodeAt(0), null)
      return
    }
    try {
      for (const part of pasteChunks(text)) await vncDo(profile, nav, 'text', { text: part })
    } catch (e) {
      say((e as Error).message || null)
    }
  }, [nav, profile, say])

  /** After a copy / cut in the screen: the page's selection, read by Harness (every character). */
  const copySoon = React.useCallback(() => {
    window.setTimeout(async () => {
      try {
        const r = await vncDo(profile, nav, 'copy')
        if (r.text) {
          copiedAt.current = Date.now()
          await toClipboard(r.text)
        }
      } catch {
        /* no page: the VNC clipboard may still bring it */
      }
    }, 200)
  }, [nav, profile, toClipboard])

  // the screen: noVNC's client on this navigator's stream, connected again when it is lost (vncReconnect.ts: not
  // after a Stop nor a refusal of the server, a longer wait after each failed try, one client at a time)
  React.useEffect(() => {
    const el = screen.current
    if (!el) return
    const proto = window.location.protocol === 'https:' ? 'wss' : 'ws'
    const base = `${proto}://${window.location.host}/api/browser/vnc/${encodeURIComponent(profile)}/ws?nav=${encodeURIComponent(nav)}`
    const loop = vncLoop<Rfb>({
      prepare: async () => {
        // a one-use token for each connection, as the live view (the stream drives a signed-in browser)
        const Cls = await loadRfb()
        const url = `${base}&t=${encodeURIComponent((await browserLiveToken()).token)}`
        return () => {
          el.replaceChildren()
          // our own socket, given to noVNC: its close code tells a refusal of the server (noVNC does not pass it on)
          const ws = new WebSocket(url, ['binary'])
          let code = 0
          ws.addEventListener('close', (e) => (code = e.code))
          const r = new Cls(el, ws)
          rfb.current = r
          r.scaleViewport = true
          r.resizeSession = false
          r.focusOnClick = true
          r.background = 'transparent'
          r.qualityLevel = 6
          r.compressionLevel = 2
          r.addEventListener('disconnect', () => {
            if (rfb.current === r) rfb.current = null
          })
          r.addEventListener('clipboard', (e) => {
            const text = String((e as CustomEvent<{ text?: string }>).detail?.text || '')
            if (text && Date.now() - copiedAt.current > 1500) void toClipboard(text)
          })
          return { client: r, code: () => code }
        }
      },
      // its place on the screen may have been taken by another session (more sessions watched than places): no
      // new connection by itself, it would take the place back from the person watching the other one
      state: () => vncState(profile, nav).then((s) => ({ state: s.browser?.state, evicted: s.evicted })),
      phase: (next) => setPhase((p) => (next === 'connecting' && p === 'lost' ? 'lost' : next)),
      // signed out: the sign-in page takes over, no new try (anything else, offline a moment, is tried again)
      final: (e) => e instanceof ApiError && (e.status === 401 || e.status === 403),
    })
    again.current = loop.connect
    loop.connect()
    return () => {
      loop.close()
      rfb.current = null
    }
  }, [profile, nav, toClipboard])

  // keys, before noVNC sees them (capture): paste and copy with the person's clipboard, a Mac's Cmd as Ctrl
  React.useEffect(() => {
    const el = screen.current
    if (!el) return
    const down = (e: KeyboardEvent) => {
      if (mac && e.key === 'Meta') return e.stopPropagation()       // never the "Super" key in the server's Chromium
      const cmd = mac ? e.metaKey && !e.ctrlKey : e.ctrlKey && !e.metaKey
      if (!cmd || e.altKey) return
      const k = e.key.toLowerCase()
      if (k === 'v' && !e.shiftKey) return e.stopPropagation()       // not prevented: the browser's "paste" follows
      if (mac && MAC_KEYS.has(k)) {
        e.stopPropagation()
        e.preventDefault()
        ctrl(k, e.code)
      }
      if (k === 'c' || k === 'x') copySoon()
    }
    const up = (e: KeyboardEvent) => {
      if (mac && (e.key === 'Meta' || e.metaKey)) e.stopPropagation()
    }
    const onPaste = (e: ClipboardEvent) => {
      if (!el.contains(document.activeElement)) return
      const text = e.clipboardData?.getData('text/plain') || ''
      e.preventDefault()
      void paste(text)
    }
    el.addEventListener('keydown', down, true)
    el.addEventListener('keyup', up, true)
    window.addEventListener('paste', onPaste)
    return () => {
      el.removeEventListener('keydown', down, true)
      el.removeEventListener('keyup', up, true)
      window.removeEventListener('paste', onPaste)
    }
  }, [mac, ctrl, copySoon, paste])

  const copyLink = async () => {
    if (await copyText(new URL(link, window.location.href).toString())) {
      setCopied(true)
      window.setTimeout(() => setCopied(false), 1500)
    }
  }
  /** The Paste button (a phone, a browser that keeps Ctrl+V for itself): asks for the clipboard. */
  const pasteButton = async () => {
    try {
      await paste(await navigator.clipboard.readText())
      rfb.current?.focus({ preventScroll: true })
    } catch {
      say(t('browser.vnc.pasteDenied'))
    }
  }
  // Handing back while Claude waits answers its request ("done"), with the person's word for it.
  const handBack = async (how: 'done' | 'skip' | 'release') => {
    setBusy(true)
    try {
      await vncDo(profile, nav, how, how === 'done' && note.trim() ? { note: note.trim() } : undefined)
      setNote('')
    } catch (e) {
      say((e as Error).message || null)
    } finally {
      setBusy(false)
    }
  }
  const running = b?.state === 'running'
  // no new connection by itself: the window waits for the person's click
  const held = phase === 'taken' || phase === 'stopped' || phase === 'closed'
  return (
    <div ref={root} className={cn('flex min-h-0 flex-col bg-background', className)} data-testid="browser-vnc">
      <div className="flex shrink-0 items-center gap-1.5 border-b px-2.5 py-1.5">
        <MonitorPlay className="size-4 shrink-0 text-muted-foreground" />
        <ProfileTag look={look} who={who} fallback={who || t('browser.name')} className="min-w-0" />
        {running && !me && b?.busy && !ask && (
          <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full bg-fill-1 px-2 py-0.5 text-[11px] text-muted-foreground max-sm:hidden" data-testid="browser-vnc-driving">
            <span className="size-1.5 animate-pulse rounded-full bg-primary" /> {t('browser.claudeDriving')}
          </span>
        )}
        <span className="flex-1" />
        <Button variant="ghost" size="sm" className="h-7 shrink-0" onClick={pasteButton} title={t('browser.vnc.pasteTitle')} data-testid="browser-vnc-paste">
          <ClipboardPaste /> <span className="max-sm:hidden">{t('browser.vnc.paste')}</span>
        </Button>
        <Button variant="ghost" size="icon-sm" className="shrink-0" onClick={copyLink} title={t(copied ? 'browser.vnc.copied' : 'browser.vnc.copy')} aria-label={t('browser.vnc.copy')} data-testid="browser-vnc-copy">
          {copied ? <Check /> : <Copy />}
        </Button>
        <Button asChild variant="ghost" size="icon-sm" className="shrink-0 max-sm:hidden" title={t('browser.vnc.newTab')} aria-label={t('browser.vnc.newTab')}>
          <a href={link} target="_blank" rel="noreferrer" data-testid="browser-vnc-tab">
            <ExternalLink />
          </a>
        </Button>
        <Button variant="ghost" size="icon-sm" className="shrink-0 max-sm:hidden" onClick={onMaximize || toggleFull} title={t((onMaximize ? maximized : full) ? 'browser.vnc.fullscreenOff' : 'browser.vnc.fullscreen')} aria-label={t('browser.vnc.fullscreen')} aria-pressed={onMaximize ? !!maximized : full} data-testid="browser-vnc-full">
          {(onMaximize ? maximized : full) ? <Minimize /> : <Maximize />}
        </Button>
        {onMinimize && !full && (
          <Button variant="ghost" size="icon-sm" className="shrink-0" onClick={onMinimize} title={t('browser.minimize')} aria-label={t('browser.minimize')} data-testid="browser-minimize">
            <Minus />
          </Button>
        )}
      </div>

      {/* the screen */}
      <div ref={area} className="relative grid min-h-0 flex-1 place-items-center overflow-hidden bg-fill-1">
        <div className="relative overflow-hidden" style={{ width: Math.floor(win[0] * scale), height: Math.floor(win[1] * scale) }} data-testid="browser-vnc-crop">
          <div ref={screen} className="absolute top-0 left-0 [&_canvas]:outline-none" style={{ width: tile[0] * scale, height: tile[1] * scale }} data-testid="browser-vnc-screen" />
        </div>
        {held && (
          <div className="absolute inset-0 z-10 grid place-items-center bg-background/80 p-6 text-center text-[13px]" data-testid={`browser-vnc-${phase}`}>
            <div className="flex max-w-sm flex-col items-center gap-3">
              <span className="text-muted-foreground">{t(phase === 'stopped' ? 'browser.vnc.stopped' : phase === 'closed' ? 'browser.vnc.closed' : 'browser.vnc.taken')}</span>
              <Button size="sm" onClick={() => again.current()} data-testid="browser-vnc-retake">
                <MonitorPlay /> {t('browser.vnc.retake')}
              </Button>
            </div>
          </div>
        )}
        {/* loading: opaque, and it takes the clicks and keys (the screen is not usable before it has its size) */}
        {(phase === 'connected' ? !ready : !held) && (
          <div className={cn('absolute inset-0 z-10 grid place-items-center p-6 text-center text-[13px] text-muted-foreground', phase === 'lost' || phase === 'failed' ? 'bg-background/80' : 'bg-background')} data-testid="browser-vnc-wait">
            <span className="flex flex-col items-center gap-3">
              <span className="inline-flex items-center gap-2">
                {phase !== 'failed' && <Loader2 className="size-4 animate-spin" />}
                {phase === 'failed' ? t('browser.vnc.loadFailed') : phase === 'lost' ? t('browser.vnc.lost') : b?.state === 'starting' ? t('browser.starting') : t('browser.connecting')}
              </span>
              {phase === 'failed' && (
                <Button size="sm" variant="outline" onClick={() => again.current()} data-testid="browser-vnc-retry">
                  <RotateCw /> {t('common.retry')}
                </Button>
              )}
            </span>
          </div>
        )}
        {pending && (
          <button
            type="button"
            className="absolute bottom-3 left-1/2 z-10 max-w-[90%] -translate-x-1/2 rounded-full border bg-background/95 px-4 py-2 text-[12px] font-medium shadow-md hover:bg-accent"
            onClick={() => toClipboard(pending).then(() => say(t('browser.vnc.copiedText')))}
            data-testid="browser-vnc-copy-pending"
          >
            {t('browser.vnc.copyPending')}
          </button>
        )}
      </div>

      {/* typing on a phone (no physical keyboard on the screen) */}
      {running && (
        <form
          className="flex shrink-0 gap-1 border-t p-1.5 md:hidden"
          onSubmit={(e) => {
            e.preventDefault()
            if (typing) void paste(typing)
            setTyping('')
          }}
        >
          <Input value={typing} onChange={(e) => setTyping(e.target.value)} placeholder={t('browser.typeHere')} aria-label={t('browser.typeHere')} className="h-8 flex-1 text-[13px]" />
          <Button size="sm" variant="outline" className="h-8" type="submit" aria-label={t('browser.typeSend')}>
            <Keyboard />
          </Button>
          <Button size="sm" variant="outline" className="h-8" type="button" onClick={() => rfb.current?.sendKey(XK_RETURN, 'Enter')}>
            ↵
          </Button>
        </form>
      )}

      {/* the dock: what Claude asks (or a page's file window, or what the person can do) and Hand back, always at the
          bottom, always the same height and the button always at the same place: nothing above the screen comes and
          goes, so the remote window never changes size for it. On a phone: the text above, the controls below. */}
      {running && (
        <div
          className={cn(
            'relative flex h-[5.5rem] shrink-0 flex-col justify-center gap-1.5 border-t px-3 py-2 text-[13px] sm:h-12 sm:flex-row sm:items-center sm:gap-3 sm:py-0',
            chooser ? 'bg-primary/8' : ask ? 'bg-warning/10' : me ? 'bg-primary/8' : 'bg-background',
          )}
          data-testid="browser-vnc-dock"
        >
          {open && dockText && (
            <div className="absolute inset-x-2 bottom-full z-20 mb-2 max-h-60 overflow-auto rounded-lg border bg-background p-3 text-[13px] shadow-lg" onClick={() => setOpen(false)} data-testid="browser-vnc-dock-full">
              {dockText}
            </div>
          )}
          <button
            type="button"
            className="flex min-w-0 items-center gap-2 text-left sm:flex-1"
            onClick={() => setOpen((v) => !v)}
            title={typeof dockText === 'string' ? dockText : undefined}
            data-testid="browser-vnc-ask"
          >
            {chooser ? <Paperclip className="size-4 shrink-0 text-primary" /> : <Hand className={cn('size-4 shrink-0', ask ? 'text-warning' : me ? 'text-primary' : 'text-muted-foreground')} />}
            <span className={cn('min-w-0 truncate', !ask && !me && !chooser && 'text-muted-foreground')}>
              {chooser ? (
                t(chooser.multiple ? 'browser.chooser.many' : 'browser.chooser.one')
              ) : ask ? (
                <>
                  <span className="font-medium">{who ? t('browser.ask.whoNeeds', { name: mask(who, 8) }) : t('browser.ask.title')}</span> <Sensitive length={16}>{ask.reason}</Sensitive>
                </>
              ) : me ? (
                <span className="font-medium">{t('browser.youHaveTab')}</span>
              ) : b?.busy ? (
                t('browser.claudeDriving')
              ) : (
                t('browser.vnc.dockIdle')
              )}
            </span>
          </button>
          <div className="flex min-w-0 items-center gap-2">
            {chooser ? (
              <>
                <input
                  ref={filePick}
                  type="file"
                  multiple={chooser.multiple}
                  className="hidden"
                  onChange={async (e) => {
                    const files = Array.from(e.target.files || [])
                    e.target.value = ''
                    if (!files.length) return
                    setSending(true)
                    try {
                      await giveBrowserFiles(profile, nav, files)
                    } catch (err) {
                      say((err as Error).message || t('browser.chooser.failed'))
                    } finally {
                      setSending(false)
                    }
                  }}
                />
                <Button size="sm" variant="outline" className="h-8 min-w-0 flex-1 sm:flex-none" disabled={sending} onClick={() => filePick.current?.click()} data-testid="browser-chooser-pick">
                  {sending ? <Loader2 className="animate-spin" /> : <Paperclip />} {t('browser.chooser.pick')}
                </Button>
                <Button size="sm" variant="ghost" className="h-8 shrink-0" onClick={() => vncDo(profile, nav, 'chooser').catch(() => {})}>
                  {t('common.cancel')}
                </Button>
              </>
            ) : ask ? (
              <>
                <Input
                  value={note}
                  onChange={(e) => setNote(e.target.value)}
                  onKeyDown={(e) => e.key === 'Enter' && handBack('done')}
                  placeholder={t('browser.ask.note')}
                  aria-label={t('browser.ask.note')}
                  maxLength={500}
                  className="h-8 min-w-0 flex-1 text-[13px] sm:w-56 sm:flex-none"
                  data-testid="browser-ask-note"
                />
                <Button size="sm" variant="ghost" className="h-8 shrink-0 max-sm:px-2" disabled={busy} onClick={() => handBack('skip')} title={t('browser.ask.skip')} aria-label={t('browser.ask.skip')} data-testid="browser-ask-skip">
                  <SkipForward /> <span className="max-sm:hidden">{t('browser.ask.skip')}</span>
                </Button>
              </>
            ) : (
              <span className="flex-1 sm:hidden" />
            )}
            <Button size="sm" className="h-8 shrink-0" loading={busy} disabled={(!ask && !me) || !!chooser || sending} title={chooser ? t('browser.vnc.chooserFirst') : undefined} onClick={() => handBack(ask ? 'done' : 'release')} data-testid="browser-handback">
              {t('browser.handBackToHarness')}
            </Button>
          </div>
        </div>
      )}

      {/* status bar: a word about what just happened, memory, Stop */}
      <div className="flex h-7 shrink-0 items-center gap-3 border-t bg-fill-1 px-3 text-[11px] text-muted-foreground">
        <span className="min-w-0 flex-1 truncate">{info ? <span className="text-warning">{info}</span> : running && b?.blocked?.length ? <span title={b.blocked.join(', ')}>{t('browser.blocked', { count: b.blocked.length })}</span> : null}</span>
        {running && !!b?.mem && (
          <span className="shrink-0" title={t('browser.memTitle')} data-testid="browser-mem">
            {fmtBytes(b.mem)}
          </span>
        )}
        {running && (
          <button type="button" className="inline-flex shrink-0 items-center gap-1 hover:text-foreground" disabled={action.isPending} onClick={() => action.mutate({ profile, action: 'stop' })} data-testid="browser-stop">
            <Square className="size-3" /> {t('browser.stop')}
          </button>
        )}
      </div>
    </div>
  )
}
