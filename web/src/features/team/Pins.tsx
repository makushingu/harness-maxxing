// Pinned messages of a chat: shared with every member (server/maxxing/team.py `pin`, chat `pins`, newest last).
// A bar under the chat's header shows one pin (a click goes to its message, then to the next pin), its list button
// opens them all; the message menu pins and unpins, a small pin marks a pinned message next to its time.
import * as React from 'react'
import { List, Pin, PinOff } from 'lucide-react'
import { useTeamPin, type TeamChat, type TeamMessage, type TeamPin, type TeamState } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { fmtDate } from '@/lib/format'
import { useLang, useT } from '@/i18n'
import { Button, Popover, PopoverContent, PopoverTrigger, Tooltip } from '@/components/ui'
import { Avatar } from '@/features/profile/Avatar'
import { projectColor } from '@/features/tasks/model'
import { nameOf, personOf } from './people'

const fmt = (at: number, lang: string, opts: Intl.DateTimeFormatOptions) => fmtDate(at, lang, undefined, { dateStyle: undefined, timeStyle: undefined, ...opts })
const dayOf = (at: number) => new Date(at * 1000).toDateString()
/** "Today · 14:02", "Yesterday · 11:30", "Monday 3 December · 09:12" */
function stamp(at: number, lang: string, t: ReturnType<typeof useT>) {
  const now = Date.now() / 1000
  const day =
    dayOf(at) === dayOf(now) ? t('team.today') : dayOf(at) === dayOf(now - 86400) ? t('team.yesterday') : fmt(at, lang, { weekday: 'long', day: 'numeric', month: 'long' })
  return `${day} · ${fmt(at, lang, { hour: '2-digit', minute: '2-digit' })}`
}

export type Pins = {
  /** the pinned messages that are in the thread, newest pin first */
  messages: { pin: TeamPin; m: TeamMessage }[]
  isPinned: (mid: string) => boolean
  toggle: (m: TeamMessage) => void
}
export function usePins(chat: TeamChat | undefined, msgs: TeamMessage[]): Pins {
  const setPin = useTeamPin()
  const all = React.useMemo(() => chat?.pins || [], [chat?.pins])
  const pinned = React.useMemo(() => new Set(all.map((p) => p.msg)), [all])
  const messages = React.useMemo(() => {
    const byId = new Map(msgs.map((m) => [m.id, m]))
    return all
      .flatMap((pin) => {
        const m = byId.get(pin.msg)
        return m && !m.deleted ? [{ pin, m }] : []
      })
      .reverse()
  }, [all, msgs])
  return {
    messages,
    isPinned: (mid) => pinned.has(mid),
    toggle: (m) => chat && setPin.mutate({ cid: chat.id, mid: m.id, pinned: !pinned.has(m.id) }),
  }
}

/** Scrolls the thread to a message and makes it glow for a moment. */
function jumpTo(mid: string) {
  const el = document.getElementById(`tm-${mid}`)
  if (!el) return
  el.scrollIntoView({ behavior: 'smooth', block: 'center' })
  el.animate([{ backgroundColor: 'color-mix(in oklch, var(--primary) 22%, transparent)' }, { backgroundColor: 'transparent' }], { duration: 1800, easing: 'ease-out' })
}

/** One line of a message: its text, else its files, else its poll. */
function excerpt(m: TeamMessage) {
  if (m.kind === 'poll') return `📊 ${m.poll?.question || ''}`
  return (m.text || '').replace(/\s+/g, ' ').trim() || `📎 ${(m.files || []).map((f) => f.name).join(', ')}`
}

/** The pin mark of a pinned message in the thread (next to its time). */
export function PinMark({ mine }: { mine: boolean }) {
  const t = useT()
  return (
    <span title={t('team.pins.pinnedShort')} className={cn('inline-flex', mine ? 'text-primary-foreground/80' : 'text-primary')}>
      <Pin className="size-3 rotate-45 fill-current" />
    </span>
  )
}

/** The bar under the chat's header: one pin (the newest first), a click shows its message and moves to the next. */
export function PinBar({ team, pins, compact }: { team: TeamState | undefined; pins: Pins; compact?: boolean }) {
  const t = useT()
  const lang = useLang()
  const [at, setAt] = React.useState(0)
  const [open, setOpen] = React.useState(false)
  const list = pins.messages
  if (!list.length) return null
  const i = Math.min(at, list.length - 1)
  const { m } = list[i]
  const go = () => {
    jumpTo(m.id)
    setAt((i + 1) % list.length)
  }
  return (
    <div className={cn('flex shrink-0 items-center gap-1 border-b bg-fill-1', compact ? 'px-2 py-1' : 'px-2.5 py-1 md:px-4')}>
      <button
        type="button"
        onClick={go}
        aria-label={t('team.pins.next')}
        className="flex min-w-0 flex-1 items-center gap-2.5 rounded-lg px-1.5 py-1 text-left transition-colors hover:bg-muted"
      >
        {/* one stroke per pin, the one shown is lit */}
        <span className="flex h-9 w-[3px] shrink-0 flex-col gap-[2px]" aria-hidden>
          {list.slice(0, 6).map((_, j) => (
            <span key={j} className={cn('min-h-0 flex-1 rounded-full', j === Math.min(i, 5) ? 'bg-primary' : 'bg-muted-foreground/25')} />
          ))}
        </span>
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline gap-1.5 text-[11.5px] font-semibold text-primary">
            <Pin className="size-3 shrink-0 translate-y-[1px] rotate-45 fill-current" />
            <span className="truncate">
              {t('team.pins.pinned')} · {nameOf(team, m.author, t('team.you'))}
            </span>
            <span className="ml-auto shrink-0 font-medium text-muted-foreground tabular-nums">
              {i + 1}/{list.length}
            </span>
          </span>
          <span className="block truncate text-[13px] text-foreground/90">{excerpt(m)}</span>
        </span>
      </button>
      <Popover open={open} onOpenChange={setOpen}>
        <Tooltip content={t('team.pins.list')}>
          <PopoverTrigger asChild>
            <Button size="icon-sm" variant="ghost" className="shrink-0 text-muted-foreground" aria-label={t('team.pins.list')} data-testid="pins-list">
              <List />
            </Button>
          </PopoverTrigger>
        </Tooltip>
        <PopoverContent align="end" className="flex max-h-[min(70dvh,var(--radix-popover-content-available-height))] w-[min(380px,calc(100vw-16px))] flex-col p-0">
          <div className="flex items-center gap-2 border-b px-3.5 py-2.5 text-[13px] font-semibold">
            <Pin className="size-3.5 rotate-45 text-primary" />
            {t('team.pins.listTitle', { count: list.length })}
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-1.5">
            {list.map(({ m: x }) => {
              const who = personOf(team, x.author)
              return (
                <div key={x.id} className="group/pin flex items-start gap-2.5 rounded-lg px-2 py-2 transition-colors hover:bg-muted">
                  <Avatar profile={who} size="md" className="mt-0.5" />
                  <button
                    type="button"
                    className="min-w-0 flex-1 text-left"
                    onClick={() => {
                      setOpen(false)
                      jumpTo(x.id)
                    }}
                  >
                    <span className="flex items-baseline gap-2 text-[12px]">
                      <span className="truncate font-semibold" style={{ color: x.author === team?.me ? undefined : projectColor(who.color || 'zinc') }}>
                        {nameOf(team, x.author, t('team.you'))}
                      </span>
                      <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">{stamp(x.at, lang, t)}</span>
                    </span>
                    <span className="mt-0.5 line-clamp-2 text-[13px] text-foreground/90 [overflow-wrap:anywhere]">{excerpt(x)}</span>
                  </button>
                  <Tooltip content={t('team.pins.unpin')}>
                    <button
                      type="button"
                      onClick={() => pins.toggle(x)}
                      aria-label={t('team.pins.unpin')}
                      className="inline-flex size-7 shrink-0 items-center justify-center rounded-md text-muted-foreground opacity-60 transition group-hover/pin:opacity-100 hover:bg-accent hover:text-foreground pointer-coarse:size-10 pointer-coarse:opacity-100"
                    >
                      <PinOff className="size-3.5" />
                    </button>
                  </Tooltip>
                </div>
              )
            })}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  )
}
