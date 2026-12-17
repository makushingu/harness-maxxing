// "Listen": an answer read aloud by the server's voice (Piper, POST /api/voice/speak), piece by piece as the pieces are
// ready, with a Stop. One reading at a time: starting another stops the first. A small card in the toast stack shows
// it (and stops it) while it lasts; the item of the answer's menu stops it too.
import { Square, Volume2 } from 'lucide-react'
import { create } from 'zustand'
import { api } from '@/lib/api'
import { useT, useLang, translate } from '@/i18n'
import type { Language } from '@/lib/types'
import { Button, DropdownMenuItem, Spinner, toast } from '@/components/ui'
import { useVoice } from './api'
import { isJapanese, play, unlockedAudio } from './listen-audio'

export type SpeakLine = {
  language?: string
  voice?: string
  parts?: number
  cut?: boolean
  say?: string
  url?: string
  seconds?: number
  error?: string
  code?: string
  done?: boolean
}

/** What is read now: `key` identifies the answer (its text), `phase` loading = nothing to hear yet. */
export const useListening = create<{ key: string | null; phase: 'loading' | 'playing' | null }>(() => ({ key: null, phase: null }))

const CARD = 'mx-listen'
let ctrl: AbortController | null = null
let audio: HTMLAudioElement | null = null


async function* speak(text: string, language: string, signal: AbortSignal): AsyncGenerator<SpeakLine> {
  const r = await fetch('/api/voice/speak', {
    method: 'POST',
    body: JSON.stringify({ text, language }),
    credentials: 'same-origin',
    headers: { 'X-Maxxing': '1', 'Content-Type': 'application/json' },
    signal,
  })
  if (!r.ok || !r.body) {
    const j = await r.json().catch(() => ({}))
    yield { error: String(j?.message || `HTTP ${r.status}`), code: String(j?.error || 'failed') }
    return
  }
  const reader = r.body.pipeThrough(new TextDecoderStream()).getReader()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += value
    let i
    while ((i = buf.indexOf('\n')) >= 0) {
      const line = buf.slice(0, i).trim()
      buf = buf.slice(i + 1)
      if (line) yield JSON.parse(line) as SpeakLine
    }
  }
  if (buf.trim()) yield JSON.parse(buf) as SpeakLine
}

export function stopListening() {
  ctrl?.abort()
  ctrl = null
  if (audio) {
    audio.pause()
    audio.removeAttribute('src')
    audio = null
  }
  useListening.setState({ key: null, phase: null })
  toast.dismiss(CARD)
}

function fail(line: SpeakLine, lang: Language) {
  const t = (k: Parameters<typeof translate>[1], v?: Record<string, string>) => translate(lang, k, v)
  const name = (code?: string) => (code ? new Intl.DisplayNames([lang], { type: 'language' }).of(code) || code : '')
  if (line.code === 'tts_no_voice') return toast.error(t('listen.noVoice', { lang: name(line.language) }), t('listen.noVoiceWhy'))
  if (line.code === 'tts_not_ready' || line.code === 'tts_voice_missing') {
    const voices = line.voice ? [line.voice] : undefined
    return toast.action(
      line.code === 'tts_not_ready' ? t('listen.notInstalled') : t('listen.missing', { lang: name(line.language) }),
      t('listen.installDesc'),
      {
        label: t('listen.install'),
        onClick: () =>
          void api.post('/api/voice/tts/install', voices ? { voices } : {}).then(() => toast.info(t('listen.installing'))),
      },
    )
  }
  if (line.code === 'listen_off') return toast.error(t('listen.off'))
  if (line.code === 'tts_nothing_to_say') return toast.info(t('listen.nothing'))
  toast.error(t('listen.failed'), line.error)
}

/** Reads `text` (an answer, Markdown) aloud; `language` = the interface's, used when the text does not say. */
export async function startListening(text: string, language: Language) {
  stopListening()
  const c = new AbortController()
  ctrl = c
  const el = unlockedAudio()                          // in the click: the parts are played on it later
  audio = el
  const key = text
  useListening.setState({ key, phase: 'loading' })
  toast.card(CARD, () => <ListeningCard />, () => ctrl === c && stopListening())
  const queue: SpeakLine[] = []
  const w: { wake: (() => void) | null } = { wake: null }
  let ended = false
  let said = 0
  let heard = 0
  let refused: string | null = null
  void (async () => {
    try {
      for await (const line of speak(text, language, c.signal)) {
        if (line.error) {
          if (said === 0) fail(line, language)
          else toast.error(translate(language, 'listen.incomplete')) // read in part: the rest could not be
          break
        }
        if (line.url) queue.push(line)
        w.wake?.()
      }
    } catch (e) {
      if (!c.signal.aborted) fail({ code: 'failed', error: (e as Error).message }, language)
    }
    ended = true
    w.wake?.()
  })()
  while (!c.signal.aborted) {
    const next = queue.shift()
    if (!next) {
      if (ended) break
      await new Promise<void>((r) => (w.wake = r))
      w.wake = null
      continue
    }
    if (said === 0) useListening.setState({ phase: 'playing' })
    said++
    const why = await play(el, next.url!, c.signal)
    if (why === null) heard++
    else refused = why
  }
  if (!c.signal.aborted && said > 0 && heard === 0) fail({ code: 'failed', error: refused || undefined }, language)
  if (ctrl === c) stopListening()
}

function ListeningCard() {
  const t = useT()
  const { phase } = useListening()
  return (
    <div className="flex items-center gap-3 rounded-xl border bg-popover p-3 text-sm text-popover-foreground shadow-lg" data-testid="listen-card">
      {phase === 'loading' ? <Spinner className="size-4" /> : <Volume2 className="size-4 text-primary" />}
      <span className="min-w-0 flex-1 truncate">{phase === 'loading' ? t('listen.preparing') : t('listen.reading')}</span>
      <Button size="sm" variant="outline" onClick={stopListening} data-testid="listen-stop">
        <Square /> {t('listen.stop')}
      </Button>
    </div>
  )
}

/** The "Listen" / "Stop listening" item of an answer's menu: hidden when Settings -> Voice turned it off. */
export function ListenItem({ text }: { text: string }) {
  const t = useT()
  const lang = useLang()
  const { data: v } = useVoice()
  const on = useListening((s) => s.key === text)
  if (!v || v.settings.listen === false) return null
  const noVoice = !on && isJapanese(text)
  return (
    <DropdownMenuItem disabled={noVoice} title={noVoice ? t('listen.noVoiceWhy') : undefined} onSelect={() => (on ? stopListening() : void startListening(text, lang))} data-testid="msg-listen">
      {on ? <Square /> : <Volume2 />} {on ? t('listen.stop') : noVoice ? t('listen.noVoiceJa') : t('listen.listen')}
    </DropdownMenuItem>
  )
}
