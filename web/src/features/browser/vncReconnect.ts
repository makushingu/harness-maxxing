// The connection loop of a noVNC window (VncView): one client at a time, connected again when its stream is lost -
// but never when that would start a browser the person stopped, nor on a refusal that a new try cannot change.
// Opening the stream starts the profile (api/browser.py vnc_ws), so a blind retry undoes a Stop.

/** The phases the window shows. stopped: the profile is no longer running; closed: the server refused the screen. */
export type VncPhase = 'connecting' | 'connected' | 'lost' | 'failed' | 'taken' | 'stopped' | 'closed'

/** Close codes of the stream that a new try would only repeat: refused (4403), no such profile (4404), no screen
 * on this server (4409). */
export const VNC_FINAL_CODES: ReadonlySet<number> = new Set([4403, 4404, 4409])

/** The wait before the n-th new try in a row (n from 0): 2 s, doubled each time, at most 30 s. */
export const vncRetryDelay = (n: number) => Math.min(2000 * 2 ** Math.max(0, n), 30000)

/** What to do after a loss, from the stream's close code and the profile's state (null: unknown, the server did not
 * answer). Only a running (or starting) profile, or an unknown state, is connected again. */
export function afterLoss(code: number, st: { state?: string; evicted?: boolean } | null): 'retry' | 'taken' | 'stopped' | 'closed' {
  if (VNC_FINAL_CODES.has(code)) return 'closed'
  if (st?.evicted) return 'taken'
  if (st && st.state !== 'running' && st.state !== 'starting') return 'stopped'
  return 'retry'
}

type Client = EventTarget & { disconnect: () => void }

export function vncLoop<C extends Client>(o: {
  /** gets what a client needs (noVNC, a one-use view token), then a maker of the client and of its socket's close
   * code (0 while unknown); null when it cannot (the window shows `failed`) */
  prepare: () => Promise<(() => { client: C; code: () => number }) | null>
  /** the profile's state after a loss; rejects when unknown */
  state: () => Promise<{ state?: string; evicted?: boolean }>
  phase: (p: VncPhase) => void
  /** an error of `prepare` that a new try would only repeat (signed out); any other one (offline a moment, the
   * server restarting) is tried again like a lost stream */
  final?: (e: unknown) => boolean
  wait?: (fn: () => void, ms: number) => unknown
  cancel?: (t: unknown) => void
}) {
  const wait = o.wait ?? ((fn, ms) => setTimeout(fn, ms))
  const cancel = o.cancel ?? ((t) => clearTimeout(t as ReturnType<typeof setTimeout>))
  let cur: C | null = null
  let busy = false          // a connection is being prepared: another call is ignored (a double click)
  let dead = false
  let tries = 0
  let timer: unknown

  const drop = (c: C | null) => {
    try {
      c?.disconnect()
    } catch {
      /* already closed */
    }
  }

  const connect = async () => {
    if (busy || dead) return
    cancel(timer)
    busy = true
    let make: Awaited<ReturnType<typeof o.prepare>>
    let again = false
    try {
      make = await o.prepare()
    } catch (e) {
      make = null
      again = !o.final?.(e)
    } finally {
      busy = false
    }
    if (dead) return
    if (!make) {
      o.phase('failed')
      if (again) timer = wait(() => void connect(), vncRetryDelay(tries++))
      return
    }
    o.phase('connecting')
    const old = cur
    cur = null
    drop(old)                                     // its 'disconnect' is no longer the current one's: ignored
    const { client, code } = make()
    cur = client
    client.addEventListener('connect', () => {
      if (dead || cur !== client) return
      tries = 0
      o.phase('connected')
    })
    client.addEventListener('disconnect', () => {
      if (dead || cur !== client) return
      cur = null
      o.phase('lost')
      const c = code()
      const next = VNC_FINAL_CODES.has(c) ? Promise.resolve(null) : o.state().catch(() => null)
      void next.then((st) => {
        if (dead || cur || busy) return
        const what = afterLoss(c, st)
        if (what !== 'retry') return o.phase(what)
        timer = wait(() => void connect(), vncRetryDelay(tries++))
      })
    })
  }

  return {
    /** a new connection now (the window opens, the person asks for the screen again) */
    connect: () => {
      tries = 0
      void connect()
    },
    current: () => cur,
    /** the window closes: no more connections, the current client is closed */
    close: () => {
      dead = true
      cancel(timer)
      const c = cur
      cur = null
      drop(c)
    },
  }
}
