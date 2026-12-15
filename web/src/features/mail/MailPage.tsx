// Feature page "E-mail" (/mail, Settings -> Features -> mail_page): any IMAP/SMTP mailbox. The mailboxes (and the folders
// of the one open) are the second-level sidebar (MailboxNav in PageList; touch: the left drawer); the page shows
// messages | message (the list's width dragged by its edge), one pane at a time when narrow. The account, folder and message shown are in the URL
// (?a=<account>&f=<folder>&m=<uid>), so Claude can link to a message; ?a=* = "All mailboxes" (the cache of the last
// checks). The Notifications link to a draft an agent wrote as ?account=<id>&folder=<f>&draft=<uid>: it opens in Compose.
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { useQueryClient } from '@tanstack/react-query'
import {
  Archive, Flag, FolderPlus, Inbox, Mail, MailOpen, MoreHorizontal, Paperclip, Pencil, Plus, RefreshCw, Reply, Search, Server, Settings2, SquarePen, Trash2, X,
} from 'lucide-react'
import {
  Badge, Button, Checkbox, CountBadge, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, EmptyState, Input, Segmented,
  Sensitive, Skeleton, Tooltip, useContextMenu, useMask, WithContextMenu,
} from '@/components/ui'
import { PageHeader } from '@/components/shell/Page'
import { PageList } from '@/components/shell/PageList'
import { ResizeEdge } from '@/components/shell/ResizeEdge'
import { keepPageListOpen } from '@/components/shell/TouchNav'
import { errorMessage } from '@/lib/api'
import { toast } from '@/components/ui/toast'
import { confirm } from '@/components/ui/alert-dialog'
import type { MailAccount, MailAction, MailComposeMode, MailFolder, MailMessage, MailSummary } from '@/lib/types'
import {
  fetchMailCompose, mailKeys, useMailAccounts, useMailAction, useMailCreateFolder, useMailDeleteFolder, useMailFolders, useMailList, useMailRefresh, useMailRenameFolder,
  useSettings,
} from '@/lib/queries'
import { fmtRelative } from '@/lib/format'
import { cn, store } from '@/lib/utils'
import { animateBack, animateIn, animateOut, rise, useEnter, useFlip, useListIntro, usePresence } from '@/lib/presence'
import { useLang, useT } from '@/i18n'
import { AccountDialog } from './AccountDialog'
import { Compose, signatureBlock, type ComposeInit } from './Compose'
import { MessageView } from './MessageView'
import { AllMailboxes } from './AllMailboxes'
import { OutboxBanner, SeenByAvatars, Verified } from './agents'
import { clean, depth, folderIcon, folderLabel, leaf, shortDate, who } from './shared'
import { composeHeldElsewhere, loadCompose, loadFiles, replyOf } from './localDraft'

/** The message list's width (px) beside the reader: its bounds and where it is kept. */
const LIST_MIN = 280
const READER_MIN = 360
const LIST_W_KEY = 'mx.mail.listWidth'

/** `a` of "All mailboxes" in the URL (a mailbox id always has a dash, never a star). */
export const ALL = '*'

type Filter = 'all' | 'unread' | 'flagged'

/** The folders of a mailbox (rename / delete a folder of your own from its ⋯; `newName` set = the New folder field). */
function FolderList({ acc, folders, loading, error, current, onPick, newName, setNewName, className }: {
  acc: MailAccount
  folders: MailFolder[]
  loading: boolean
  error: unknown
  current: string
  onPick: (f: string) => void
  newName: string | null
  setNewName: (v: string | null) => void
  className?: string
}) {
  const t = useT()
  const mask = useMask()
  const create = useMailCreateFolder(acc.id)
  const rename = useMailRenameFolder(acc.id)
  const del = useMailDeleteFolder(acc.id)
  const [renaming, setRenaming] = React.useState<{ from: string; to: string } | null>(null)
  return (
    <nav className={className} aria-label={t('mail.folders')}>
      {loading ? (
        <div className="mx-fade grid gap-1.5 p-1">
          {Array.from({ length: 6 }, (_, i) => (
            <Skeleton key={i} className="h-7" />
          ))}
        </div>
      ) : error ? (
        <p className="mx-unfold p-2 text-xs text-destructive">{errorMessage(error)}</p>
      ) : (
        <ul className="grid grid-cols-[minmax(0,1fr)] gap-px">
          {folders.map((f, i) => {
            const Icon = folderIcon(f)
            const active = f.name === current
            // the folder open is this one or one of its subfolders (renamed or deleted with it)
            const inside = !!f.delim && current.startsWith(f.name + f.delim)
            if (renaming?.from === f.name) {
              return (
                // a folder renamed in place keeps the second sidebar shown over the page (closed) until it ends
                <li key={f.name} data-holds-list className="mx-fade">
                  <form
                    onSubmit={(e) => {
                      e.preventDefault()
                      if (renaming.to.trim()) rename.mutate({ name: f.name, new_name: renaming.to.trim() }, { onSuccess: (r) => (active ? onPick(r.name) : inside && onPick(r.name + current.slice(f.name.length)), setRenaming(null)) })
                    }}
                  >
                    <Input autoFocus className="h-8 text-[13px]" value={renaming.to} onChange={(e) => setRenaming({ ...renaming, to: e.target.value })} onBlur={() => setRenaming(null)} />
                  </form>
                </li>
              )
            }
            const folderItems = !f.role && (
              <>
                <DropdownMenuItem onSelect={() => setRenaming({ from: f.name, to: leaf(f.name, f.delim) })}>
                  <Pencil /> {t('mail.folder.rename')}
                </DropdownMenuItem>
                <DropdownMenuItem destructive onSelect={async () => (await confirm({ title: t('mail.folder.deleteConfirm', { name: leaf(f.name, f.delim) }), destructive: true })) && del.mutate(f.name, { onSuccess: () => (active || inside) && onPick('INBOX') })}>
                  <Trash2 /> {t('mail.folder.delete')}
                </DropdownMenuItem>
              </>
            )
            return (
              // the folders of a mailbox unfold one after the other when it opens (once: a refresh keeps them)
              <WithContextMenu key={f.name} items={folderItems}>
                <li className="group relative mx-unfold" style={{ '--i': Math.min(i, 10) } as React.CSSProperties}>
                  <button
                    type="button"
                    onClick={() => onPick(f.name)}
                    className={cn(
                      'flex h-8 w-full items-center gap-2 rounded-md pr-2 text-left text-[13px] transition-colors pointer-coarse:h-10',
                      active ? 'bg-accent font-medium text-accent-foreground' : 'text-muted-foreground hover:bg-muted hover:text-foreground',
                      !f.role && 'pointer-coarse:pr-11',
                    )}
                    style={{ paddingLeft: 8 + depth(f) * 12 }}
                    title={f.role ? f.name : mask(f.name)}
                  >
                    <Icon className="size-4 shrink-0" />
                    <span className="min-w-0 flex-1 truncate">{f.role ? folderLabel(f, t) : <Sensitive length={6}>{folderLabel(f, t)}</Sensitive>}</span>
                    {f.role !== 'sent' && f.role !== 'trash' && <CountBadge exact count={f.unread || 0} />}
                  </button>
                  {!f.role && (
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <button
                          type="button"
                          className="absolute top-1 right-1 hidden size-6 items-center justify-center rounded text-muted-foreground group-hover:flex hover:bg-background data-[state=open]:flex pointer-coarse:top-0 pointer-coarse:right-0 pointer-coarse:flex pointer-coarse:size-10"
                          aria-label={t('mail.folder.menu')}
                        >
                          <MoreHorizontal className="size-3.5" />
                        </button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">{folderItems}</DropdownMenuContent>
                    </DropdownMenu>
                  )}
                </li>
              </WithContextMenu>
            )
          })}
          {newName !== null && (
            <li className="mx-unfold">
              <form
                onSubmit={(e) => {
                  e.preventDefault()
                  if (newName.trim()) create.mutate({ name: newName.trim() }, { onSuccess: (r) => (setNewName(null), onPick(r.name)) })
                }}
              >
                <Input autoFocus className="h-8 text-[13px]" placeholder={t('mail.folder.newPh')} value={newName} onChange={(e) => setNewName(e.target.value)} onBlur={() => !newName.trim() && setNewName(null)} />
              </form>
            </li>
          )}
        </ul>
      )}
    </nav>
  )
}

/** The second-level sidebar of the page (touch: the left drawer). All mailboxes (with two or more), each mailbox, the folders of the one
 *  open under it (its ⋯: edit it, new folder), Add a mailbox at the bottom. */
function MailboxNav({ acc, all, accounts, folders, loading, error, current, onPick, onAccount, onAddAccount, onEditAccount }: {
  acc: MailAccount
  all: boolean
  accounts: MailAccount[]
  folders: MailFolder[]
  loading: boolean
  error: unknown
  current: string
  onPick: (f: string) => void
  onAccount: (id: string) => void
  onAddAccount: () => void
  onEditAccount: () => void
}) {
  const t = useT()
  const mask = useMask()
  const [newName, setNewName] = React.useState<string | null>(null)
  // the mailboxes rise in on the first visit of the page in this tab
  const intro = useListIntro('mail-boxes', accounts.length > 0)
  const lead = accounts.length > 1 ? 1 : 0
  const row = (active: boolean) =>
    cn(
      'flex h-9 w-full min-w-0 items-center gap-2.5 rounded-md px-2.5 text-left text-[13px] transition-colors pointer-coarse:h-10',
      active ? 'bg-accent font-medium text-accent-foreground' : 'text-muted-foreground hover:bg-muted hover:text-foreground',
    )
  return (
    <div className="flex min-h-0 flex-1 flex-col" data-testid="mail-boxes">
      <nav className="min-h-0 flex-1 overflow-y-auto p-2" aria-label={t('mail.account')}>
        {accounts.length > 1 && (
          <button type="button" className={cn(row(all), rise(intro, 0).className)} style={rise(intro, 0).style} onClick={() => onAccount(ALL)} aria-current={all || undefined}>
            <Inbox className="size-4 shrink-0" />
            <span className="min-w-0 flex-1 truncate">{t('mail.all.title')}</span>
          </button>
        )}
        {accounts.map((a, i) => {
          const open = !all && a.id === acc.id
          const r = rise(intro, i + lead)
          const accItems = open && (
            <>
              <DropdownMenuItem onSelect={onEditAccount}>
                <Settings2 /> {t('mail.acc.edit')}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => setNewName('')}>
                <FolderPlus /> {t('mail.folder.new')}
              </DropdownMenuItem>
            </>
          )
          return (
            <div key={a.id} className={cn('mt-0.5', r.className)} style={r.style}>
              <WithContextMenu items={accItems}>
                <div className="group relative">
                  <button type="button" className={cn(row(open), 'pr-9 pointer-coarse:pr-11')} onClick={() => onAccount(a.id)} aria-current={open || undefined} title={mask(a.address, 8)} data-testid="mail-box">
                    <Mail className="size-4 shrink-0" />
                    <span className="min-w-0 flex-1 truncate">
                      <Sensitive length={8}>{a.label || a.address}</Sensitive>
                    </span>
                  </button>
                  {open && (
                    <DropdownMenu>
                      <DropdownMenuTrigger asChild>
                        <button
                          type="button"
                          className="absolute top-1.5 right-1.5 flex size-6 items-center justify-center rounded text-muted-foreground opacity-0 group-hover:opacity-100 hover:bg-background focus-visible:opacity-100 data-[state=open]:opacity-100 pointer-coarse:opacity-100 pointer-coarse:top-0 pointer-coarse:right-0 pointer-coarse:size-10"
                          aria-label={t('mail.accountMenu')}
                        >
                          <MoreHorizontal className="size-3.5" />
                        </button>
                      </DropdownMenuTrigger>
                      <DropdownMenuContent align="end">{accItems}</DropdownMenuContent>
                    </DropdownMenu>
                  )}
                </div>
              </WithContextMenu>
              {open && (
                <FolderList
                  className="mt-0.5 mb-2 ml-3.5 border-l pl-1.5"
                  acc={acc}
                  folders={folders}
                  loading={loading}
                  error={error}
                  current={current}
                  onPick={onPick}
                  newName={newName}
                  setNewName={setNewName}
                />
              )}
            </div>
          )
        })}
      </nav>
      <div className="shrink-0 border-t p-2">
        <button type="button" className={row(false)} onClick={onAddAccount} data-testid="mail-add-box">
          <Plus className="size-4 shrink-0" />
          <span className="min-w-0 flex-1 truncate">{t('mail.srv.connect')}</span>
        </button>
        <Link to="/mail/server" className={row(false)} data-testid="mail-server">
          <Server className="size-4 shrink-0" />
          <span className="min-w-0 flex-1 truncate">{t('mail.srv.create')}</span>
          <Badge variant="outline" className="shrink-0">VPS</Badge>
        </Link>
      </div>
    </div>
  )
}

/** One message of the list. Memoized: its callbacks are stable (they take the message), so a change elsewhere on the
 *  page does not render the 50 rows again. */
const Row = React.memo(function Row({ m, selected, checked, onOpen: openRow, onCheck: checkRow, menu: menuOf }: {
  m: MailSummary
  selected: boolean
  checked: boolean
  onOpen: (m: MailSummary) => void
  onCheck: (uid: number, v: boolean) => void
  menu: (m: MailSummary) => React.ReactNode
}) {
  const onOpen = () => openRow(m)
  const onCheck = (v: boolean) => checkRow(m.uid, v)
  const menu = () => menuOf(m)
  const lang = useLang()
  const t = useT()
  const ctx = useContextMenu()
  return (
    <div
      {...ctx.props}
      className={cn(
        'group relative flex cursor-pointer items-start gap-2.5 border-b px-3 py-2.5 transition-colors duration-150 outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset',
        selected ? 'bg-accent' : checked ? 'bg-primary/5' : 'hover:bg-muted',
      )}
      onClick={onOpen}
      // the row opens with Enter / Space too (its checkbox keeps its own keys)
      tabIndex={0}
      aria-current={selected || undefined}
      onKeyDown={(e) => {
        if (e.target !== e.currentTarget || (e.key !== 'Enter' && e.key !== ' ')) return
        e.preventDefault()
        onOpen()
      }}
      data-testid="mail-row"
    >
      {/* kept mounted: marking a mail read shrinks its dot away, unread brings it back */}
      <span
        className={cn('absolute top-4 left-1 size-1.5 rounded-full bg-primary transition-[opacity,scale] duration-200 ease-out', m.seen && 'scale-0 opacity-0')}
        aria-label={m.seen ? undefined : t('mail.unread')}
        aria-hidden={m.seen || undefined}
      />
      {/* on a phone the box is small: a tap just beside it still selects the message instead of opening it */}
      <span
        onClick={(e) => {
          e.stopPropagation()
          if (e.target === e.currentTarget) onCheck(!checked)
        }}
        className="pt-0.5 pointer-coarse:-m-2.5 pointer-coarse:p-2.5 pointer-coarse:pt-3"
      >
        <Checkbox checked={checked} onCheckedChange={(v) => onCheck(!!v)} aria-label={t('mail.select')} className={cn(!checked && 'opacity-40 group-hover:opacity-100')} />
      </span>
      <div className="grid min-w-0 flex-1 grid-cols-[minmax(0,1fr)] gap-0.5">
        <div className="flex items-baseline gap-2">
          <span className={cn('min-w-0 truncate text-[13px]', !m.seen ? 'font-semibold' : 'text-foreground/90')}>
            <Sensitive length={8}>{who(m.from) ? <bdi>{who(m.from)}</bdi> : t('mail.unknownSender')}</Sensitive>
          </span>
          <Verified on={m.from_verified} className="self-center" />
          <span className="flex-1" />
          <SeenByAvatars list={m.seen_by} className="self-center" />
          {m.answered && <Reply className="mx-pop size-3 shrink-0 text-muted-foreground" aria-label={t('mail.answered')} />}
          {m.flagged && <Flag className="mx-pop size-3 shrink-0 fill-amber-400 text-amber-500" />}
          {m.attachments && <Paperclip className="size-3 shrink-0 text-muted-foreground" />}
          <span className="shrink-0 text-[11px] text-muted-foreground tabular-nums">{shortDate(m.date, lang)}</span>
        </div>
        <span className={cn('truncate text-[13px]', !m.seen ? 'font-medium' : 'text-muted-foreground')}>
          <Sensitive length={10}>{m.subject ? <bdi>{clean(m.subject)}</bdi> : t('mail.noSubject')}</Sensitive>
        </span>
      </div>
      {ctx.open && ctx.menu(menu())}
    </div>
  )
})

/** The search field: what is typed stays here (a keystroke renders this field only, not the page with its list and
 *  message); the search runs on Enter. */
function SearchBox({ query, onQuery }: { query: string; onQuery: (q: string) => void }) {
  const t = useT()
  const [q, setQ] = React.useState('')
  return (
    <form
      className="relative"
      onSubmit={(e) => {
        e.preventDefault()
        onQuery(q.trim())
      }}
    >
      <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
      <Input className="h-8 pr-8 pl-8 text-[13px]" placeholder={t('mail.searchPh')} value={q} onChange={(e) => setQ(e.target.value)} aria-label={t('mail.search')} />
      {(q || query) && (
        <button type="button" className="mx-fade absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground hover:text-foreground before:absolute before:-inset-3 before:content-['']" onClick={() => (setQ(''), onQuery(''))} aria-label={t('mail.clearSearch')}>
          <X className="size-4" />
        </button>
      )}
    </form>
  )
}

/** The rows of one list (a folder, a filter, a search, a page: a new list is a new mount). They rise in, staggered,
 *  when the list arrives; then a mail that leaves (archived, moved, deleted) fades out of the flow while the others
 *  slide into its place, and a mail that arrives (a check) slides in (lib/presence.ts). */
function MessageRows({ rows, rise, children }: { rows: MailSummary[]; rise: boolean; children: (m: MailSummary) => React.ReactNode }) {
  // `rise` false: the same list mounted again (narrow, back from a message): its rows are there at once
  const [rises] = React.useState(rise)
  const intro = useEnter(true, 900) && rises
  const list = usePresence(rows, (m) => String(m.uid))
  const box = React.useRef<HTMLUListElement>(null)
  useFlip(
    () => new Map([...(box.current?.querySelectorAll<HTMLElement>(':scope > [data-row]:not([data-leaving])') ?? [])].map((el) => [el.dataset.row!, el])),
    [rows.map((m) => m.uid).join(' ')],
    'y',
  )
  return (
    <ul ref={box} className="relative">
      {list.map((p, i) => (
        <RowPresence key={p.key} id={p.key} leaving={p.leaving} appear={p.appear} rise={intro ? Math.min(i, 10) : undefined}>
          {children(p.item)}
        </RowPresence>
      ))}
    </ul>
  )
}

function RowPresence({ id, leaving, appear, rise: at, children }: { id: string; leaving: boolean; appear: boolean; rise?: number; children: React.ReactNode }) {
  const ref = React.useRef<HTMLLIElement>(null)
  const [stagger] = React.useState(at)
  React.useLayoutEffect(() => {
    if (appear && ref.current) animateIn(ref.current, 'y')
  }, []) // eslint-disable-line react-hooks/exhaustive-deps
  React.useLayoutEffect(() => {
    if (!ref.current) return
    if (leaving) animateOut(ref.current, 'y')
    else animateBack(ref.current)
  }, [leaving])
  return (
    <li ref={ref} data-row={id} data-leaving={leaving || undefined} className={stagger != null ? 'mx-rise' : undefined} style={stagger != null ? ({ '--i': stagger } as React.CSSProperties) : undefined}>
      {children}
    </li>
  )
}

/** Width of an element (0 until it is mounted), followed as it changes, rounded down to a step of WIDTH_STEP px: the page
 *  renders again only when it crosses a step, not on every frame of a resize or of the sidebar sliding open (the
 *  thresholds used, 760 and 1200, are multiples of the step; the list is at most one step narrower than it could be). */
const WIDTH_STEP = 40
const step = (w: number) => Math.floor(w / WIDTH_STEP) * WIDTH_STEP
function useWidth(el: HTMLElement | null): number {
  const [w, setW] = React.useState(() => (typeof window === 'undefined' ? 0 : step(window.innerWidth)))
  React.useLayoutEffect(() => {
    if (!el) return
    setW(step(el.getBoundingClientRect().width))
    const ro = new ResizeObserver(([e]) => setW(step(e.contentRect.width)))
    ro.observe(el)
    return () => ro.disconnect()
  }, [el])
  return w
}

function Setup({ onAdd, off }: { onAdd: () => void; off?: boolean }) {
  const t = useT()
  if (off) {
    return (
      <EmptyState
        icon={Mail}
        title={t('mail.off')}
        description={t('mail.offDesc')}
        action={
          <Button asChild variant="outline">
            <Link to="/settings/features">{t('mail.openSettings')}</Link>
          </Button>
        }
      />
    )
  }
  return (
    <EmptyState
      icon={Mail}
      title={t('mail.empty')}
      description={t('mail.srv.emptyDesc')}
      action={
        <div className="flex flex-wrap justify-center gap-2">
          <Button onClick={onAdd} data-testid="mail-connect-box"><Plus /> {t('mail.srv.connect')}</Button>
          <Button variant="outline" asChild>
            <Link to="/mail/server" data-testid="mail-create-box"><Server /> {t('mail.srv.create')} <Badge variant="outline">VPS</Badge></Link>
          </Button>
        </div>
      }
    />
  )
}

export default function MailPage() {
  const t = useT()
  const lang = useLang()
  const qc = useQueryClient()
  const { data: settings } = useSettings()
  const on = !!settings?.mail_page
  const accounts = useMailAccounts(on)
  const [params, setParams] = useSearchParams()
  const list = accounts.data || []
  const all = params.get('a') === ALL && list.length > 1
  const acc = list.find((a) => a.id === params.get('a')) || list[0] || null
  const folder = params.get('f') || 'INBOX'
  // a message of a mailbox that is not there (deleted, a stale link): its uid means another mail in the one shown
  // instead (opening it would mark that one read)
  const aParam = params.get('a')
  const accKnown = !aParam || aParam === ALL || list.some((a) => a.id === aParam)
  const uid = (accKnown && Number(params.get('m'))) || null
  const [query, setQuery] = React.useState('')
  const [filter, setFilter] = React.useState<Filter>('all')
  // the page belongs to one list (mailbox, folder, filter, search): another list starts on its first page in the same
  // render, never fetching the old page number of the new folder first
  const scope = `${acc?.id}|${folder}|${filter}|${query}`
  const [paged, setPaged] = React.useState({ scope, page: 0 })
  const page = paged.scope === scope ? paged.page : 0
  const setPage = (fn: (p: number) => number) => setPaged((s) => ({ scope, page: fn(s.scope === scope ? s.page : 0) }))
  const [checked, setChecked] = React.useState<Set<number>>(new Set())
  const rowFns = React.useRef<{ openMsg: (m: MailSummary) => void; rowItems: (m: MailSummary) => React.ReactNode }>({ openMsg: () => {}, rowItems: () => null })
  const openRow = React.useCallback((m: MailSummary) => rowFns.current.openMsg(m), [])
  const rowMenu = React.useCallback((m: MailSummary) => rowFns.current.rowItems(m), [])
  const checkRow = React.useCallback((uid: number, v: boolean) => {
    setChecked((s) => {
      const n = new Set(s)
      if (v) n.add(uid)
      else n.delete(uid)
      return n
    })
  }, [])
  const [dialog, setDialog] = React.useState<'add' | 'edit' | null>(null)
  // the kind of the dialog last opened: it stays while the dialog closes (else "Mailbox settings" turns into "Add a
  // mailbox" during its close animation)
  const [dialogKind, setDialogKind] = React.useState<'add' | 'edit'>('add')
  if (dialog && dialog !== dialogKind) setDialogKind(dialog)
  const [compose, setCompose] = React.useState<ComposeInit | null>(null)
  const mask = useMask()
  // the panes follow the width the page really has (the sidebar open or not), not the window: three panes leave
  // the reader at least ~26rem, else one pane beside the folders, else one pane at a time
  const [box, setBox] = React.useState<HTMLDivElement | null>(null)
  const width = useWidth(box)
  // the folders are in the second-level sidebar: messages | message from 760 px, one pane at a time below
  const wide = width >= 760
  // the list's width beside the reader: dragged by its right edge, kept in this browser (double-click: the default)
  const listRef = React.useRef<HTMLElement>(null)
  const [savedW, setSavedW] = React.useState(() => Number(store.get(LIST_W_KEY)) || 0)
  const saveListW = (w: number | null) => {
    if (w) store.set(LIST_W_KEY, String(Math.round(w)))
    else store.remove(LIST_W_KEY)
    setSavedW(w ? Math.round(w) : 0)
  }
  const listW = Math.max(LIST_MIN, Math.min(savedW || (width >= 1200 ? 416 : 352), width - READER_MIN))

  const folders = useMailFolders(all ? null : acc?.id || null)
  const msgs = useMailList(all ? null : acc?.id || null, folder, page, query, filter)
  const check = useMailRefresh()
  const action = useMailAction(acc?.id || '')
  const current = folders.data?.find((f) => f.name === folder)

  const go = (next: { a?: string; f?: string; m?: number | null }) => {
    const p = new URLSearchParams(params)
    if (next.a !== undefined) p.set('a', next.a)
    if (next.f !== undefined) p.set('f', next.f)
    if (next.m !== undefined) (next.m ? p.set('m', String(next.m)) : p.delete('m'))
    setParams(p, { replace: next.m === undefined })
  }
  // another list or page, or mails gone from the list after a refresh: nothing hidden stays selected for a bulk action
  React.useEffect(() => setChecked(new Set()), [acc?.id, folder, query, filter, page])
  const rows = React.useMemo(() => msgs.data?.messages || [], [msgs.data])
  React.useEffect(() => {
    setChecked((s) => {
      if (!s.size) return s
      const shown = new Set(rows.map((r) => r.uid))
      const n = new Set([...s].filter((u) => shown.has(u)))
      return n.size === s.size ? s : n
    })
  }, [rows])

  // The list shown: a new folder, filter, search or page keeps the previous rows (dimmed) until its own arrive, then
  // they come in as a new list (MessageRows remounts: its rows rise in instead of sliding in one by one).
  const listKey = `${acc?.id}|${folder}|${filter}|${query}|${page}`
  const [shown, setShown] = React.useState({ key: listKey, acc: acc?.id, folder })
  if (msgs.data && !msgs.isPlaceholderData && shown.key !== listKey) setShown({ key: listKey, acc: acc?.id, folder })
  const shownKey = shown.key
  // the rows kept from another mailbox or folder are only a picture: their uids mean other mails here (an action on
  // one would hit the message with that uid in the folder now open)
  const staleRows = msgs.isPlaceholderData && (shown.acc !== acc?.id || shown.folder !== folder)
  // A new list starts at its top. The same list shown again (narrow: back from a message, the pane is a new mount)
  // comes back where it was scrolled to, at once: its rows do not rise in again.
  const [scrollEl, setScrollEl] = React.useState<HTMLDivElement | null>(null)
  const listScroll = React.useRef({ key: shownKey, top: 0 })
  const roseFor = React.useRef<string | null>(null)
  React.useLayoutEffect(() => {
    if (!scrollEl) return
    if (listScroll.current.key !== shownKey) listScroll.current = { key: shownKey, top: 0 }
    scrollEl.scrollTop = listScroll.current.top
  }, [scrollEl, shownKey])
  React.useEffect(() => {
    roseFor.current = shownKey
  }, [shownKey])
  // One pane at a time (narrow): the message slides in from the right, the list comes back from the left; not on the
  // page's first paint.
  const [paneMoved, setPaneMoved] = React.useState(false)
  const shownPane = uid ? 'msg' : 'list'
  const [lastPane, setLastPane] = React.useState(shownPane)
  if (lastPane !== shownPane) {
    setLastPane(shownPane)
    setPaneMoved(true)
  }

  const total = msgs.data?.total || 0
  const pages = Math.max(1, Math.ceil(total / (msgs.data?.size || 50)))
  // the last mail of the last page deleted or moved: back to the page that is now the last (the pager is gone at 1 page)
  if (msgs.data && !msgs.isPlaceholderData && page > 0 && page >= pages) setPaged({ scope, page: pages - 1 })

  const run = async (uids: number[], a: MailAction, target?: string) => {
    if (!acc || !uids.length) return
    if (a === 'delete' && !(await confirm({ title: t('mail.act.deleteConfirm', { count: uids.length }), destructive: true }))) return
    // the open message leaves the list: open the next one (or none)
    const leaves = a === 'move' || a === 'archive' || a === 'trash' || a === 'junk' || a === 'inbox' || a === 'delete'
    if (leaves && uid && uids.includes(uid)) {
      const i = rows.findIndex((r) => r.uid === uid)
      const next = rows.slice(i + 1).find((r) => !uids.includes(r.uid)) || rows.slice(0, i).reverse().find((r) => !uids.includes(r.uid))
      go({ m: wide && next ? next.uid : null })
    }
    action.mutate({ folder, uids, action: a, target }, {
      onSuccess: () => {
        setChecked(new Set())
        // a flag changed: patch the message already loaded. Loading it again would mark it read on the server,
        // which undid "Mark as unread" at once.
        if (!leaves) {
          const patch: Partial<MailMessage> | null =
            a === 'seen' ? { seen: true } : a === 'unseen' ? { seen: false } : a === 'flag' ? { flagged: true } : a === 'unflag' ? { flagged: false } : null
          for (const u of uids) {
            if (patch) qc.setQueryData<MailMessage>(mailKeys.message(acc.id, folder, u), (m) => (m ? { ...m, ...patch } : m))
            else qc.invalidateQueries({ queryKey: mailKeys.message(acc.id, folder, u) })
          }
        }
      },
    })
  }

  // The latest compose asked for wins: a reply / forward whose text arrives after another compose was opened (a new
  // message, another reply) is dropped instead of replacing it.
  const composeReq = React.useRef(0)
  const [composing, setComposing] = React.useState(false)
  const newMessage = () => {
    if (!acc) return
    composeReq.current++
    setComposing(false)
    setCompose({ mode: 'new', acc: acc.id, to: [], cc: [], bcc: [], subject: '', text: signatureBlock(acc) })
  }
  const openCompose = async (mode: MailComposeMode, f: string, u: number, accId = acc?.id) => {
    if (!accId) return
    const req = ++composeReq.current
    setComposing(true)
    try {
      const c = await fetchMailCompose(accId, mode, f, u)
      if (req !== composeReq.current) return
      setCompose({
        mode,
        acc: accId,
        to: c.to,
        cc: c.cc,
        bcc: c.bcc || [],
        subject: c.subject,
        text: c.text,
        in_reply_to: c.in_reply_to,
        references: c.references,
        // a reply saved as a draft: the message it answers was kept in this browser (localDraft.ts)
        reply: mode === 'reply' || mode === 'replyall' ? { folder: f, uid: u } : mode === 'draft' ? replyOf(accId, { folder: f, uid: u }) : undefined,
        source: c.attachments.length ? { folder: f, uid: u, attachments: c.attachments } : undefined,
        draft: mode === 'draft' ? { folder: f, uid: u } : undefined,
      })
    } catch (e) {
      if (req === composeReq.current) toast.error(errorMessage(e))
    } finally {
      if (req === composeReq.current) setComposing(false)
    }
  }

  // Opening an unread message marks it read on the server when it is loaded: the lists and counts are fetched again
  // once that load succeeded (not after a guessed delay), together when several open in a row.
  const unreadOpened = React.useRef(new Set<string>())
  React.useEffect(() => {
    const accs = new Set<string>()
    let timer = 0
    const off = qc.getQueryCache().subscribe((e) => {
      if (e.type !== 'updated' || e.action.type !== 'success') return
      const k = e.query.queryKey
      if (k[0] !== 'mail' || k[1] !== 'message' || !unreadOpened.current.delete(JSON.stringify(k))) return
      accs.add(String(k[2]))
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        for (const a of accs) {
          qc.invalidateQueries({ queryKey: mailKeys.folders(a) })
          qc.invalidateQueries({ queryKey: mailKeys.list(a) })
        }
        accs.clear()
        qc.invalidateQueries({ queryKey: mailKeys.everything })
      }, 300)
    })
    return () => {
      off()
      window.clearTimeout(timer)
    }
  }, [qc])
  const openedUnread = (accId: string, f: string, u: number) => {
    const key = mailKeys.message(accId, f, u)
    unreadOpened.current.add(JSON.stringify(key))
    // already loaded once (then marked unread): loading it again marks it read on the server
    if (qc.getQueryData(key)) qc.invalidateQueries({ queryKey: key })
  }

  const openMsg = (m: MailSummary) => {
    if (current?.role === 'drafts') {
      void openCompose('draft', folder, m.uid)
      return
    }
    go({ m: m.uid })
    // already loaded once (then marked unread): it is not loaded again, so mark it read here
    if (!m.seen && acc && qc.getQueryData(mailKeys.message(acc.id, folder, m.uid))) {
      qc.setQueryData<MailMessage>(mailKeys.message(acc.id, folder, m.uid), (x) => (x ? { ...x, seen: true } : x))
      action.mutate({ folder, uids: [m.uid], action: 'seen' })
      return
    }
    if (!m.seen && acc) unreadOpened.current.add(JSON.stringify(mailKeys.message(acc.id, folder, m.uid)))
  }

  React.useEffect(() => {
    if (!accounts.data || accKnown || !params.has('m')) return
    const p = new URLSearchParams(params)
    p.delete('m')
    setParams(p, { replace: true })
  }, [accounts.data, accKnown, params, setParams])

  // The link of a Notification (?account=&folder=&draft=): that mailbox and folder, the draft open in Compose.
  const linked = params.get('account')
  const restoring = React.useRef(false)
  React.useEffect(() => {
    if (!linked || !accounts.data) return
    const f = params.get('folder') || 'INBOX'
    const d = Number(params.get('draft')) || 0
    const p = new URLSearchParams(params)
    for (const k of ['account', 'folder', 'draft']) p.delete(k)
    if (accounts.data.some((a) => a.id === linked)) {
      p.set('a', linked)
      p.set('f', f)
      p.delete('m')
      if (d) {
        restoring.current = true
        void openCompose('draft', f, d, linked)
      }
    }
    setParams(p, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linked, accounts.data])

  // A message being written when the page was left (reload, Back, a closed tab): it opens again, as it was.
  React.useEffect(() => {
    // a Notification link opens its own draft first: the kept message waits for the next visit
    if (restoring.current || !accounts.data || compose || linked) return
    restoring.current = true
    const c = loadCompose(accounts.data.map((a) => a.id))
    // still being written in another tab: opening it here too could send it twice
    if (!c || !accounts.data.some((a) => a.id === c.acc) || composeHeldElsewhere()) return
    // a compose opened while the files are read (a new message, a reply) wins: the kept one waits for the next visit
    const req = composeReq.current
    void loadFiles().then((files) => {
      if (req !== composeReq.current) return
      const { at: _at, showCc, kept, files: n, ...init } = c
      // a copy kept before `replyAcc` existed cannot tell which mailbox its reply is in: no "answered" flag then
      if (!init.replyAcc) init.reply = undefined
      composeReq.current++
      setCompose({ ...init, restored: { showCc, kept, files } })
      // the attached files live apart (IndexedDB): when they could not be read back, say so
      if (files.length < (n || 0)) toast.error(t('mail.compose.restoredNoFiles'))
      else toast.info(t('mail.compose.restored'))
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [accounts.data, linked])

  // Infra -> E-mail "Add to the E-mail page" (?add=<address>): the add dialog, prefilled
  const [addAddress, setAddAddress] = React.useState('')
  const addParam = params.get('add')
  React.useEffect(() => {
    if (!addParam) return
    setAddAddress(addParam)
    setDialog('add')
    const p = new URLSearchParams(params)
    p.delete('add')
    setParams(p, { replace: true })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [addParam])

  // Refresh = a check of the mailbox now (new mail starts its agents), then the lists and folders again (useMailRefresh
  // refreshes them once the check is over: not also before, which fetched them twice).
  const refresh = () => {
    check.mutate(all ? undefined : acc?.id, {
      onSuccess: (r) => {
        const bad = r.find((x) => !x.ok)
        if (bad) toast.error(t('mail.check.failed', { error: bad.error || '' }))
      },
      // the check could not run: the list and folders are still read again
      onError: () => {
        if (!acc || all) return
        qc.invalidateQueries({ queryKey: mailKeys.list(acc.id) })
        qc.invalidateQueries({ queryKey: mailKeys.folders(acc.id) })
      },
    })
  }
  const last = all ? null : acc?.last_check
  const checkedTip = last ? (last.ok ? t('mail.check.at', { when: fmtRelative(last.at, lang) }) : t('mail.check.failed', { error: last.error })) : t('mail.check.never')

  const header = (
    <PageHeader
      // the folder picked is the page's title (the page's name is in the list's head), its mailbox under it
      title={all ? t('mail.all.title') : current ? (current.role ? folderLabel(current, t) : <Sensitive length={6}>{folderLabel(current, t)}</Sensitive>) : t('mail.title')}
      sensitiveTitle={t('mail.title')}
      description={all ? t('mail.desc') : acc ? <Sensitive length={10}>{acc.address}</Sensitive> : t('mail.desc')}
      actions={
        acc && (
          <>
            <Tooltip content={checkedTip}>
              <Button variant="ghost" size="icon" onClick={refresh} aria-label={t('mail.check.now')} data-testid="mail-refresh">
                <RefreshCw className={cn((check.isPending || msgs.isFetching) && 'animate-spin')} />
              </Button>
            </Tooltip>
            <Button size="sm" onClick={newMessage} disabled={all} data-testid="mail-new">
              <SquarePen /> <span className="max-sm:sr-only">{t('mail.compose.new')}</span>
            </Button>
          </>
        )
      }
    />
  )

  if (settings && !on) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {header}
        <Setup off onAdd={() => {}} />
      </div>
    )
  }
  if (accounts.isLoading || !settings) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {header}
        <div className="grid gap-2 p-6">
          <Skeleton className="h-8 w-1/3" />
          <Skeleton className="h-64" />
        </div>
      </div>
    )
  }
  if (accounts.error && !accounts.data) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {header}
        <EmptyState
          tone="error"
          title={t('mail.accountsError')}
          description={errorMessage(accounts.error)}
          action={<Button variant="outline" onClick={() => accounts.refetch()} disabled={accounts.isFetching}>{t('common.retry')}</Button>}
        />
      </div>
    )
  }
  if (!acc) {
    return (
      <div className="flex min-h-0 flex-1 flex-col">
        {header}
        <Setup onAdd={() => setDialog('add')} />
        <AccountDialog open={dialog === 'add'} address={addAddress} onOpenChange={(o) => { setDialog(o ? 'add' : null); if (!o) setAddAddress('') }} onSaved={(a) => go({ a: a.id, f: 'INBOX', m: null })} />
      </div>
    )
  }

  const boxNav = (
    <MailboxNav
      acc={acc}
      all={all}
      accounts={list}
      folders={folders.data || []}
      loading={folders.isLoading}
      error={folders.error}
      current={folder}
      onPick={(f) => go({ f, m: null })}
      onAccount={(a) => (keepPageListOpen(), go({ a, f: 'INBOX', m: null }))}
      onAddAccount={() => setDialog('add')}
      onEditAccount={() => setDialog('edit')}
    />
  )
  const sel = [...checked]
  // The "..." of a selection and the right click on a message (its own actions, or the selection's when it is checked).
  const moreItems = (uids: number[]) => (
    <>
      <DropdownMenuItem onSelect={() => run(uids, 'unseen')}>{t('mail.act.unread')}</DropdownMenuItem>
      <DropdownMenuItem onSelect={() => run(uids, 'flag')}>{t('mail.act.flag')}</DropdownMenuItem>
      <DropdownMenuItem onSelect={() => run(uids, 'unflag')}>{t('mail.act.unflag')}</DropdownMenuItem>
      <DropdownMenuItem onSelect={() => run(uids, current?.role === 'junk' ? 'inbox' : 'junk')}>{current?.role === 'junk' ? t('mail.act.inbox') : t('mail.act.junk')}</DropdownMenuItem>
      <DropdownMenuSeparator />
      {(folders.data || []).filter((f) => f.name !== folder).map((f) => {
        const Icon = folderIcon(f)
        return (
          <DropdownMenuItem key={f.name} onSelect={() => run(uids, 'move', f.name)}>
            <Icon /> {t('mail.moveTo', { folder: f.role ? folderLabel(f, t) : mask(folderLabel(f, t)) })}
          </DropdownMenuItem>
        )
      })}
    </>
  )
  const rowItems = (m: MailSummary) => {
    const uids = checked.has(m.uid) ? sel : [m.uid]
    const del = current?.role === 'trash' || current?.role === 'junk'
    return (
      <>
        {current?.role !== 'archive' && (
          <DropdownMenuItem onSelect={() => run(uids, 'archive')}>
            <Archive /> {t('mail.act.archive')}
          </DropdownMenuItem>
        )}
        <DropdownMenuItem destructive={del} onSelect={() => run(uids, del ? 'delete' : 'trash')}>
          <Trash2 /> {del ? t('mail.act.deleteForever') : t('mail.act.trash')}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => run(uids, 'seen')}>
          <MailOpen /> {t('mail.act.read')}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        {moreItems(uids)}
      </>
    )
  }
  // stable callbacks for the memoized rows: they call the latest openMsg / rowItems of this render
  rowFns.current = { openMsg, rowItems }
  const listPane = (
    <div className="flex min-h-0 flex-1 flex-col">
      <OutboxBanner acc={acc.id} onEdit={(d) => void openCompose('draft', d.folder, d.uid)} />
      {last && !last.ok && (
        <p className="mx-unfold shrink-0 truncate border-b px-3 py-1.5 text-xs text-destructive" title={last.error}>
          {t('mail.check.failed', { error: last.error })}
        </p>
      )}
      <div className="grid shrink-0 gap-2 border-b p-2">
        <SearchBox query={query} onQuery={setQuery} />
        {sel.length ? (
          <div className="mx-unfold flex h-8 items-center gap-0.5">
            <Checkbox checked={sel.length === rows.length ? true : 'indeterminate'} onCheckedChange={(v) => setChecked(v ? new Set(rows.map((r) => r.uid)) : new Set())} aria-label={t('mail.selectAll')} className="mx-1" />
            <span key={sel.length} className="mx-fade mr-auto text-xs text-muted-foreground tabular-nums">{t('mail.selected', { count: sel.length })}</span>
            {current?.role !== 'archive' && (
              <Button variant="ghost" size="icon-sm" onClick={() => run(sel, 'archive')} aria-label={t('mail.act.archive')} title={t('mail.act.archive')}>
                <Archive />
              </Button>
            )}
            <Button variant="ghost" size="icon-sm" onClick={() => run(sel, current?.role === 'trash' || current?.role === 'junk' ? 'delete' : 'trash')} aria-label={t('mail.act.trash')} title={t('mail.act.trash')}>
              <Trash2 />
            </Button>
            <Button variant="ghost" size="icon-sm" onClick={() => run(sel, 'seen')} aria-label={t('mail.act.read')} title={t('mail.act.read')}>
              <MailOpen />
            </Button>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="ghost" size="icon-sm" aria-label={t('mail.more')}>
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="max-h-96 overflow-y-auto">{moreItems(sel)}</DropdownMenuContent>
            </DropdownMenu>
          </div>
        ) : (
          <div className="mx-fade grid">
            <Segmented
              size="sm"
              value={filter}
              onChange={setFilter}
              aria-label={t('mail.filter')}
              options={[
                { value: 'all', label: t('mail.filter.all') },
                { value: 'unread', label: t('mail.filter.unread') },
                { value: 'flagged', label: t('mail.filter.flagged') },
              ]}
            />
          </div>
        )}
      </div>
      <div
        className={cn('min-h-0 flex-1 overflow-y-auto transition-opacity duration-200', msgs.isPlaceholderData && 'opacity-60', staleRows && 'pointer-events-none')}
        aria-busy={msgs.isPlaceholderData || undefined}
        inert={staleRows || undefined}
        ref={setScrollEl}
        onScroll={(e) => {
          if (listScroll.current.key === shownKey) listScroll.current.top = e.currentTarget.scrollTop
        }}
      >
        {msgs.isLoading ? (
          <div className="mx-fade grid gap-2 p-3">
            {Array.from({ length: 8 }, (_, i) => (
              <Skeleton key={i} className="h-11" />
            ))}
          </div>
        ) : msgs.error ? (
          <EmptyState className="mx-fade" compact tone="error" title={t('mail.listError')} description={errorMessage(msgs.error)} action={<Button variant="outline" size="sm" onClick={() => msgs.refetch()}>{t('common.retry')}</Button>} />
        ) : !rows.length ? (
          <EmptyState className="mx-fade" compact icon={Mail} title={query ? t('mail.noResult') : t('mail.noMessage')} />
        ) : (
          <MessageRows key={shownKey} rows={rows} rise={roseFor.current !== shownKey}>
            {(m) => (
              <Row m={m} selected={m.uid === uid} checked={checked.has(m.uid)} onOpen={openRow} menu={rowMenu} onCheck={checkRow} />
            )}
          </MessageRows>
        )}
        {pages > 1 && (
          <div className="flex items-center justify-between gap-2 p-2 text-xs text-muted-foreground">
            <Button variant="ghost" size="sm" disabled={page === 0} onClick={() => setPage((p) => p - 1)}>
              {t('mail.newer')}
            </Button>
            <span className="tabular-nums">{t('mail.pageOf', { page: page + 1, pages, total })}</span>
            <Button variant="ghost" size="sm" disabled={page + 1 >= pages} onClick={() => setPage((p) => p + 1)}>
              {t('mail.older')}
            </Button>
          </div>
        )}
      </div>
    </div>
  )
  const reader = uid ? (
    <MessageView
      acc={acc.id}
      folder={folder}
      uid={uid}
      row={staleRows ? undefined : rows.find((r) => r.uid === uid)}
      folders={folders.data || []}
      currentRole={current?.role || null}
      onBack={wide ? undefined : () => go({ m: null })}
      onAction={(a, target) => run([uid], a, target)}
      onCompose={(mode) => void openCompose(mode, folder, uid)}
      composing={composing}
    />
  ) : (
    <EmptyState className="mx-fade" icon={Mail} title={t('mail.pick')} description={t('mail.pickDesc')} />
  )

  const allPane = (
    <AllMailboxes
      accounts={list}
      onOpen={(r) => {
        if (!r.seen) openedUnread(r.account, r.folder, r.uid)
        go({ a: r.account, f: r.folder, m: r.uid })
      }}
    />
  )

  return (
    <div className="flex min-h-0 flex-1 flex-col" ref={setBox}>
      {header}
      <div className="flex min-h-0 flex-1">
        <PageList id="mail" label={t('nav.mail')}>
          {boxNav}
        </PageList>
        {all ? (
          <section className="flex min-w-0 flex-1 flex-col">{allPane}</section>
        ) : wide ? (
          <>
            <section ref={listRef} className="relative flex shrink-0 flex-col border-r" style={{ width: listW }}>
              {listPane}
              <ResizeEdge side={listRef} min={LIST_MIN} max={Math.max(LIST_MIN, width - READER_MIN)} onWidth={saveListW} />
            </section>
            <section className="flex min-w-0 flex-1 flex-col">{reader}</section>
          </>
        ) : (
          <section
            key={shownPane}
            className={cn(
              'flex min-w-0 flex-1 flex-col',
              paneMoved && (uid ? 'animate-[mx-slide-x-r_240ms_cubic-bezier(0.22,1,0.36,1)]' : 'animate-[mx-slide-x-l_240ms_cubic-bezier(0.22,1,0.36,1)]'),
            )}
          >
            {uid ? reader : listPane}
          </section>
        )}
      </div>
      {compose && <Compose key={`${compose.mode}-${compose.reply?.uid || compose.draft?.uid || 'new'}-${compose.restored ? 'r' : ''}`} init={compose} accounts={list} onClose={() => setCompose((c) => (c === compose ? null : c))} />}
      <AccountDialog
        open={!!dialog}
        onOpenChange={(o) => { if (!o) { setDialog(null); setAddAddress('') } }}
        account={(dialog || dialogKind) === 'edit' ? acc : null}
        address={(dialog || dialogKind) === 'add' ? addAddress : undefined}
        onSaved={(a) => dialog === 'add' && go({ a: a.id, f: 'INBOX', m: null })}
        onDeleted={(id) => go({ a: list.find((a) => a.id !== id)?.id || '', f: 'INBOX', m: null })}
      />
    </div>
  )
}
