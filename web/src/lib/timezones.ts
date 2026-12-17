/** Old names that browsers still report (Chrome: Asia/Calcutta) and that a server without tzdata-legacy refuses
 * (same table as LEGACY_ZONES in server/maxxing/config.py). */
const LEGACY_ZONES: Record<string, string> = {
  'Africa/Asmera': 'Africa/Asmara', 'America/Buenos_Aires': 'America/Argentina/Buenos_Aires',
  'America/Catamarca': 'America/Argentina/Catamarca', 'America/Cordoba': 'America/Argentina/Cordoba',
  'America/Godthab': 'America/Nuuk', 'America/Indianapolis': 'America/Indiana/Indianapolis',
  'America/Jujuy': 'America/Argentina/Jujuy', 'America/Louisville': 'America/Kentucky/Louisville',
  'America/Mendoza': 'America/Argentina/Mendoza', 'Asia/Calcutta': 'Asia/Kolkata', 'Asia/Katmandu': 'Asia/Kathmandu',
  'Asia/Rangoon': 'Asia/Yangon', 'Asia/Saigon': 'Asia/Ho_Chi_Minh', 'Atlantic/Faeroe': 'Atlantic/Faroe',
  'Europe/Kiev': 'Europe/Kyiv', 'Europe/Uzhgorod': 'Europe/Kyiv', 'Europe/Zaporozhye': 'Europe/Kyiv',
  'Pacific/Enderbury': 'Pacific/Kanton', 'Pacific/Ponape': 'Pacific/Pohnpei', 'Pacific/Truk': 'Pacific/Chuuk',
}
export const canonicalTimezone = (z: string) => LEGACY_ZONES[z] || z

export function browserTimezone(): string {
  try {
    return canonicalTimezone(Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC')
  } catch {
    return 'UTC'
  }
}

let cache: { value: string; label: string; hint: string }[] | null = null
let cachedAt = 0
export const timezoneLabel = (z: string) => z.replace(/_/g, ' ')

/** All IANA zones with their current UTC offset (~420 Intl formatters: build it only when the list is shown). Built
 *  again after an hour: the offsets change with daylight saving time, and the app stays open for days. */
export function timezoneOptions() {
  if (cache && Date.now() - cachedAt < 3600_000) return cache
  let zones: string[] = []
  try {
    zones = (Intl as unknown as { supportedValuesOf: (k: string) => string[] }).supportedValuesOf('timeZone')
  } catch {
    zones = ['UTC', 'Europe/London', 'Europe/Paris', 'America/New_York', 'America/Los_Angeles', 'Asia/Tokyo']
  }
  zones = [...new Set(zones.map(canonicalTimezone))].sort()
  if (!zones.includes('UTC')) zones = ['UTC', ...zones]
  const now = new Date()
  cachedAt = now.getTime()
  cache = zones.map((z) => {
    let hint = ''
    try {
      hint = new Intl.DateTimeFormat('en', { timeZone: z, timeZoneName: 'shortOffset' }).formatToParts(now).find((p) => p.type === 'timeZoneName')?.value || ''
    } catch {
      /* ignore */
    }
    return { value: z, label: timezoneLabel(z), hint }
  })
  return cache
}
