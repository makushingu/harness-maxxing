// A review request of an agent (`maxxing agents ask`): its question, the files to look at (thumbnails, players, text
// excerpts) and its answer buttons with a comment box. The answer starts a new run of the agent. Shown in the
// agent's thread and in Notifications.
import * as React from 'react'
import { Check, Clock, X } from 'lucide-react'
import { useAnswerReview } from '@/lib/queries'
import { useT } from '@/i18n'
import { cn } from '@/lib/utils'
import { Button, Sensitive, Textarea } from '@/components/ui'
import { AttachmentStrip } from '@/pages/sessions/Items'

export type ReviewView = {
  id: string
  question: string
  files?: string[]
  excerpts?: Record<string, string>
  options?: string[]
  status?: string
  choice?: string | null
  comment?: string | null
}

const baseName = (p: string) => p.split('/').pop() || p

export function ReviewCard({ path, r, compact, showQuestion = true }: { path: string; r: ReviewView; compact?: boolean; showQuestion?: boolean }) {
  const t = useT()
  const answer = useAnswerReview()
  const [comment, setComment] = React.useState('')
  const [busy, setBusy] = React.useState<string | null>(null)
  const options = r.options?.length ? r.options : ['Approve', 'Redo']
  const pending = (r.status || 'pending') === 'pending'
  const excerpts = Object.entries(r.excerpts || {})
  const send = (option: string) => {
    setBusy(option)
    answer.mutate({ path, id: r.id, option, comment: comment.trim() }, { onSettled: () => setBusy(null), onSuccess: () => setComment('') })
  }
  return (
    <div className="grid min-w-0 gap-2" data-testid="agent-review" data-status={r.status || 'pending'}>
      {showQuestion && (
        <p className={cn('[overflow-wrap:anywhere] whitespace-pre-line', compact ? 'text-[13px]' : 'text-sm')}>
          <Sensitive>{r.question}</Sensitive>
        </p>
      )}
      {!!r.files?.length && <AttachmentStrip paths={r.files} className="justify-start" />}
      {excerpts.map(([f, text]) => (
        <figure key={f} className="grid gap-1 rounded-lg border bg-card px-2.5 py-2">
          <figcaption className="truncate text-[11px] text-muted-foreground">{baseName(f)}</figcaption>
          <pre className={cn('overflow-hidden font-sans text-xs whitespace-pre-wrap [overflow-wrap:anywhere]', compact ? 'line-clamp-4' : 'line-clamp-10')}>
            <Sensitive>{text}</Sensitive>
          </pre>
        </figure>
      ))}
      {pending ? (
        <>
          <Textarea
            minRows={1}
            maxRows={6}
            value={comment}
            onChange={(e) => setComment(e.target.value)}
            placeholder={t('agents.review.comment')}
            className="text-sm"
            data-testid="agent-review-comment"
          />
          <span className="flex flex-wrap items-center gap-1.5">
            {options.map((o, i) => (
              <Button
                key={o}
                size="sm"
                variant={i === 0 ? 'default' : 'outline'}
                className="md:h-7 md:px-2.5 md:text-xs"
                loading={busy === o}
                disabled={!!busy}
                onClick={() => send(o)}
                data-option={o}
              >
                {i === 0 && <Check className="size-3.5" />} {o}
              </Button>
            ))}
          </span>
        </>
      ) : (
        <span className="flex flex-wrap items-center gap-1 text-[11px] text-muted-foreground" data-testid="agent-review-done">
          {r.status === 'answered' ? <Check className="size-3" /> : r.status === 'expired' ? <Clock className="size-3" /> : <X className="size-3" />}
          {r.status === 'answered'
            ? t('agents.review.answered', { choice: r.choice || '' })
            : r.status === 'expired'
              ? t('agents.review.expired')
              : t('agents.review.cancelled')}
          {r.status === 'answered' && r.comment && (
            <span className="[overflow-wrap:anywhere]">
              · <Sensitive>{r.comment}</Sensitive>
            </span>
          )}
        </span>
      )}
    </div>
  )
}
