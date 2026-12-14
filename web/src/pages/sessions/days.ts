// The days of a conversation: the pill "Today" / "Yesterday" / "lundi 14 décembre" that opens each day and floats at the
// top of the thread while it scrolls. Days are the workspace's (settings.timezone), never the browser's.
import { fmtDate } from '@/lib/format'
import type { TFn } from '@/i18n'
import type { Item } from './log'

/** When an item happened (Unix seconds), `undefined` for one without a time. */
export function itemAt(it: Item): number | undefined {
  const at = 'ev' in it ? it.ev.at : it.use.at
  return typeof at === 'number' && at > 0 ? at : undefined
}

const NO_TIME = { dateStyle: undefined, timeStyle: undefined } as const

/** "2026-12-14": the calendar day of `at` in `tz` (a stable key, the same text in every language). */
export function dayKey(at: number, tz?: string): string {
  return fmtDate(at, 'sv-SE', tz, { ...NO_TIME, year: 'numeric', month: '2-digit', day: '2-digit' })
}

/** The pill's text: Today, Yesterday, else the weekday and date ("lundi 14 décembre"), with the year when it is not this one. */
export function dayLabel(at: number, lang: string, tz: string | undefined, t: TFn, now = Date.now() / 1000): string {
  const key = dayKey(at, tz)
  const today = dayKey(now, tz)
  if (key === today) return t('sessions.day.today')
  const [y, m, d] = today.split('-').map(Number)
  if (key === new Date(Date.UTC(y, m - 1, d - 1)).toISOString().slice(0, 10)) return t('sessions.day.yesterday')   // calendar arithmetic: a 23 h or 25 h day is still one day
  const year = key.slice(0, 4) !== today.slice(0, 4)
  return fmtDate(at, lang, tz, { ...NO_TIME, weekday: 'long', day: 'numeric', month: 'long', year: year ? 'numeric' : undefined })
}

/** The time under a message (HH:MM in the user's language and the workspace time zone). */
export const timeOf = (at: number, lang: string, tz?: string) => fmtDate(at, lang, tz, { dateStyle: undefined, timeStyle: 'short' })
