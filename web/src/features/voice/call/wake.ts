// Wake word (server maxxing/wake.py): while it is on (Settings -> Voice -> Voice mode, off by default) and the tab is
// visible, the page listens to the microphone and sends each short burst of speech (cut by its level, the same
// detection as the local call; silence is never sent) to the server, whose LOCAL Whisper says whether it starts
// with the owner's phrase. One listener per page (the first message box that asks for it), none during a call; the
// ones refused wait, and the first of them takes the microphone when the listener stops (split view: a column closes).
import { startCapture, toWav, type Capture } from './capture'

const PREROLL_FRAMES = 8 // ~0.35 s kept before the start: the first word is not cut
const START_FRAMES = 3 // frames above the threshold before it counts as speech
const QUIET_MS = 700 // silence that ends a burst
const MIN_MS = 350 // a click, a cough: not sent
const MAX_MS = 5500 // a long sentence is not a wake phrase (the server takes at most 6 s)

export type WakeHit = { rest: string }

let owner: WakeListener | null = null // the one listener of the page
const waiting: WakeListener[] = [] // refused by start(), in order: the next owner when it stops
let calls = 0 // calls running on this page (any column): no listener meanwhile

/** The microphone is free again: the first listener still waiting takes it (none during a call). */
function handOver() {
  if (calls) return
  const next = waiting.shift()
  if (next) void next.start().catch((e: unknown) => next.fail(e instanceof Error ? e.message : String(e)))
}

/** A call starts (in any column): the listener of the page lets the microphone go and waits for releaseWake(). */
export function holdWake() {
  calls++
  owner?.pause()
}

/** That call ended: the first listener waiting listens again once no call is left. */
export function releaseWake() {
  if (calls > 0) calls--
  if (!owner) handOver()
}

export class WakeListener {
  private cap: Capture | null = null
  private closed = false
  private busy = false // a burst is being heard by the server: the next ones wait (no queue)
  private preroll: Int16Array[] = []
  private rec: Int16Array[] | null = null
  private above = 0
  private floor = 0.02
  private recStart = 0
  private lastLoud = 0
  private gen = 0 // bumped by pause(): a microphone granted after it is let go

  constructor(
    private language: string | undefined,
    private onWake: (hit: WakeHit) => void,
    private onError: (message: string) => void,
  ) {}

  /** Starts listening when no other listener of this page does; false otherwise. */
  async start(): Promise<boolean> {
    if (this.closed) return false
    if ((owner && owner !== this) || calls) {
      if (!waiting.includes(this)) waiting.push(this)
      return false
    }
    owner = this
    const mine = ++this.gen
    let cap: Capture
    try {
      cap = await startCapture((pcm, level) => this.frame(pcm, level))
    } catch (e) {
      // stopped while the microphone was being asked for: stop() already handed it over to the next one
      if (owner === this) {
        owner = null
        handOver()
      }
      throw e
    }
    if (mine !== this.gen) {
      cap.stop() // a call started meanwhile: pause() put it back in line
      return false
    }
    this.cap = cap
    if (this.closed) this.stop()
    return true
  }

  /** A call started: the microphone is let go, first in line to listen again when the call ends. */
  pause() {
    this.gen++
    this.cap?.stop()
    this.cap = null
    this.rec = null
    this.preroll = []
    this.above = 0
    if (owner === this) owner = null
    if (!this.closed && !waiting.includes(this)) waiting.unshift(this)
  }

  stop() {
    this.closed = true
    this.cap?.stop()
    this.cap = null
    const i = waiting.indexOf(this)
    if (i >= 0) waiting.splice(i, 1)
    if (owner === this) {
      owner = null
      handOver()
    }
  }

  /** A start after waiting failed: told like an error of the listener. */
  fail(message: string) {
    if (!this.closed) this.onError(message)
  }

  private frame(pcm: Int16Array, level: number) {
    if (this.closed) return
    const now = performance.now()
    const start = Math.max(0.12, this.floor * 2.5)
    if (this.rec) {
      this.rec.push(pcm)
      if (level >= start * 0.6) this.lastLoud = now
      const long = now - this.recStart
      if (now - this.lastLoud >= QUIET_MS || long >= MAX_MS) {
        const chunks = this.rec
        this.rec = null
        if (long - QUIET_MS >= MIN_MS && long < MAX_MS && !this.busy) void this.send(chunks)
      }
      return
    }
    this.preroll.push(pcm)
    if (this.preroll.length > PREROLL_FRAMES) this.preroll.shift()
    if (level >= start) {
      if (++this.above >= START_FRAMES) {
        this.rec = [...this.preroll]
        this.preroll = []
        this.recStart = now
        this.lastLoud = now
        this.above = 0
      }
    } else {
      this.above = 0
      this.floor = this.floor * 0.97 + level * 0.03
    }
  }

  private async send(chunks: Int16Array[]) {
    this.busy = true
    // a call started (pause) while the server listened: its answer is about a burst from before, it starts nothing
    const mine = this.gen
    try {
      const fd = new FormData()
      fd.append('audio', toWav(chunks), 'wake.wav')
      if (this.language) fd.append('language', this.language)
      const r = await fetch('/api/voice/wake', { method: 'POST', body: fd, credentials: 'same-origin', headers: { 'X-Maxxing': '1' } })
      if (this.closed) return
      if (!r.ok) {
        let msg = `HTTP ${r.status}`
        try {
          const j = await r.json()
          msg = j?.detail?.message || j?.message || msg
        } catch {
          /* not JSON */
        }
        this.onError(msg)
        return
      }
      const j = (await r.json()) as { heard: boolean; rest?: string }
      if (j.heard && !this.closed && !calls && mine === this.gen) this.onWake({ rest: j.rest || '' })
    } catch {
      /* offline a moment: the next burst tries again */
    } finally {
      this.busy = false
    }
  }
}
