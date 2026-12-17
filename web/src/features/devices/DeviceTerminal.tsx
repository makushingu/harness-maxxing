// A terminal on one of the person's computers (the Terminal function of Harness Link, on for both keys): xterm.js
// in a dialog, over WS /api/devices/<id>/terminal (the frames of /api/term). Loaded on first use.
import * as React from 'react'
import { Terminal } from '@xterm/xterm'
import { FitAddon } from '@xterm/addon-fit'
import '@xterm/xterm/css/xterm.css'
import { useT } from '@/i18n'
import { deviceLiveToken } from '@/lib/queries'
import type { Device } from '@/lib/types'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui'

export default function DeviceTerminal({ d, open, onOpenChange }: { d: Device; open: boolean; onOpenChange: (o: boolean) => void }) {
  const t = useT()
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-4xl gap-3" data-testid="device-terminal">
        <DialogHeader>
          <DialogTitle>{t('devices.terminal.title', { name: d.name })}</DialogTitle>
          <DialogDescription>{t('devices.terminal.desc')}</DialogDescription>
        </DialogHeader>
        {open && <View id={d.id} />}
      </DialogContent>
    </Dialog>
  )
}

function View({ id }: { id: string }) {
  const t = useT()
  const box = React.useRef<HTMLDivElement>(null)
  const tr = React.useRef(t)
  tr.current = t

  React.useEffect(() => {
    const el = box.current!
    const cs = getComputedStyle(el)
    const term = new Terminal({
      fontFamily: 'ui-monospace, SFMono-Regular, Menlo, Consolas, monospace',
      fontSize: 13,
      cursorBlink: true,
      scrollback: 5000,
      theme: { background: cs.backgroundColor, foreground: cs.color, cursor: cs.color, selectionBackground: 'rgba(120,150,255,0.35)' },
    })
    const fit = new FitAddon()
    term.loadAddon(fit)
    term.open(el)
    try {
      fit.fit()
    } catch {
      /* not laid out yet */
    }
    let ws: WebSocket | null = null
    let alive = true
    const send = (o: object) => ws?.readyState === WebSocket.OPEN && ws.send(JSON.stringify(o))
    const say = (s: string) => term.write(`\r\n\x1b[2m${s}\x1b[0m\r\n`)
    void (async () => {
      let token: string
      try {
        token = (await deviceLiveToken()).token
      } catch {
        say(tr.current('devices.terminal.ended'))
        return
      }
      if (!alive) return
      const proto = location.protocol === 'https:' ? 'wss' : 'ws'
      ws = new WebSocket(`${proto}://${location.host}/api/devices/${encodeURIComponent(id)}/terminal?t=${encodeURIComponent(token)}&cols=${term.cols}&rows=${term.rows}`)
      ws.binaryType = 'arraybuffer'
      ws.onmessage = (ev) => term.write(new Uint8Array(ev.data as ArrayBuffer))
      ws.onclose = (ev) => {
        if (!alive) return
        if (ev.code === 4403) say(tr.current('devices.terminal.refused', { why: ev.reason || '' }))
        else if (ev.code === 4404) say(tr.current('devices.terminal.offline'))
        else say(tr.current('devices.terminal.ended'))
      }
      ws.onopen = () => {
        // a resize while it connected was not sent (only an open socket sends): the size now goes once it is open
        try {
          fit.fit()
        } catch {
          /* hidden */
        }
        send({ r: [term.cols, term.rows] })
        term.focus()
      }
    })()
    const d1 = term.onData((x) => send({ i: x }))
    const d2 = term.onResize(({ cols, rows }) => send({ r: [cols, rows] }))
    const ro = new ResizeObserver(() => {
      try {
        fit.fit()
      } catch {
        /* hidden */
      }
    })
    ro.observe(el)
    return () => {
      alive = false
      ro.disconnect()
      d1.dispose()
      d2.dispose()
      ws?.close()
      term.dispose()
    }
  }, [id])

  return <div ref={box} className="h-[60vh] min-h-64 overflow-hidden rounded-md bg-background p-1.5 text-foreground" data-testid="device-terminal-view" />
}
