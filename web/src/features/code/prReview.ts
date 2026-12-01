// The JSON of a ```pr-review block (PrReviewBlock). `sha` = the head commit the review was written on: sent with the
// review, so GitHub refuses it when the pull request moved since. A block without it (written before) may not approve.
import type { DraftComment, ReviewEvent } from './prApi'

export type Review = { repo: string; number: number; sha?: string; event: ReviewEvent; summary: string; comments: DraftComment[] }
const EVENTS: ReviewEvent[] = ['COMMENT', 'APPROVE', 'REQUEST_CHANGES']
const REPO_RE = /^[A-Za-z0-9_.-]+\/[A-Za-z0-9_.-]+$/
const SHA_RE = /^[0-9a-f]{40}$/

export function parseReview(code: string): Review | null {
  try {
    const j = JSON.parse(code) as Partial<Review>
    if (typeof j.repo !== 'string' || !REPO_RE.test(j.repo) || !Number.isInteger(j.number)) return null
    const comments = (Array.isArray(j.comments) ? j.comments : [])
      .filter((c): c is DraftComment => !!c && typeof c.path === 'string' && Number.isInteger(c.line) && typeof c.body === 'string' && !!c.body.trim())
      .slice(0, 100)
    const sha = typeof j.sha === 'string' && SHA_RE.test(j.sha) ? j.sha : undefined
    let event = EVENTS.includes(j.event as ReviewEvent) ? (j.event as ReviewEvent) : 'COMMENT'
    if (event === 'APPROVE' && !sha) event = 'COMMENT'
    return { repo: j.repo, number: j.number as number, sha, event, summary: typeof j.summary === 'string' ? j.summary : '', comments }
  } catch {
    return null
  }
}

/** The verdicts offered for a review: no approval without the commit it was written on. */
export const reviewEvents = (r: Review): ReviewEvent[] => (r.sha ? EVENTS : EVENTS.filter((e) => e !== 'APPROVE'))
