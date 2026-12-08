// Formatting helpers. Always pass the user's language/timezone (useFormat() hook in i18n).

/** The first `n` UTF-16 units of `s`, never ending on half of an emoji (a lone surrogate shows a broken character and
 *  makes encodeURIComponent throw). */
export function clip(s: string, n: number): string {
  const c = s.slice(0, n)
  const last = c.charCodeAt(c.length - 1)
  return last >= 0xd800 && last <= 0xdbff ? c.slice(0, -1) : c
}

/** `s` with any lone half of an emoji replaced by U+FFFD: encodeURIComponent throws on it. */
export const wellFormed = (s: string) => s.replace(/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/g, '\uFFFD')

export function fmtBytes(n: number | null | undefined): string {
  if (n == null || !isFinite(n)) return '–'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  // The unit follows the shown (rounded) value: 1023.6 KB would read "1024 KB"; a negative size converts too.
  while (Math.round(Math.abs(v)) >= 1024 && i < u.length - 1) {
    v /= 1024
    i++
  }
  // Whole from 10 up, judged on the shown value too: 9.96 KB would read "10.0 KB".
  return `${Math.round(Math.abs(v) * 10) >= 100 || i === 0 ? Math.round(v) : v.toFixed(1)} ${u[i]}`
}

export function fmtDuration(seconds: number | null | undefined): string {
  if (seconds == null || !isFinite(seconds)) return '–'
  const s = Math.round(seconds)
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60 ? `${s % 60}s` : ''}`.trim()
  const h = Math.floor(m / 60)
  if (h < 48) return `${h}h ${m % 60 ? `${m % 60}m` : ''}`.trim()
  return `${Math.floor(h / 24)}d ${h % 24 ? `${h % 24}h` : ''}`.trim()
}

// Intl formatters are slow to build (a long thread formats hundreds of dates and numbers): one per
// language + options, reused. Same output as building a new one each time.
const formatters = new Map<string, Intl.NumberFormat | Intl.DateTimeFormat | Intl.RelativeTimeFormat>()
function cached<T extends Intl.NumberFormat | Intl.DateTimeFormat | Intl.RelativeTimeFormat>(kind: string, lang: string, opts: object | undefined, make: () => T): T {
  const key = `${kind}|${lang}|${opts ? JSON.stringify(opts) : ''}`
  let f = formatters.get(key) as T | undefined
  if (!f) {
    f = make()
    if (formatters.size > 200) formatters.clear()
    formatters.set(key, f)
  }
  return f
}

export function fmtNumber(n: number, lang: string, opts?: Intl.NumberFormatOptions) {
  return cached('n', lang, opts, () => new Intl.NumberFormat(lang, opts)).format(n)
}

export function fmtDate(at: number, lang: string, tz?: string, opts?: Intl.DateTimeFormatOptions) {
  const o: Intl.DateTimeFormatOptions = { dateStyle: 'medium', timeStyle: 'short', timeZone: tz || undefined, ...opts }
  const d = new Date(at * 1000)
  if (Number.isNaN(d.getTime())) return ''          // out of the Date range: format() would throw
  return cached('d', lang, o, () => {
    try {
      return new Intl.DateTimeFormat(lang, o)
    } catch {                                       // a zone this browser does not know (e.g. Factory): its own zone,
      return new Intl.DateTimeFormat(lang, { ...o, timeZone: undefined })   // kept under the asked key (built once)
    }
  }).format(d)
}

/** "3 min ago" / "in 2 h" — `at` in Unix seconds. */
export function fmtRelative(at: number, lang: string, now = Date.now() / 1000): string {
  if (typeof at !== 'number' || !Number.isFinite(at)) return ''   // a damaged date: nothing rather than a crash
  const diff = at - now
  const abs = Math.abs(diff)
  const rtf = cached('r', lang, undefined, () => new Intl.RelativeTimeFormat(lang, { numeric: 'auto', style: 'short' }))
  if (abs < 45) return rtf.format(0, 'second')
  // Each unit is chosen on the rounded value: 59 min 50 s is "1 h", not "60 min".
  const sign = diff < 0 ? -1 : 1
  const units: [number, number, Intl.RelativeTimeFormatUnit][] = [
    [60, 60, 'minute'], [3600, 24, 'hour'], [86400, 30, 'day'], [86400 * 30, 12, 'month']]
  for (const [size, max, unit] of units) {
    const k = Math.round(abs / size)
    if (k < max) return rtf.format(sign * k, unit)
  }
  return rtf.format(sign * Math.round(abs / (86400 * 365)), 'year')
}
