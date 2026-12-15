// Writing a message: new, reply, reply all, forward, or a draft opened again. Plain text; the signature of the
// mailbox is already in the text it starts with, so what is sent is what is shown. Sending goes through the SMTP
// server of the mailbox, capped per day (`send_per_day`) and per message (20 recipients): not a bulk sender.
import * as React from 'react'
import { useBlocker } from 'react-router'
import { FileText, Paperclip, Send, Trash2, X } from 'lucide-react'
import { Button, Dialog, DialogContent, DialogDescription, DialogTitle, Input, Select, Textarea } from '@/components/ui'
import { toast } from '@/components/ui/toast'
import { confirm } from '@/components/ui/alert-dialog'
import { errorMessage, isApiError } from '@/lib/api'
import { fmtBytes } from '@/lib/format'
import type { MailAccount, MailAttachment, MailComposeMode, MailDraft } from '@/lib/types'
import { fetchMailCompose, useMailSaveDraft, useMailSend } from '@/lib/queries'
import { busyEnd, busyStart } from '@/lib/busy'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { forgetCompose, forgetReply, holdCompose, newSlot, rememberReply, saveCompose, saveFiles } from './localDraft'

export type ComposeInit = {
  mode: 'new' | MailComposeMode
  acc: string
  to: string[]
  cc: string[]
  bcc: string[]
  subject: string
  text: string
  in_reply_to?: string
  references?: string
  /** the message replied to (flagged "answered" once sent) */
  reply?: { folder: string; uid: number }
  /** the mailbox of `reply` when it is not `acc` above (a kept copy whose From was changed) */
  replyAcc?: string
  /** attachments taken from an existing message (forward, or a draft opened again); `acc` when not `acc` above.
   *  `unread`: the draft this dialog saved could not be read back yet: its attachments are its parts from `skip` on,
   *  in the order `order` (the indexes `kept` had in the previous draft); they are read before the next send or save */
  source?: { folder: string; uid: number; attachments: MailAttachment[]; acc?: string; unread?: { skip: number; order: number[] } }
  /** the draft this message replaces (dropped once sent or saved again); `acc` when not `acc` above */
  draft?: { folder: string; uid: number; acc?: string }
  /** the slot of the kept copy this message was opened from (localDraft.ts); a new one when absent */
  slot?: string
  /** a message this browser kept (localStorage + IndexedDB) and opens again after a reload */
  restored?: { showCc: boolean; kept: MailAttachment[]; files: File[] }
}

const MAX_RECIPIENTS = 20
const MAX_TOTAL = 25 * 1024 * 1024

export const signatureBlock = (a: MailAccount | undefined) => (a?.signature?.trim() ? `\n\n-- \n${a.signature.trim()}` : '')

/** The addresses of a To / Cc / Bcc field: cut at a comma, a semicolon or a line break, but not inside a quoted name
 *  or <...> (`"Doe, John" <j@x.com>` is one recipient). */
const split = (s: string) => {
  const out: string[] = []
  let cur = ''
  let quoted = false
  let angle = false
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (quoted && c === '\\' && i + 1 < s.length) {
      cur += c + s[++i]
      continue
    }
    if (c === '"' && !angle) quoted = !quoted
    else if (c === '<' && !quoted) angle = true
    else if (c === '>' && !quoted) angle = false
    else if (!quoted && !angle && (c === ',' || c === ';' || c === '\n')) {
      out.push(cur)
      cur = ''
      continue
    }
    cur += c
  }
  out.push(cur)
  return out.map((x) => x.trim()).filter(Boolean)
}
const join = (a: string[]) => a.join(', ')

/** A file's key among the ones picked: removing one does not change the others' (their chip does not pop again). */
const fileKey = (files: File[], i: number) => {
  const id = (f: File) => `${f.name}:${f.size}:${f.lastModified}`
  return `f${id(files[i])}:${files.slice(0, i).filter((f) => id(f) === id(files[i])).length}`
}

function Field({ label, children, extra }: { label: string; children: React.ReactNode; extra?: React.ReactNode }) {
  return (
    <label className="flex items-center gap-2 border-b py-1.5 text-[13px]">
      <span className="w-14 shrink-0 text-muted-foreground">{label}</span>
      <span className="min-w-0 flex-1">{children}</span>
      {extra}
    </label>
  )
}

const bare = 'h-8 border-0 bg-transparent px-0 shadow-none focus-visible:ring-0 dark:bg-transparent'

export function Compose({ init, accounts, onClose }: { init: ComposeInit; accounts: MailAccount[]; onClose: () => void }) {
  const t = useT()
  const [acc, setAcc] = React.useState(init.acc)
  const [to, setTo] = React.useState(join(init.to))
  const [cc, setCc] = React.useState(join(init.cc))
  const [bcc, setBcc] = React.useState(join(init.bcc))
  const [showCc, setShowCc] = React.useState(init.restored ? init.restored.showCc : !!(init.cc.length || init.bcc.length))
  const [subject, setSubject] = React.useState(init.subject)
  const [text, setText] = React.useState(init.text)
  // attachments read from a message on the server (`source`): the forwarded one, the draft opened again, or the
  // draft this dialog saved last (a saved file lives in that draft from then on)
  const [source, setSource] = React.useState(init.source ? { ...init.source, acc: init.source.acc || init.acc } : undefined)
  const [kept, setKept] = React.useState<MailAttachment[]>(init.restored ? init.restored.kept : init.source?.attachments || [])
  const [files, setFiles] = React.useState<File[]>(init.restored?.files || [])
  const [draft, setDraft] = React.useState(init.draft ? { ...init.draft, acc: init.draft.acc || init.acc } : undefined)
  const [error, setError] = React.useState<string | null>(null)
  // the server could not tell whether the last send went out: sending again asks first
  const [unsure, setUnsure] = React.useState(false)
  const fileInput = React.useRef<HTMLInputElement>(null)
  const body = React.useRef<HTMLTextAreaElement>(null)
  const account = accounts.find((a) => a.id === acc)
  const send = useMailSend(acc)
  const save = useMailSaveDraft(acc)
  // one send or save at a time: the state of the mutations lags one render behind a fast double Ctrl+Enter
  const inFlight = React.useRef(false)
  // the drafts read around a save (before: a draft not read back yet; after: the new one) count as the save
  const [reading, setReading] = React.useState(false)
  const busy = send.isPending || save.isPending || reading
  // what is typed during a send would be lost (the dialog closes once it went): the fields wait for it
  const sending = send.isPending
  const [dirty, setDirty] = React.useState(!!init.restored)
  // counts the user's changes: a save only marks the message clean if nothing changed while it ran
  const edits = React.useRef(0)
  const closed = React.useRef(false)
  // the mailbox of the message replied to: a From changed to another mailbox drops the reply (never flag a mail of
  // the other mailbox "answered")
  const replyAcc = init.replyAcc || init.acc

  const toInput = React.useRef<HTMLInputElement>(null)
  // a new message or a forward starts in To; a reply or a draft in the text, above the quoted message
  const focusFirst = (e: Event) => {
    e.preventDefault()
    if (init.mode === 'new' || init.mode === 'forward' || !split(join(init.to)).length) {
      toInput.current?.focus()
      return
    }
    const el = body.current
    if (!el) return
    el.focus()
    const end = init.mode === 'draft' || init.restored ? el.value.search(/\n\n-- \n|\n\n[^\n]*:\n>|$/) : 0
    el.setSelectionRange(end, end)
    el.scrollTop = 0
  }

  const recipients = split(to).length + split(cc).length + split(bcc).length
  const total = kept.reduce((n, a) => n + a.size, 0) + files.reduce((n, f) => n + f.size, 0)
  const left = account?.send_per_day != null ? Math.max(0, account.send_per_day - (account.sent_today || 0)) : null

  const build = (src = source, att = kept): MailDraft => ({
    to: split(to),
    cc: showCc ? split(cc) : [],
    bcc: showCc ? split(bcc) : [],
    subject,
    text,
    in_reply_to: init.in_reply_to,
    references: init.references,
    // the message replied to is in the mailbox the dialog was opened from
    reply: acc === replyAcc ? init.reply : undefined,
    forward: src && att.length && acc === src.acc ? { folder: src.folder, uid: src.uid, indexes: att.map((a) => a.index) } : undefined,
    draft: draft && acc === draft.acc ? { folder: draft.folder, uid: draft.uid } : undefined,
  })

  // ---- the copy kept in this browser (a reload, a closed tab or Back does not lose the message)
  // its own slot: another tab's message is never written over nor forgotten from here
  const [slot] = React.useState(() => init.slot ?? newSlot())
  const snapshot = React.useRef<() => void>(() => {})
  snapshot.current = () => {
    if (closed.current || !dirty) return
    saveCompose(slot, {
      mode: init.mode, acc, to: split(to), cc: split(cc), bcc: split(bcc), subject, text,
      in_reply_to: init.in_reply_to, references: init.references, reply: init.reply, replyAcc, source, draft,
      showCc, kept, files: files.length,
    })
  }
  React.useEffect(() => {
    if (!dirty) return
    const id = window.setTimeout(() => snapshot.current(), 400)
    return () => window.clearTimeout(id)
  }, [dirty, acc, to, cc, bcc, showCc, subject, text, kept, source, draft])
  React.useEffect(() => {
    if (dirty && !closed.current) void saveFiles(slot, files)
  }, [slot, dirty, files])
  // while the dialog is open, other tabs leave its kept copy alone; a kept copy another tab opened first is left to it
  React.useEffect(
    () =>
      holdCompose(slot, init.slot !== undefined, () => {
        closed.current = true
        onClose()
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [slot],
  )
  React.useEffect(() => {
    const flush = () => snapshot.current()
    window.addEventListener('pagehide', flush)
    return () => {
      window.removeEventListener('pagehide', flush)
      flush()
    }
  }, [])
  // leaving with unsaved text: the browser asks on a reload / tab close, the app on a link to another page; the
  // update reload waits until the dialog is closed
  React.useEffect(() => {
    if (!dirty) return
    const h = (e: BeforeUnloadEvent) => {
      e.preventDefault()
      e.returnValue = ''
    }
    window.addEventListener('beforeunload', h)
    busyStart()
    return () => {
      window.removeEventListener('beforeunload', h)
      busyEnd()
    }
  }, [dirty])
  const blocker = useBlocker(
    React.useCallback(
      ({ currentLocation: a, nextLocation: b }: { currentLocation: { pathname: string }; nextLocation: { pathname: string } }) => dirty && a.pathname !== b.pathname,
      [dirty],
    ),
  )
  const tRef = React.useRef(t)
  tRef.current = t
  React.useEffect(() => {
    if (blocker.state !== 'blocked') return
    let live = true
    void confirm({
      title: tRef.current('mail.compose.leaveTitle'),
      description: tRef.current('mail.compose.leaveConfirm'),
      confirmText: tRef.current('mail.compose.leaveAction'),
    }).then((ok) => {
      if (live) ok ? blocker.proceed() : blocker.reset()
    })
    return () => {
      live = false
    }
  }, [blocker])

  /** The dialog is done with this message (sent, saved and closed, or thrown away): no copy stays in the browser. */
  const [open, setOpen] = React.useState(true)
  const closing = React.useRef(0)
  React.useEffect(() => () => window.clearTimeout(closing.current), [])
  const finish = () => {
    closed.current = true
    forgetCompose(slot)
    // the dialog plays its closing animation (sheet down / fade), then the page drops it; nothing is sent or saved
    // again meanwhile (Ctrl+Enter still reaches the closing dialog)
    setOpen(false)
    closing.current = window.setTimeout(onClose, 200)
  }

  // A draft saved by this dialog whose re-read failed (mailbox busy, network): its attachments are read now. Returns
  // what to forward, or null (error shown) when it still cannot be read: never point at the draft the save dropped.
  const readSource = async (): Promise<{ src: typeof source; att: MailAttachment[] } | null> => {
    const u = source?.unread
    if (!source || !u || !kept.length || acc !== source.acc) return { src: source, att: kept }
    try {
      const c = await fetchMailCompose(source.acc!, 'draft', source.folder, source.uid)
      const att = kept.map((k) => c.attachments[u.skip + u.order.indexOf(k.index)]).filter(Boolean)
      if (att.length !== kept.length || kept.some((k) => !u.order.includes(k.index))) throw new Error('mismatch')
      const src = { folder: source.folder, uid: source.uid, attachments: c.attachments, acc: source.acc }
      setSource(src)
      setKept(att)
      return { src, att }
    } catch (e) {
      setError(isApiError(e, 'mail_busy') ? t('mail.busy') : t('mail.compose.unreadDraft'))
      return null
    }
  }

  // A send or save in flight holds the page busy (no update reload). TanStack Query skips the onSettled given to
  // mutate() once this dialog is gone (New message, Reply while sending): the hold is given back at unmount instead.
  const held = React.useRef(0)
  const hold = () => {
    held.current++
    busyStart()
  }
  const release = () => {
    if (held.current <= 0) return
    held.current--
    busyEnd()
  }
  React.useEffect(
    () => () => {
      while (held.current > 0) release()
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  )

  const doSend = async () => {
    if (closed.current || inFlight.current || busy) return
    setError(null)
    if (!recipients) return setError(t('mail.compose.noRecipient'))
    if (recipients > MAX_RECIPIENTS) return setError(t('mail.compose.tooMany', { max: MAX_RECIPIENTS }))
    if (total > MAX_TOTAL) return setError(t('mail.compose.tooLarge'))
    const sendText = t('mail.compose.send')
    if (unsure && !(await confirm({ title: sendText, description: t('mail.compose.resendConfirm'), confirmText: sendText }))) return
    if (!subject.trim() && !(await confirm({ title: t('mail.compose.noSubjectConfirm'), confirmText: sendText }))) return
    if (closed.current || inFlight.current) return
    inFlight.current = true
    hold()
    const sent = draft
    setReading(true)
    const ready = await readSource()
    setReading(false)
    if (!ready) {
      inFlight.current = false
      release()
      return
    }
    send.mutate(
      { draft: build(ready.src, ready.att), files },
      {
        onSuccess: (r) => {
          if (sent) forgetReply(sent.acc, sent)
          toast.success(r.refused.length ? t('mail.compose.sentPartly', { list: r.refused.join(', ') }) : t('mail.compose.sent'))
          finish()
        },
        onError: (e) => {
          // the connection dropped after the message was handed over: it probably left, never send it again by itself
          if (isApiError(e, 'sent_unknown')) {
            setUnsure(true)
            setError(t('mail.compose.sentUnknown'))
          } else if (isApiError(e, 'mail_busy')) setError(t('mail.busy'))
          else setError(errorMessage(e))
        },
        onSettled: () => {
          inFlight.current = false
          release()
        },
      },
    )
  }
  const doSave = async (close: boolean) => {
    if (closed.current || inFlight.current || busy) return
    setError(null)
    inFlight.current = true
    hold()
    const previous = draft && draft.acc === acc ? draft : undefined
    const done = () => {
      setReading(false)
      inFlight.current = false
      release()
    }
    setReading(true)
    const ready = await readSource()
    if (!ready) return done()
    const saved = files
    const keptSaved = ready.att
    const forwarded = !!build(ready.src, ready.att).forward
    const at = edits.current
    save.mutate(
      { draft: build(ready.src, ready.att), files },
      {
        // Send and Save stay off until the new draft is read back (or given up): they must not point at the old one
        onSuccess: async (r) => {
          try {
            await afterSave(r)
          } finally {
            done()
          }
        },
        onError: (e) => {
          setError(isApiError(e, 'mail_busy') ? t('mail.busy') : errorMessage(e))
          done()
        },
      },
    )
    async function afterSave(r: { folder: string; uid: number }) {
      const next = { folder: r.folder, uid: r.uid, acc }
      setDraft(next)
      if (init.reply && acc === replyAcc && r.uid) rememberReply(acc, next, init.reply, previous)
      // every attachment is in the new draft now (the files sent first, then the kept ones read from `source`):
      // read them from there from now on, the previous draft is gone. Without its uid (no UIDPLUS) the new files
      // stay here and go again with the next save or the send.
      if (r.uid) {
        let c: Awaited<ReturnType<typeof fetchMailCompose>> | null = null
        for (const wait of [0, 700, 2000]) {
          if (wait) await new Promise((w) => window.setTimeout(w, wait))
          try {
            c = await fetchMailCompose(acc, 'draft', r.folder, r.uid)
            break
          } catch {
            /* mailbox busy, network: try again */
          }
        }
        if (c) {
          const got = c.attachments
          setSource({ folder: r.folder, uid: r.uid, attachments: got, acc })
          setKept(got)
          setFiles((f) => f.filter((x) => !saved.includes(x)))
        } else if (forwarded) {
          // the kept attachments now live in the new draft only: read them from it before the next send or save
          setSource({ folder: r.folder, uid: r.uid, attachments: [], acc, unread: { skip: saved.length, order: keptSaved.map((k) => k.index) } })
        }
      }
      // something typed while the save ran is in neither the saved draft nor anywhere else: stay dirty, the local
      // copy keeps it
      if (edits.current !== at) {
        if (!close) toast.success(t('mail.compose.saved'))
        return
      }
      setDirty(false)
      forgetCompose(slot)
      if (close) finish()
      else toast.success(t('mail.compose.saved'))
    }
  }
  const tryClose = async () => {
    if (closed.current || busy || inFlight.current) return
    if (dirty && !(await confirm({ title: t('mail.compose.discard'), description: t('mail.compose.discardConfirm'), confirmText: t('common.close') }))) return
    finish()
  }
  const touch = <T,>(set: (v: T) => void) => (v: T) => {
    edits.current++
    setDirty(true)
    set(v)
  }
  // the attachments taken from a message are read from its mailbox: another From cannot send them, so they leave
  // the message (asked first) rather than stay shown and be dropped at the send
  const changeFrom = async (v: string) => {
    if (v === acc) return
    const drops = !!source && kept.length > 0 && v !== source.acc
    if (drops && !(await confirm({ title: t('mail.compose.from'), description: t('mail.compose.fromDropsFiles', { count: kept.length }), confirmText: t('common.change') }))) return
    if (closed.current) return
    if (drops) setKept([])
    touch(setAcc)(v)
  }

  const title = { new: t('mail.compose.new'), reply: t('mail.compose.reply'), replyall: t('mail.compose.reply'), forward: t('mail.compose.forward'), draft: t('mail.compose.draft') }[init.mode]

  return (
    <Dialog open={open} onOpenChange={(o) => !o && open && tryClose()}>
      <DialogContent
        className="gap-0 md:max-w-3xl md:p-0"
        onInteractOutside={(e) => e.preventDefault()}
        onOpenAutoFocus={focusFirst}
        onKeyDown={(e) => {
          if ((e.ctrlKey || e.metaKey) && e.key === 'Enter') {
            e.preventDefault()
            doSend()
          }
        }}
        data-testid="mail-compose"
      >
        <div className="flex items-center gap-2 px-1 pb-2 md:border-b md:px-5 md:py-3">
          <DialogTitle className="flex-1 text-base">{title}</DialogTitle>
          <DialogDescription className="sr-only">{t('mail.compose.desc')}</DialogDescription>
        </div>
        <div className="flex min-h-0 flex-1 flex-col px-1 md:px-5">
          {accounts.length > 1 && (
            <Field label={t('mail.compose.from')}>
              <Select
                className="h-8 border-0 px-0 shadow-none"
                aria-label={t('mail.compose.from')}
                value={acc}
                disabled={busy}
                onValueChange={(v) => void changeFrom(v)}
                options={accounts.map((a) => ({ value: a.id, label: a.name ? `${a.name} <${a.address}>` : a.address }))}
              />
            </Field>
          )}
          <Field
            label={t('mail.to')}
            extra={
              !showCc && (
                <button type="button" className="relative text-xs text-muted-foreground hover:text-foreground before:absolute before:-inset-3 before:content-['']" onClick={() => setShowCc(true)}>
                  {t('mail.compose.ccBcc')}
                </button>
              )
            }
          >
            <Input ref={toInput} className={bare} value={to} readOnly={sending} onChange={(e) => touch(setTo)(e.target.value)} aria-label={t('mail.to')} placeholder="name@example.com" />
          </Field>
          {showCc && (
            <div className="mx-unfold">
              <Field label={t('mail.cc')}>
                <Input className={bare} value={cc} readOnly={sending} onChange={(e) => touch(setCc)(e.target.value)} aria-label={t('mail.cc')} />
              </Field>
              <Field label={t('mail.compose.bcc')}>
                <Input className={bare} value={bcc} readOnly={sending} onChange={(e) => touch(setBcc)(e.target.value)} aria-label={t('mail.compose.bcc')} />
              </Field>
            </div>
          )}
          <Field label={t('mail.compose.subject')}>
            <Input className={cn(bare, 'font-medium')} value={subject} readOnly={sending} onChange={(e) => touch(setSubject)(e.target.value)} aria-label={t('mail.compose.subject')} />
          </Field>
          <Textarea
            ref={body}
            className="mt-2 min-h-[14rem] flex-1 resize-none border-0 px-0 font-sans text-sm leading-relaxed shadow-none focus-visible:ring-0 dark:bg-transparent"
            autosize
            minRows={10}
            maxRows={22}
            value={text}
            readOnly={sending}
            onChange={(e) => touch(setText)(e.target.value)}
            aria-label={t('mail.compose.body')}
          />
          {(kept.length > 0 || files.length > 0) && (
            <div className="mx-unfold flex flex-wrap gap-2 py-2">
              {kept.map((a) => (
                <span key={`k${a.index}`} className="mx-pop flex max-w-64 items-center gap-1.5 rounded-lg border bg-card px-2 py-1 text-xs">
                  <Paperclip className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate">{a.filename}</span>
                  <span className="shrink-0 text-muted-foreground">{fmtBytes(a.size)}</span>
                  <button type="button" aria-label={t('common.remove')} disabled={busy} onClick={() => touch(setKept)(kept.filter((x) => x.index !== a.index))} className="relative text-muted-foreground hover:text-foreground pointer-coarse:before:absolute pointer-coarse:before:-inset-3.5 pointer-coarse:before:content-['']">
                    <X className="size-3.5" />
                  </button>
                </span>
              ))}
              {files.map((f, i) => (
                <span key={fileKey(files, i)} className="mx-pop flex max-w-64 items-center gap-1.5 rounded-lg border bg-card px-2 py-1 text-xs">
                  <Paperclip className="size-3.5 shrink-0 text-muted-foreground" />
                  <span className="truncate">{f.name}</span>
                  <span className="shrink-0 text-muted-foreground">{fmtBytes(f.size)}</span>
                  <button type="button" aria-label={t('common.remove')} disabled={busy} onClick={() => touch(setFiles)(files.filter((_, j) => j !== i))} className="relative text-muted-foreground hover:text-foreground pointer-coarse:before:absolute pointer-coarse:before:-inset-3.5 pointer-coarse:before:content-['']">
                    <X className="size-3.5" />
                  </button>
                </span>
              ))}
            </div>
          )}
          {error && <p className="mx-unfold py-2 text-xs text-destructive" role="alert">{error}</p>}
        </div>
        <div className="flex items-center gap-2 px-1 pt-3 md:border-t md:px-5 md:py-3">
          <Button onClick={doSend} disabled={busy} data-testid="mail-send">
            <Send /> {send.isPending ? t('mail.compose.sending') : t('mail.compose.send')}
          </Button>
          <Button variant="ghost" size="icon" onClick={() => fileInput.current?.click()} aria-label={t('mail.compose.attach')} title={t('mail.compose.attach')} disabled={busy}>
            <Paperclip />
          </Button>
          <input
            ref={fileInput}
            type="file"
            multiple
            hidden
            onChange={(e) => {
              const picked = Array.from(e.target.files || [])
              if (picked.length) touch(setFiles)([...files, ...picked])
              e.target.value = ''
            }}
          />
          <Button variant="ghost" size="sm" onClick={() => doSave(false)} disabled={busy} title={t('mail.compose.saveDraft')}>
            <FileText /> <span className="max-sm:sr-only">{save.isPending ? t('mail.compose.saving') : t('mail.compose.saveDraft')}</span>
          </Button>
          <span className="ml-auto text-[11px] text-muted-foreground tabular-nums">
            {total > 0 && <span className={cn(total > MAX_TOTAL && 'text-destructive')}>{fmtBytes(total)} · </span>}
            {left != null && t('mail.compose.left', { count: left })}
          </span>
          <Button variant="ghost" size="icon" onClick={tryClose} aria-label={t('mail.compose.discard')} title={t('mail.compose.discard')} disabled={busy}>
            <Trash2 />
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  )
}
