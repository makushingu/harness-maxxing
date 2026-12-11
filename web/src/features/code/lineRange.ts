import type { DiffLine } from './api'

/** "12" / "12-18" for diff lines: their new numbers (added and context lines), else the old ones of removed lines -
 *  never the two mixed (removed 40-49 then added 30-31 gave "40-31") - from the smallest to the largest. */
export function lineRange(lines: DiffLine[]): string {
  const pick = (k: 'n' | 'o') => lines.map((l) => l[k]).filter((x): x is number => x != null)
  const nums = pick('n').length ? pick('n') : pick('o')
  if (!nums.length) return ''
  const lo = Math.min(...nums), hi = Math.max(...nums)
  return lo === hi ? `${lo}` : `${lo}-${hi}`
}
