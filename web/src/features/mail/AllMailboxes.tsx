// "All mailboxes" (?a=*): the newest mails of every mailbox, read from the cache of the last checks (GET /api/mail/all,
// not live: Refresh checks them all). A click opens the message in its own mailbox and folder.
import { Mail, Paperclip } from 'lucide-react'
import { Badge, Button, EmptyState, Sensitive, Skeleton } from '@/components/ui'
import { errorMessage } from '@/lib/api'
import { useMailAll } from '@/lib/queries'
import type { MailAccount, MailAllRow } from '@/lib/types'
import { cn } from '@/lib/utils'
import { rise, useEnter } from '@/lib/presence'
import { useLang, useT } from '@/i18n'
import { SeenByAvatars, Verified } from './agents'
import { clean, shortDate, who } from './shared'

export function AllMailboxes({ accounts, onOpen }: { accounts: MailAccount[]; onOpen: (r: MailAllRow) => void }) {
  const t = useT()
  const lang = useLang()
  const { data, isLoading, error, refetch } = useMailAll()
  const label = new Map(accounts.map((a) => [a.id, a.label || a.address]))
  const rows = data?.messages || []
  // the rows rise in, staggered, when the list arrives (each time the view opens)
  const intro = useEnter(!isLoading, 900)
  if (isLoading) {
    return (
      <div className="mx-fade grid gap-2 p-3">
        {Array.from({ length: 8 }, (_, i) => (
          <Skeleton key={i} className="h-14" />
        ))}
      </div>
    )
  }
  if (error) {
    return <EmptyState className="mx-fade" compact tone="error" title={t('mail.listError')} description={errorMessage(error)} action={<Button variant="outline" size="sm" onClick={() => refetch()}>{t('common.retry')}</Button>} />
  }
  if (!rows.length) {
    // not checked yet, checked and empty, or a check that failed: each said as it is
    const checks = Object.entries(data?.checks || {})
    const failed = checks.filter(([, c]) => c && !c.ok).map(([id, c]) => `${label.get(id) || id}: ${c!.error}`)
    const desc = failed.length ? t('mail.all.emptyFailed', { errors: failed.join(' · ') }) : checks.some(([, c]) => c?.ok) ? t('mail.all.emptyChecked') : t('mail.all.emptyDesc')
    return <EmptyState className="mx-fade" compact icon={Mail} title={t('mail.all.empty')} description={desc} />
  }
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <ul className="mx-auto max-w-4xl" data-testid="mail-all">
        {rows.map((m, i) => (
          <li
            key={`${m.account}/${m.folder}/${m.uid}`}
            style={rise(intro, i).style}
            className={cn(rise(intro, i).className, 'relative flex cursor-pointer items-start gap-2.5 border-b px-4 py-2.5 transition-colors outline-none hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset')}
            onClick={() => onOpen(m)}
            tabIndex={0}
            onKeyDown={(e) => {
              if (e.key !== 'Enter' && e.key !== ' ') return
              e.preventDefault()
              onOpen(m)
            }}
            data-testid="mail-all-row"
          >
            {!m.seen && <span className="absolute top-4 left-1.5 size-1.5 rounded-full bg-primary" aria-label={t('mail.unread')} />}
            <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-0.5">
              <div className="flex items-baseline gap-2">
                <span className={cn('min-w-0 truncate text-[13px]', !m.seen ? 'font-semibold' : 'text-foreground/90')}>
                  <Sensitive length={8}>{who(m.from) ? <bdi>{who(m.from)}</bdi> : t('mail.unknownSender')}</Sensitive>
                </span>
                <Verified on={m.from_verified} className="self-center" />
                <span className="flex-1" />
                <SeenByAvatars list={m.seen_by} className="self-center" />
                {m.attachments && <Paperclip className="size-3 shrink-0 self-center text-muted-foreground" />}
                <Badge variant="muted" className="max-w-40 shrink-0 self-center truncate px-1.5 py-0 text-[10px] font-normal max-sm:max-w-24">
                  <Sensitive length={6}>{label.get(m.account) || m.address}</Sensitive>
                </Badge>
                <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">{shortDate(m.date, lang)}</span>
              </div>
              <span className={cn('truncate text-[13px]', !m.seen ? 'font-medium' : 'text-muted-foreground')}>
                <Sensitive length={10}>{m.subject ? <bdi>{clean(m.subject)}</bdi> : t('mail.noSubject')}</Sensitive>
              </span>
              {m.snippet && (
                <span className="truncate text-xs text-muted-foreground">
                  <Sensitive length={14}><bdi>{clean(m.snippet)}</bdi></Sensitive>
                </span>
              )}
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}
