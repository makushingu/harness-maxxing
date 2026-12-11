// One message: headers, actions, attachments, body. An HTML body renders in a sandboxed iframe (no script, no
// form, no same origin) with a CSP that blocks every network request: remote images (trackers) only load after
// a click on "Show images".
import * as React from 'react'
import {
  Archive, ArrowLeft, Loader2, Flag, FolderInput, Forward, ImageOff, Inbox, MailOpen, MoreHorizontal, Paperclip, Pencil, Reply, ReplyAll, ShieldAlert, Trash2,
} from 'lucide-react'
import {
  Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, EmptyState, Sensitive, Skeleton, Tooltip, useMask,
  usePresentation,
} from '@/components/ui'
import { errorMessage, isApiError } from '@/lib/api'
import { toast } from '@/components/ui/toast'
import { openFileViewer } from '@/features/files/viewerStore'
import { fmtBytes, fmtDate } from '@/lib/format'
import type { MailAction, MailComposeMode, MailFolder, MailSummary } from '@/lib/types'
import { mailAttachmentUrl, useMailMessage, viewMailAttachments } from '@/lib/queries'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import { SeenByLine, Verified } from './agents'
import { avatarTone, clean, folderIcon, folderLabel, initials, whoFull } from './shared'

/** The workspace is outside the files root (the viewer cannot read the copies): attachments open as before. */
let noViewer = false

function srcdoc(html: string, images: boolean): string {
  const csp = `default-src 'none'; style-src 'unsafe-inline'; font-src data:; img-src data:${images ? ' https: http:' : ''}; media-src data:`
  return `<!doctype html><html><head><meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="${csp}"><base target="_blank">`
    + '<style>html,body{margin:0;background:#fff;color:#111}body{padding:16px;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;overflow-wrap:anywhere}img{max-width:100%;height:auto}table{max-width:100%}pre{white-space:pre-wrap}</style>'
    + `</head><body>${html}</body></html>`
}

/** The HTML body: hidden until the frame has laid it out, then it fades in (no white flash of a half-drawn mail). */
function MailFrame({ title, html }: { title: string; html: string }) {
  const [ready, setReady] = React.useState(false)
  React.useEffect(() => {
    // a frame whose load event was missed still shows
    const h = window.setTimeout(() => setReady(true), 800)
    return () => window.clearTimeout(h)
  }, [])
  return (
    <iframe
      title={title}
      sandbox="allow-popups allow-popups-to-escape-sandbox"
      referrerPolicy="no-referrer"
      srcDoc={html}
      onLoad={() => setReady(true)}
      className={cn('min-h-[24rem] w-full flex-1 transition-opacity duration-200 ease-out', !ready && 'opacity-0')}
    />
  )
}

function IconAction({ label, onClick, children, disabled }: { label: string; onClick: () => void; children: React.ReactNode; disabled?: boolean }) {
  return (
    <Tooltip content={label}>
      <Button variant="ghost" size="icon-sm" onClick={onClick} aria-label={label} disabled={disabled}>
        {children}
      </Button>
    </Tooltip>
  )
}

export function MessageView({ acc, folder, uid, row, folders, currentRole, onBack, onAction, onCompose, composing }: {
  acc: string
  folder: string
  uid: number
  /** this message's row in the list shown, when it is there: its flags are fresher than the message loaded once
   *  (kept, never loaded again: that would mark it read), e.g. flagged from another device or by an agent */
  row?: MailSummary
  folders: MailFolder[]
  currentRole: string | null
  onBack?: () => void
  onAction: (action: MailAction, target?: string) => void
  onCompose: (mode: MailComposeMode) => void
  /** a reply / forward / draft is being prepared (its text is fetched) */
  composing?: boolean
}) {
  const t = useT()
  const lang = useLang()
  const { data: m, isLoading, error } = useMailMessage(acc, folder, uid)
  // "Show images" is for this message only: kept with its address, so the next message never loads them, not even
  // for one render
  const here = `${acc}\n${folder}\n${uid}`
  const [imagesFor, setImagesFor] = React.useState<string | null>(null)
  const images = imagesFor === here
  const presenting = usePresentation()
  // the frame's document is built once per message and image choice, not on every render of the page
  const doc = React.useMemo(() => (m?.html ? srcdoc(m.html, images) : ''), [m?.html, images])
  const mask = useMask()
  const [opening, setOpening] = React.useState<number | null>(null)
  React.useEffect(() => setOpening(null), [uid, folder, acc])
  /** All the attachments of the mail copied where the viewer reads them (one IMAP fetch), opened at `index`, ← / →
   *  between them. Workspace outside the files root: the browser opens or downloads it as before. */
  const openAttachment = (index: number, el: HTMLAnchorElement) => {
    if (!m || opening !== null) return
    const order = m.attachments.map((x) => x.index)
    setOpening(index)
    viewMailAttachments(acc, folder, uid, order)
      .then(({ paths }) => {
        const list = order.map((i) => paths[String(i)]).filter((p): p is string => !!p)
        const path = paths[String(index)]
        if (!path) throw new Error(t('mail.msg.attachmentGone'))
        openFileViewer(path, list)
      })
      .catch((e) => {
        if (isApiError(e, 'outside')) {
          noViewer = true
          const a = document.createElement('a')
          for (const k of ['href', 'target', 'rel', 'download']) {
            const v = el.getAttribute(k)
            if (v !== null) a.setAttribute(k, v)
          }
          a.click()
        } else toast.error(errorMessage(e))
      })
      .finally(() => setOpening(null))
  }

  if (isLoading) {
    return (
      <div className="mx-fade grid gap-3 p-5">
        <Skeleton className="h-6 w-2/3" />
        <Skeleton className="h-4 w-1/3" />
        <Skeleton className="h-64" />
      </div>
    )
  }
  if (error || !m) return <EmptyState className="mx-fade" compact tone="error" title={t('mail.msg.error')} description={error ? errorMessage(error) : undefined} />

  const inTrash = currentRole === 'trash'
  const inJunk = currentRole === 'junk'
  const moveTargets = folders.filter((f) => f.name !== folder)

  const junkAction: MailAction = inTrash || inJunk ? 'inbox' : 'junk'
  const junkLabel = inTrash || inJunk ? t('mail.act.inbox') : t('mail.act.junk')
  const flagged = row ? row.flagged : m.flagged
  const seenBy = row ? row.seen_by : m.seen_by
  const flagAction: MailAction = flagged ? 'unflag' : 'flag'
  const flagLabel = flagged ? t('mail.act.unflag') : t('mail.act.flag')

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {/* a narrow reader (phone, three panes on a small laptop) keeps the main actions and puts the rest under "…" */}
      <div className="@container shrink-0 border-b">
        <div className="flex items-center gap-0.5 px-2 py-1.5">
          {onBack && (
            <Button variant="ghost" size="icon-sm" onClick={onBack} aria-label={t('common.back')}>
              <ArrowLeft />
            </Button>
          )}
          {currentRole === 'drafts' ? (
            <Button size="sm" variant="outline" className="mr-1" onClick={() => onCompose('draft')} loading={composing} data-testid="mail-edit-draft">
              <Pencil /> {t('mail.compose.editDraft')}
            </Button>
          ) : (
            <>
              <IconAction label={t('mail.compose.reply')} onClick={() => onCompose('reply')} disabled={composing}>
                <Reply />
              </IconAction>
              {m.to.length + m.cc.length > 1 && (
                <IconAction label={t('mail.compose.replyAll')} onClick={() => onCompose('replyall')} disabled={composing}>
                  <ReplyAll />
                </IconAction>
              )}
              <IconAction label={t('mail.compose.forward')} onClick={() => onCompose('forward')} disabled={composing}>
                <Forward />
              </IconAction>
            </>
          )}
          <span className="mx-1 h-5 w-px shrink-0 bg-border" />
          {currentRole !== 'archive' && (
            <IconAction label={t('mail.act.archive')} onClick={() => onAction('archive')}>
              <Archive />
            </IconAction>
          )}
          <IconAction label={inTrash || inJunk ? t('mail.act.deleteForever') : t('mail.act.trash')} onClick={() => onAction(inTrash || inJunk ? 'delete' : 'trash')}>
            <Trash2 className={cn((inTrash || inJunk) && 'text-destructive')} />
          </IconAction>
          <div className="hidden items-center gap-0.5 @[26rem]:flex">
            <IconAction label={junkLabel} onClick={() => onAction(junkAction)}>
              {inTrash || inJunk ? <Inbox /> : <ShieldAlert />}
            </IconAction>
            <span className="mx-1 h-5 w-px shrink-0 bg-border" />
            <IconAction label={t('mail.act.unread')} onClick={() => onAction('unseen')}>
              <MailOpen />
            </IconAction>
            <IconAction label={flagLabel} onClick={() => onAction(flagAction)}>
              <Flag className={cn('transition-[color,fill,scale] duration-200', flagged && 'scale-110 fill-amber-400 text-amber-500')} />
            </IconAction>
            <DropdownMenu>
              <Tooltip content={t('mail.act.move')}>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon-sm" aria-label={t('mail.act.move')}>
                    <FolderInput />
                  </Button>
                </DropdownMenuTrigger>
              </Tooltip>
              <DropdownMenuContent align="start" className="max-h-80 overflow-y-auto">
                {moveTargets.map((f) => {
                  const Icon = folderIcon(f)
                  return (
                    <DropdownMenuItem key={f.name} onSelect={() => onAction('move', f.name)}>
                      <Icon /> {f.role ? folderLabel(f, t) : <Sensitive length={6}>{folderLabel(f, t)}</Sensitive>}
                    </DropdownMenuItem>
                  )
                })}
              </DropdownMenuContent>
            </DropdownMenu>
          </div>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button variant="ghost" size="icon-sm" aria-label={t('mail.more')} className="@[26rem]:hidden" data-testid="mail-msg-more">
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="max-h-96 overflow-y-auto">
              <DropdownMenuItem onSelect={() => onAction(junkAction)}>
                {inTrash || inJunk ? <Inbox /> : <ShieldAlert />} {junkLabel}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => onAction('unseen')}>
                <MailOpen /> {t('mail.act.unread')}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => onAction(flagAction)}>
                <Flag /> {flagLabel}
              </DropdownMenuItem>
              {moveTargets.length > 0 && <DropdownMenuSeparator />}
              {moveTargets.map((f) => {
                const Icon = folderIcon(f)
                return (
                  <DropdownMenuItem key={f.name} onSelect={() => onAction('move', f.name)}>
                    <Icon /> {t('mail.moveTo', { folder: f.role ? folderLabel(f, t) : mask(folderLabel(f, t)) })}
                  </DropdownMenuItem>
                )
              })}
            </DropdownMenuContent>
          </DropdownMenu>
        </div>
      </div>

      {/* each message rises softly into place (a new key per message: its toolbar above stays still) */}
      <div key={`${folder}/${uid}`} className="mx-rise flex min-h-0 flex-1 flex-col overflow-y-auto">
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3 px-5 pt-4 pb-3">
          <h2 className="text-lg leading-snug font-semibold break-words">
            <Sensitive length={14}>{m.subject ? <bdi>{clean(m.subject)}</bdi> : t('mail.noSubject')}</Sensitive>
          </h2>
          <div className="flex items-start gap-3">
            <span className={cn('flex size-9 shrink-0 items-center justify-center rounded-full text-xs font-semibold', avatarTone(m.from))}>{presenting ? '•' : initials(m.from)}</span>
            <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-0.5 text-[13px]">
              <div className="flex flex-wrap items-baseline justify-between gap-x-3">
                <span className="flex min-w-0 items-center gap-1.5">
                  <Sensitive length={12}>
                    <span className="truncate font-medium" title={whoFull(m.from)}>
                      <bdi>{clean(m.from.name) || clean(m.from.email)}</bdi>
                      {m.from.name && <span className="ml-1.5 font-normal text-muted-foreground"><bdi>{clean(m.from.email)}</bdi></span>}
                    </span>
                  </Sensitive>
                  <Verified on={m.from_verified} />
                </span>
                {m.date && <span className="shrink-0 text-xs text-muted-foreground">{fmtDate(m.date, lang)}</span>}
              </div>
              {!!m.to.length && (
                <span className="truncate text-muted-foreground">
                  {t('mail.to')} <Sensitive length={10}>{m.to.map((x, i) => <React.Fragment key={i}>{i > 0 && ', '}<bdi>{whoFull(x)}</bdi></React.Fragment>)}</Sensitive>
                </span>
              )}
              {!!m.cc.length && (
                <span className="truncate text-muted-foreground">
                  {t('mail.cc')} <Sensitive length={10}>{m.cc.map((x, i) => <React.Fragment key={i}>{i > 0 && ', '}<bdi>{whoFull(x)}</bdi></React.Fragment>)}</Sensitive>
                </span>
              )}
            </div>
          </div>
          <SeenByLine list={seenBy} />
          {!!m.attachments.length && (
            <div className="flex flex-wrap gap-2">
              {m.attachments.map((a, i) => {
                const viewable = (a.content_type.startsWith('image/') && a.content_type !== 'image/svg+xml') || a.content_type === 'application/pdf'
                return (
                  <a
                    key={a.index}
                    href={mailAttachmentUrl(acc, folder, uid, a.index, viewable)}
                    target={viewable ? '_blank' : undefined}
                    rel="noopener noreferrer"
                    download={viewable ? undefined : clean(a.filename) || 'attachment'}
                    onClick={(e) => {
                      // a plain click opens the file viewer (every kind it reads, like a file of a conversation);
                      // ctrl / middle click keeps the browser's own open or download
                      if (noViewer || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.button !== 0) return
                      e.preventDefault()
                      openAttachment(a.index, e.currentTarget)
                    }}
                    aria-busy={opening === a.index || undefined}
                    data-testid="mail-attachment"
                    className="mx-rise flex max-w-64 items-center gap-2 rounded-lg border bg-card px-2.5 py-1.5 text-xs transition-colors hover:bg-muted pointer-coarse:min-h-10"
                    style={{ '--i': Math.min(i + 3, 10) } as React.CSSProperties}
                  >
                    {opening === a.index ? <Loader2 className="size-3.5 shrink-0 animate-spin text-muted-foreground" /> : <Paperclip className="size-3.5 shrink-0 text-muted-foreground" />}
                    <span className="min-w-0 truncate" title={presenting ? undefined : clean(a.filename)}>
                      <Sensitive length={8}><bdi>{clean(a.filename)}</bdi></Sensitive>
                    </span>
                    <span className="shrink-0 text-muted-foreground">{fmtBytes(a.size)}</span>
                  </a>
                )
              })}
            </div>
          )}
          {!!m.attachments_more && <p className="text-xs text-muted-foreground">{t('mail.msg.moreParts', { count: m.attachments_more })}</p>}
          {m.html && m.remote_images && !images && (
            <div className="mx-unfold flex items-center gap-2 rounded-lg bg-muted px-3 py-2 text-xs text-muted-foreground">
              <ImageOff className="size-4 shrink-0" />
              <span className="flex-1">{t('mail.msg.imagesBlocked')}</span>
              <Button size="sm" variant="outline" onClick={() => setImagesFor(here)}>
                {t('mail.msg.showImages')}
              </Button>
            </div>
          )}
        </div>
        {presenting ? (
          <Sensitive block className="mx-5 mb-6 min-h-40">{null}</Sensitive>
        ) : m.html ? (
          <div className="mx-3 mb-3 flex min-h-[24rem] flex-1 overflow-hidden rounded-lg border bg-white">
            <MailFrame key={`${acc}/${folder}/${uid}-${images}`} title={clean(m.subject) || 'message'} html={doc} />
          </div>
        ) : (
          <pre className="px-5 pb-6 font-sans text-sm leading-relaxed break-words whitespace-pre-wrap">{m.text || t('mail.msg.empty')}</pre>
        )}
      </div>
    </div>
  )
}
