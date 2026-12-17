// Team chats: the list, one chat (thread + composer), shared by the Team page and the side panel.
import * as React from 'react'
import { Link } from 'react-router'
import {
  ArrowLeft, BarChart3, Bell, BellOff, Check, CheckCheck, Clock, Copy, FileText, Loader2, LogOut, MessageCircleMore, MessageSquareShare, MoreHorizontal, Paperclip, Pencil, Pin, PinOff, RefreshCw, Reply, Search,
   Settings2, Smile, Sparkles, SquarePen, Trash2, UserPlus, Users, X,
} from 'lucide-react'
import {
  fileRawUrl, useTeamChat, useTeamConnections, useTeamDelete, useTeamEdit, useTeamLeave, useTeamMute, useTeamRead, useTeamReact, useTeamSend, useTeamSummarize,
  useTeamTyping, useTeamUpload, useTeamVote,
  type TeamChat, type TeamFile, type TeamMessage, type TeamState,
} from '@/lib/queries'
import { cn, store as ls } from '@/lib/utils'
import { enter, rise, useEnter, useListIntro } from '@/lib/presence'
import { fmtBytes, fmtDate } from '@/lib/format'
import { useLang, useT } from '@/i18n'
import {
  Button, DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, EmptyState, Input, Popover, PopoverContent, PopoverTrigger, Skeleton, Spinner,
  Tooltip, toast, useContextMenu, WithContextMenu,
} from '@/components/ui'
import { openFileViewer } from '@/features/files/viewerStore'
import { MessageBox, TuckedCard, TuckedHead } from '@/features/composer/MessageBox'
import type { Att } from '@/features/composer/AttachmentChip'
import { VoiceButton } from '@/features/voice/VoiceButton'
import { DRAFT_EVENT } from '@/lib/drafts'
import { insertAtCaret } from '@/features/composer/text'
import { Markdown, PLAIN_BLOCKS } from '@/components/ui/markdown'
import { confirm } from '@/components/ui/alert-dialog'
import { Avatar } from '@/features/profile/Avatar'
import { projectColor } from '@/features/tasks/model'
import { ForwardDialog, GroupDialog, NewChatDialog, PollDialog } from './Dialogs'
import { AddFriendDialog, useOpenDm } from './Friends'
import { ChatAvatar, chatTitle, friendsOf, nameOf, PersonAvatar, personOf, Tick, TypingDots, usePresence, useTypingLabel } from './people'
import { copyText, linkParts } from './text'
import { PinBar, PinMark, usePins } from './Pins'

/** fmtDate with only the given parts (its default date/time styles cannot be mixed with them). */
const fmt = (at: number, lang: string, opts: Intl.DateTimeFormatOptions) => fmtDate(at, lang, undefined, { dateStyle: undefined, timeStyle: undefined, ...opts })
const day = (at: number) => new Date(at * 1000).toDateString()
const clock = (at: number, lang: string) => fmt(at, lang, { hour: '2-digit', minute: '2-digit' })
function when(at: number, lang: string) {
  if (day(at) === day(Date.now() / 1000)) return clock(at, lang)
  return fmt(at, lang, Date.now() / 1000 - at < 6 * 86400 ? { weekday: 'short' } : { day: 'numeric', month: 'short' })
}
function dayLabel(at: number, lang: string, t: ReturnType<typeof useT>) {
  const now = Date.now() / 1000
  if (day(at) === day(now)) return t('team.today')
  if (day(at) === day(now - 86400)) return t('team.yesterday')
  return fmt(at, lang, { weekday: 'long', day: 'numeric', month: 'long' })
}

/* ------------------------------------------------------------------------------------------------ list */
export function ChatList({
  team, active, onOpen, onFriends, compact, query,
}: {
  team: TeamState | undefined; active: string | null; onOpen: (id: string) => void; onFriends: () => void; compact?: boolean
  /** the Team page: the search is the 🔍 of the list's head and New chat the page's button (no field, no friends row) */
  query?: string
}) {
  const t = useT()
  const lang = useLang()
  const typingLabel = useTypingLabel()
  const page = query !== undefined
  const [own, setQ] = React.useState('')
  const q = page ? query : own
  const [newOpen, setNewOpen] = React.useState(false)
  const [addOpen, setAddOpen] = React.useState(false)
  const [managing, setManaging] = React.useState<string | null>(null)
  const { data: cx } = useTeamConnections()
  const dm = useOpenDm(onOpen)
  const requests = cx?.contacts.filter((x) => x.status === 'request').length || 0
  const friends = friendsOf(team)
  const chats = (team?.chats || []).filter((c) => !q || chatTitle(team, c).toLowerCase().includes(q.toLowerCase()))
  const managed = managing ? team?.chats.find((c) => c.id === managing) : undefined
  // first visit: the conversations rise in, staggered (as the Sessions tree)
  const intro = useListIntro('team', !!team)
  // the Team page: a slower arrival every time it opens (the rows rise in one after the other, capped)
  const fx = useEnter(!!team) && page
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {!page && <div className={cn('flex items-center gap-2', compact ? 'p-2' : 'p-3')}>
        <div className="relative min-w-0 flex-1">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input value={q} onChange={(e) => setQ(e.target.value)} placeholder={t('team.search')} className="h-8 pl-8 text-[13px]" />
        </div>
        <Tooltip content={t('team.new')}>
          <Button size="icon-sm" variant="outline" onClick={() => setNewOpen(true)} aria-label={t('team.new')}>
            <SquarePen />
          </Button>
        </Tooltip>
      </div>}
      {requests > 0 && (
        <button
          type="button"
          onClick={onFriends}
          className="mx-2 mb-1 flex items-center gap-2 rounded-lg border border-primary/40 pointer-coarse:min-h-10 bg-primary/[0.06] px-3 py-2 text-left text-[12.5px] font-medium hover:bg-primary/10"
        >
          <UserPlus className="size-4 text-primary" />
          {t('team.cx.pending', { count: requests })}
        </button>
      )}
      {friends.length > 0 && !q && !page && (
        <div className="flex gap-1 overflow-x-auto px-2 pb-2 [scrollbar-width:none]" aria-label={t('team.friends.title')}>
          {friends.slice(0, 20).map(([id, p]) => (
            <button
              key={id}
              type="button"
              onClick={() => dm.open(id)}
              title={p.name}
              className="flex w-14 shrink-0 flex-col items-center gap-1 rounded-lg py-1.5 transition-colors hover:bg-muted"
            >
              <PersonAvatar person={p} size="lg" status />
              <span className="w-full truncate px-0.5 text-center text-[11px] text-muted-foreground">{p.name.split(' ')[0]}</span>
            </button>
          ))}
          <button type="button" onClick={() => setAddOpen(true)} title={t('team.friends.add')} className="flex w-14 shrink-0 flex-col items-center gap-1 rounded-lg py-1.5 transition-colors hover:bg-muted">
            <span className="inline-flex size-10 items-center justify-center rounded-full border border-dashed border-muted-foreground/40 text-muted-foreground">
              <UserPlus className="size-4" />
            </span>
            <span className="w-full truncate text-center text-[11px] text-muted-foreground">{t('team.friends.addShort')}</span>
          </button>
        </div>
      )}
      <div className={cn('min-h-0 flex-1 overflow-x-hidden overflow-y-auto p-1.5', !page && 'border-t')}>
        {!team && [0, 1, 2].map((i) => <Skeleton key={i} className="m-1 h-14" />)}
        {chats.map((c, i) => {
          const last = c.last
          const author = last ? (last.author === team?.me ? t('team.you') : personOf(team, last.author).name.split(' ')[0]) : ''
          const writing = team?.typing?.[c.id] || []
          const r = page ? enter(fx, 40 + Math.min(i, 10) * 35) : rise(intro, i)
          return (
            <WithContextMenu key={c.id} className="w-56" items={<ChatMenuItems team={team} chat={c} onManage={() => setManaging(c.id)} />}>
              <button
                  type="button"
                data-chat-row={c.id}
                onClick={() => onOpen(c.id)}
                style={r.style}
                className={cn(
                  'flex w-full min-w-0 items-center gap-3 rounded-lg px-2.5 py-2 text-left transition-colors hover:bg-muted',
                  active === c.id && 'bg-accent',
                  r.className,
                )}
              >
                <ChatAvatar team={team} chat={c} />
                <span className="min-w-0 flex-1">
                  <span className="flex items-baseline gap-2">
                    <span className={cn('truncate text-[14px] max-md:text-[15px]', c.unread && !c.muted ? 'font-semibold' : 'font-medium')}>{chatTitle(team, c)}</span>
                    {c.muted && <BellOff className="size-3 shrink-0 text-muted-foreground" />}
                    {last && <span className="ml-auto shrink-0 text-[11px] text-muted-foreground tabular-nums">{when(last.at, lang)}</span>}
                  </span>
                  <span className="flex items-center gap-2">
                    {writing.length ? (
                      <span className="flex min-w-0 items-center gap-1.5 text-[12.5px] text-primary">
                        <TypingDots className="shrink-0" />
                        <span className="truncate">{c.kind === 'dm' ? t('team.typing.short') : typingLabel(team, writing)}</span>
                      </span>
                    ) : (
                      <span className={cn('truncate text-[12.5px]', c.unread && !c.muted ? 'text-foreground' : 'text-muted-foreground')}>
                        {last ? (
                          <>
                            {(c.kind === 'group' || last.author === team?.me) && <span className="text-muted-foreground">{author} : </span>}
                            {last.deleted
                              ? t('team.msg.deleted')
                              : last.kind === 'poll'
                                ? `📊 ${last.text}`
                                : last.kind === 'summary'
                                  ? `✨ ${t('team.summaryShort')}`
                                  : `${last.files ? '📎 ' : ''}${last.text}`}
                          </>
                        ) : (
                          t('team.noMessage')
                        )}
                      </span>
                    )}
                    {c.unread > 0 && (
                      <span
                        className={cn(
                          'ml-auto inline-flex h-[18px] min-w-[18px] shrink-0 items-center justify-center rounded-full px-1 text-[10.5px] font-semibold',
                          c.muted ? 'bg-muted-foreground/25 text-foreground' : 'bg-primary text-primary-foreground',
                        )}
                      >
                        {c.unread}
                      </span>
                    )}
                  </span>
                </span>
              </button>
            </WithContextMenu>
          )
        })}
        {team && !chats.length && q && <p className="px-3 py-6 text-center text-[13px] text-muted-foreground">{t('team.noMatch')}</p>}
        {team && !team.chats.length && !q && (
          <div className="flex flex-col items-center gap-2 px-4 py-8 text-center">
            <p className="text-[13px] text-muted-foreground">{friends.length ? t('team.startHint') : t('team.friends.noneDesc')}</p>
            <Button size="sm" variant="outline" onClick={() => (friends.length ? setNewOpen(true) : setAddOpen(true))}>
              {friends.length ? <SquarePen /> : <UserPlus />} {friends.length ? t('team.new') : t('team.friends.add')}
            </Button>
          </div>
        )}
      </div>
      <NewChatDialog open={newOpen} onOpenChange={setNewOpen} team={team} onCreated={onOpen} onAddFriend={() => setAddOpen(true)} />
      <AddFriendDialog open={addOpen} onOpenChange={setAddOpen} />
      {managed && <GroupDialog open onOpenChange={(o) => !o && setManaging(null)} team={team} chat={managed} />}
    </div>
  )
}

/* ------------------------------------------------------------------------------------------------ one chat */
type Forward = { message: TeamMessage; text: string }
type Preset = 'hour' | 'two' | 'day' | 'last' | 'all'

export function ChatView({ team, chatId, onBack, compact, headerExtra, leading }: { team: TeamState | undefined; chatId: string; onBack?: () => void; compact?: boolean; headerExtra?: React.ReactNode; /** the Team page: its header is the page's (☰ on touch before the chat's name) */ leading?: React.ReactNode }) {
  const t = useT()
  const { data, isLoading, isError, isFetching, refetch } = useTeamChat(chatId)
  const failed = isError && !data
  const read = useTeamRead()
  const summarize = useTeamSummarize()
  const [forward, setForward] = React.useState<Forward | null>(null)
  const [replyTo, setReplyTo] = React.useState<TeamMessage | null>(null)
  const [editing, setEditing] = React.useState<TeamMessage | null>(null)
  const del = useTeamDelete()
  const [pollOpen, setPollOpen] = React.useState(false)
  // Summary: the messages chosen (null = not choosing)
  const [sel, setSel] = React.useState<Set<string> | null>(null)
  const [preset, setPreset] = React.useState<Preset | null>(null)
  const lastClick = React.useRef<string | null>(null)
  const [dragging, setDragging] = React.useState(false)
  const composer = React.useRef<{ add: (files: File[]) => void }>(null)
  const scroller = React.useRef<HTMLDivElement>(null)
  const chat = data?.chat || team?.chats.find((c) => c.id === chatId)
  const msgs = React.useMemo(() => data?.messages || [], [data?.messages])
  const me = team?.me || 'me'
  const title = chat ? chatTitle(team, chat) : ''
  const pickable = React.useMemo(() => msgs.filter((m) => m.kind !== 'summary' && m.kind !== 'info' && !m.deleted), [msgs])
  const byId = React.useMemo(() => new Map(msgs.map((m) => [m.id, m])), [msgs])
  const writing = team?.typing?.[chatId] || []
  const pins = usePins(chat, msgs)

  // Seen: everything shown is read (once per new message) - only once the messages are loaded (a failed load shows none).
  const lastAt = msgs.length ? msgs[msgs.length - 1].at : 0
  const unread = chat?.unread || 0
  const loaded = !!data
  React.useEffect(() => {
    if (loaded && unread > 0) read.mutate(chatId)
  }, [chatId, lastAt, unread, loaded])
  // Stick to the bottom on a new message / a summary being written.
  React.useLayoutEffect(() => {
    const el = scroller.current
    if (el && !sel) el.scrollTop = el.scrollHeight
  }, [chatId, msgs.length, summarize.isPending, isLoading, writing.length])

  const choose = (p: Preset) => {
    const now = Date.now() / 1000
    const lastSummary = [...msgs].reverse().find((m) => m.kind === 'summary')?.at || 0
    const from = p === 'hour' ? now - 3600 : p === 'two' ? now - 7200 : p === 'day' ? now - 86400 : p === 'last' ? lastSummary : 0
    setPreset(p)
    setSel(new Set(pickable.filter((m) => m.at > from).map((m) => m.id)))
  }
  const toggle = (id: string, range: boolean) => {
    if (!sel) return
    const next = new Set(sel)
    const ids = pickable.map((m) => m.id)
    if (range && lastClick.current && ids.includes(lastClick.current)) {
      const [a, b] = [ids.indexOf(lastClick.current), ids.indexOf(id)].sort((x, y) => x - y)
      for (const x of ids.slice(a, b + 1)) next.add(x)
    } else if (next.has(id)) next.delete(id)
    else next.add(id)
    lastClick.current = id
    setPreset(null)
    setSel(next)
  }
  const runSummary = () => {
    if (!sel || sel.size < 2) return
    summarize.mutate(
      { cid: chatId, ids: pickable.filter((m) => sel.has(m.id)).map((m) => m.id) },
      { onSuccess: () => toast.success(t('team.summaryDone')) },
    )
    setSel(null)
  }

  const sendLabel = (m: TeamMessage) => {
    const who = nameOf(team, m.author, t('team.you'))
    if (m.kind === 'summary') return t('team.fwd.fromSummary', { chat: title }) + '\n\n' + m.text + '\n\n'
    if (m.kind === 'poll' && m.poll) {
      const lines = m.poll.options.map((o) => `- ${o.label} : ${o.votes.map((v) => nameOf(team, v, t('team.you'))).join(', ') || '0'}`)
      return t('team.fwd.fromPoll', { chat: title, name: who }) + `\n\n**${m.poll.question}**\n${lines.join('\n')}\n\n`
    }
    const quoted = m.text ? '\n\n' + m.text.split('\n').map((l) => `> ${l}`).join('\n') : ''
    const files = m.files?.length ? '\n\n' + t('team.fwd.files', { count: m.files.length }) : ''
    return t('team.fwd.fromMessage', { chat: title, name: who }) + quoted + files + '\n\n'
  }

  const retry = failed ? <LoadError compact title={t('team.chatLoadError')} busy={isFetching} onRetry={() => refetch()} /> : null
  if (!chat) return <div className="flex flex-1 items-center justify-center">{isLoading ? <Spinner /> : retry}</div>
  // "Seen" under the user's last message: who read up to it
  const lastMine = [...msgs].reverse().find((m) => m.kind !== 'info')
  const seenBy = lastMine && lastMine.author === me && !lastMine.deleted && !lastMine.sending ? chat.members.filter((p) => (chat.seen?.[p] || 0) >= lastMine.at) : []
  const editLast = () => {
    const m = [...msgs].reverse().find((x) => x.author === me && x.kind === 'text' && !x.deleted && !x.sending)
    if (m) setEditing(m)
  }
  const remove = async (m: TeamMessage) => (await confirm({ title: t('team.msg.deleteConfirm'), destructive: true })) && del.mutate({ cid: chatId, mid: m.id })

  return (
    <div
      className="relative flex min-h-0 min-w-0 flex-1 flex-col"
      onDragOver={(e) => {
        if (e.dataTransfer.types.includes('Files')) {
          e.preventDefault()
          setDragging(true)
        }
      }}
      onDragLeave={(e) => {
        if (e.currentTarget === e.target || !e.currentTarget.contains(e.relatedTarget as Node)) setDragging(false)
      }}
      onDrop={(e) => {
        e.preventDefault()
        setDragging(false)
        const files = [...e.dataTransfer.files]
        if (files.length) composer.current?.add(files)
      }}
    >
      <header className={cn('flex shrink-0 items-center gap-2.5 border-b', compact ? 'min-h-[var(--header-h)] px-2 py-1.5' : 'min-h-[calc(var(--header-h)+var(--safe-top))] px-4 pt-[var(--safe-top)] max-md:gap-2 max-md:px-3 md:px-6')}>
        {leading}
        {onBack && (
          <Button size="icon-sm" variant="ghost" onClick={onBack} aria-label={t('common.back')}>
            <ArrowLeft />
          </Button>
        )}
        <ChatHeader team={team} chat={chat} title={title} compact={compact} writing={writing} />
        <ChatMenu team={team} chat={chat} />
        <Tooltip content={t('team.summarizeHint')}>
          <Button size="sm" variant={sel ? 'secondary' : 'outline'} className="gap-1.5" aria-label={t('team.summarize')} disabled={summarize.isPending || pickable.length < 2 || !!chat.left} onClick={() => (sel ? setSel(null) : choose(msgs.some((m) => m.kind === 'summary') ? 'last' : 'all'))}>
            {summarize.isPending ? <Spinner className="size-3.5" /> : <Sparkles className="size-3.5 text-primary" />}
            {!compact && <span className={headerExtra ? 'max-xl:hidden' : 'max-md:hidden'}>{t('team.summarize')}</span>}
          </Button>
        </Tooltip>
        {headerExtra}
      </header>
      <PinBar key={chatId} team={team} pins={pins} compact={compact} />

      <div ref={scroller} className={cn('min-h-0 flex-1 overflow-x-hidden overflow-y-auto', compact ? 'px-2.5 py-3' : 'px-4 py-4 md:px-8')}>
        <div className={cn('mx-auto flex min-w-0 flex-col', !compact && 'max-w-3xl')}>
          {isLoading && <Skeleton className="h-40" />}
          {retry}
          {msgs.map((m, i) => {
            const prev = msgs[i - 1]
            const next = msgs[i + 1]
            const newDay = !prev || day(prev.at) !== day(m.at)
            const card = m.kind !== 'text'
            const joinPrev = !newDay && !card && prev && prev.kind === 'text' && prev.author === m.author && m.at - prev.at < 300
            const joinNext = !card && next && next.kind === 'text' && next.author === m.author && next.at - m.at < 300 && day(next.at) === day(m.at)
            return (
              <React.Fragment key={m.id}>
                {newDay && <DaySeparator at={m.at} />}
                {m.kind === 'info' ? <InfoLine team={team} m={m} /> : <MessageRow
                  team={team}
                  chat={chat}
                  m={m}
                  mine={m.author === me}
                  showName={chat.kind === 'group' && !joinPrev}
                  showAvatar={!joinNext}
                  tight={!!joinPrev}
                  compact={compact}
                  selecting={!!sel && m.kind !== 'summary'}
                  selected={!!sel?.has(m.id)}
                  onSelect={(range) => toggle(m.id, range)}
                  onForward={(msg) => setForward({ message: msg, text: sendLabel(msg) })}
                  quoted={m.reply_to ? byId.get(m.reply_to) : undefined}
                  onReply={chat.left ? undefined : () => setReplyTo(m)}
                  pinned={pins.isPinned(m.id)}
                  onPin={chat.left ? undefined : () => pins.toggle(m)}
                  onEdit={() => setEditing(m)}
                  onDelete={() => remove(m)}
                />}
                {m === lastMine && seenBy.length > 0 && <SeenLine team={team} chat={chat} ids={seenBy} />}
              </React.Fragment>
            )
          })}
          {writing.length > 0 && !sel && <TypingRow team={team} ids={writing} />}
          {summarize.isPending && (
            <div className="mt-3 flex items-center gap-2.5 rounded-xl border border-dashed border-primary/40 bg-primary/5 px-4 py-3 text-[13px] text-muted-foreground">
              <Sparkles className="size-4 animate-pulse text-primary" />
              {t('team.summarizing')}
            </div>
          )}
        </div>
      </div>

      {sel ? (
        <SelectBar count={sel.size} preset={preset} compact={compact} onPreset={choose} onNone={() => (setSel(new Set()), setPreset(null))} onCancel={() => setSel(null)} onRun={runSummary} />
      ) : failed ? null : chat.left ? (
        <div className={cn('shrink-0 border-t bg-fill-1 text-center text-[13px] text-muted-foreground', compact ? 'p-3' : 'p-4')}>{t('team.group.leftNotice')}</div>
      ) : (
        <Composer
          key={chatId}
          ref={composer}
          chatId={chatId}
          title={title}
          compact={compact}
          onPoll={() => setPollOpen(true)}
          replyTo={replyTo}
          replyName={replyTo ? nameOf(team, replyTo.author, t('team.you')) : ''}
          onCancelReply={() => setReplyTo(null)}
          onRestoreReply={(m) => setReplyTo((cur) => cur || m)}
          editing={editing}
          onCancelEdit={() => setEditing(null)}
          onEditLast={editLast}
        />
      )}
      {dragging && (
        <div className="pointer-events-none absolute inset-2 z-20 flex items-center justify-center rounded-xl border-2 border-dashed border-primary bg-background/80 text-[14px] font-medium text-primary">
          <Paperclip className="mr-2 size-4" /> {t('team.dropFiles')}
        </div>
      )}
      <PollDialog open={pollOpen} onOpenChange={setPollOpen} chatId={chatId} />
      <ForwardDialog
        open={!!forward}
        onOpenChange={(o) => !o && setForward(null)}
        chatId={chatId}
        message={forward?.message || null}
        initialText={forward?.text || ''}
        suggestedTitle={title}
      />
    </div>
  )
}

/** A chat or the chats that could not be read, and Retry (the Team page too). */
export function LoadError({ compact, title, busy, onRetry }: { compact?: boolean; title: string; busy: boolean; onRetry: () => void }) {
  const t = useT()
  const action = (
    <Button variant="outline" size="sm" className="gap-1.5" disabled={busy} onClick={onRetry}>
      <RefreshCw className="size-3.5" />
      {t('common.retry')}
    </Button>
  )
  return <EmptyState compact={compact} tone="error" icon={MessageCircleMore} title={title} action={action} />
}

/** Who the chat is with: the person's name and presence (never their server address), or a group's members. */
function ChatHeader({ team, chat, title, compact, writing }: { team: TeamState | undefined; chat: TeamChat; title: string; compact?: boolean; writing: string[] }) {
  const t = useT()
  const presence = usePresence()
  const typingLabel = useTypingLabel()
  const members = chat.members.map((m) => [m, personOf(team, m)] as const)
  const online = members.filter(([, p]) => p.status === 'online').length
  const sub = writing.length ? (
    <span className="flex items-center gap-1.5 text-primary">
      <TypingDots />
      {chat.kind === 'dm' ? t('team.typing.short') : typingLabel(team, writing)}
    </span>
  ) : chat.kind === 'dm' ? (
    presence(members[0][1])
  ) : (
    `${t('team.members', { count: members.length + 1 })}${online ? ` · ${t('team.online', { count: online })}` : ''}`
  )
  const face = (
    <>
      <ChatAvatar team={team} chat={chat} size={compact ? 'md' : 'lg'} />
      <span className="min-w-0 flex-1 text-left">
        <span className="block truncate text-[14.5px] font-semibold">{title}</span>
        <span className="block truncate text-[12px] text-muted-foreground">{sub}</span>
      </span>
    </>
  )
  // min-w-24: the buttons next to it (Summarize, bubble, new chat) never squash who you talk to down to nothing
  if (chat.kind === 'dm') return <div className="flex min-w-24 flex-1 items-center gap-2.5">{face}</div>
  return (
    <Popover>
      <PopoverTrigger asChild>
        <button type="button" className="-my-1 flex min-w-24 flex-1 items-center gap-2.5 rounded-lg py-1 pr-2 transition-colors hover:bg-muted">
          {face}
        </button>
      </PopoverTrigger>
      <PopoverContent align="start" className="max-h-[min(70dvh,var(--radix-popover-content-available-height))] w-64 overflow-y-auto p-1.5">
        <div className="px-2 pt-1 pb-1.5 text-[11.5px] font-semibold tracking-wide text-muted-foreground uppercase">{t('team.members', { count: members.length + 1 })}</div>
        {[...members, [team?.me || 'me', personOf(team, team?.me || 'me')] as const].map(([id, p]) => (
          <div key={id} className="flex items-center gap-2.5 rounded-md px-2 py-1.5">
            <PersonAvatar person={p} size="md" status={id !== team?.me} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[13.5px] font-medium">
                {p.name}
                {id === team?.me && <span className="font-normal text-muted-foreground"> · {t('team.you')}</span>}
                {chat.admin === id && <span className="font-normal text-muted-foreground"> · {t('team.creator')}</span>}
              </span>
              {id !== team?.me && <span className="block truncate text-[11.5px] text-muted-foreground">{presence(p)}</span>}
            </span>
          </div>
        ))}
      </PopoverContent>
    </Popover>
  )
}

/** The chat's menu: mute; for a group, manage it (its creator) or leave it. */
function ChatMenu({ team, chat }: { team: TeamState | undefined; chat: TeamChat }) {
  const t = useT()
  const [manage, setManage] = React.useState(false)
  const admin = chat.kind === 'group' && chat.admin === team?.me && !chat.left
  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button size="icon-sm" variant="ghost" aria-label={t('common.more')} className="shrink-0 text-muted-foreground">
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="w-56">
          <ChatMenuItems team={team} chat={chat} onManage={() => setManage(true)} />
        </DropdownMenuContent>
      </DropdownMenu>
      {admin && <GroupDialog open={manage} onOpenChange={setManage} team={team} chat={chat} />}
    </>
  )
}

/** The items of a chat's menu: its header's "..." and the right click on it in the list. */
function ChatMenuItems({ team, chat, onManage }: { team: TeamState | undefined; chat: TeamChat; onManage: () => void }) {
  const t = useT()
  const mute = useTeamMute()
  const leave = useTeamLeave()
  const admin = chat.kind === 'group' && chat.admin === team?.me && !chat.left
  return (
    <>
      <DropdownMenuItem onSelect={() => mute.mutate({ cid: chat.id, muted: !chat.muted })}>
        {chat.muted ? <Bell className="size-4" /> : <BellOff className="size-4" />} {chat.muted ? t('team.mute.off') : t('team.mute.on')}
      </DropdownMenuItem>
      {admin && (
        <DropdownMenuItem onSelect={onManage}>
          <Settings2 className="size-4" /> {t('team.group.manage')}
        </DropdownMenuItem>
      )}
      {chat.kind === 'group' && !chat.left && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem destructive onSelect={async () => (await confirm({ title: t('team.group.leave'), description: t('team.group.leaveConfirm'), confirmText: t('team.group.leave') })) && leave.mutate(chat.id)}>
            <LogOut className="size-4" /> {t('team.group.leave')}
          </DropdownMenuItem>
        </>
      )}
    </>
  )
}

/** "Léa joined", "Tom left the group": a quiet line in the thread. */
function InfoLine({ team, m }: { team: TeamState | undefined; m: TeamMessage }) {
  const t = useT()
  return <div className="my-2 text-center text-[12px] text-muted-foreground">{t(`team.info.${m.info || 'joined'}`, { name: nameOf(team, m.author, t('team.you')) })}</div>
}

/** "Seen" (a private chat) or "Seen by Léa, Tom" (a group) under the user's last message. */
function SeenLine({ team, chat, ids }: { team: TeamState | undefined; chat: TeamChat; ids: string[] }) {
  const t = useT()
  const names = ids.map((id) => personOf(team, id).name.split(' ')[0])
  return (
    <div className="mt-1 flex items-center justify-end gap-1 px-1 text-[11px] text-muted-foreground">
      <CheckCheck className="size-3.5 text-primary" />
      {chat.kind === 'dm' ? t('team.seenMsg') : ids.length === chat.members.length ? t('team.seenAll') : t('team.seenBy', { names: names.join(', ') })}
    </div>
  )
}

/** The others writing right now: their faces and three dots, under the last message. */
function TypingRow({ team, ids }: { team: TeamState | undefined; ids: string[] }) {
  const typingLabel = useTypingLabel()
  return (
    <div className="mt-3 flex items-end gap-2 animate-in fade-in-0 slide-in-from-bottom-1" aria-live="polite">
      <span className="flex w-7 shrink-0 -space-x-2">
        {ids.slice(0, 2).map((id) => (
          <Avatar key={id} profile={personOf(team, id)} size="md" className="ring-2 ring-background" />
        ))}
      </span>
      <span className="inline-flex items-center gap-2 rounded-2xl bg-muted px-3.5 py-2.5 text-muted-foreground">
        <TypingDots />
        <span className="sr-only">{typingLabel(team, ids)}</span>
      </span>
    </div>
  )
}

function DaySeparator({ at }: { at: number }) {
  const t = useT()
  const lang = useLang()
  return (
    <div className="my-3 flex items-center gap-3 text-[11.5px] font-medium text-muted-foreground first:mt-0">
      <span className="h-px flex-1 bg-border" />
      {dayLabel(at, lang, t)}
      <span className="h-px flex-1 bg-border" />
    </div>
  )
}

/** Choosing the messages of a summary: quick ranges, then a click per message (Shift: a whole range). */
function SelectBar({
  count, preset, compact, onPreset, onNone, onCancel, onRun,
}: { count: number; preset: Preset | null; compact?: boolean; onPreset: (p: Preset) => void; onNone: () => void; onCancel: () => void; onRun: () => void }) {
  const t = useT()
  const presets: [Preset, string][] = [
    ['hour', t('team.sum.hour')], ['two', t('team.sum.two')], ['day', t('team.sum.day')], ['last', t('team.sum.sinceLast')], ['all', t('team.sum.all')],
  ]
  return (
    <div className={cn('shrink-0 border-t bg-background', compact ? 'p-2' : 'px-4 py-3 md:px-8')}>
      <div className={cn('mx-auto flex flex-col gap-2.5 rounded-xl border border-primary/40 bg-primary/[0.04] p-2.5', !compact && 'max-w-3xl')}>
        <div className="flex flex-wrap items-center gap-1.5">
          {presets.map(([p, label]) => (
            <button
              key={p}
              type="button"
              onClick={() => onPreset(p)}
              className={cn(
                'h-7 rounded-full border px-2.5 text-[12px] font-medium transition-colors pointer-coarse:h-10',
                preset === p ? 'border-primary bg-primary text-primary-foreground' : 'bg-background text-muted-foreground hover:border-primary/50 hover:text-foreground',
              )}
            >
              {label}
            </button>
          ))}
          <button type="button" onClick={onNone} className="h-7 px-1.5 pointer-coarse:h-10 text-[12px] text-muted-foreground hover:text-foreground">
            {t('team.sum.none')}
          </button>
        </div>
        <div className="flex items-center gap-2">
          <span className="flex-1 text-[12.5px] text-muted-foreground">{count ? t('team.sum.count', { count }) : t('team.sum.pick')}</span>
          <Button size="sm" variant="ghost" onClick={onCancel}>
            {t('common.cancel')}
          </Button>
          <Button size="sm" onClick={onRun} disabled={count < 2} className="gap-1.5">
            <Sparkles className="size-3.5" />
            {t('team.summarize')}
          </Button>
        </div>
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------------ one message */
/** What can be done to a message (Reply: not in a group the user left). */
type Acts = { onReply?: () => void; onEdit: () => void; onDelete: () => void; /** pin / unpin (not in a group the user left) */ onPin?: () => void; pinned?: boolean }
function MessageRow({
  team, chat, m, mine, showName, showAvatar, tight, compact, selecting, selected, onSelect, onForward, quoted, onReply, onEdit, onDelete, onPin, pinned,
}: Acts & {
  team: TeamState | undefined; chat: TeamChat; m: TeamMessage; mine: boolean; showName: boolean; showAvatar: boolean; tight: boolean; compact?: boolean
  selecting: boolean; selected: boolean; onSelect: (range: boolean) => void; onForward: (m: TeamMessage) => void; quoted?: TeamMessage
}) {
  const t = useT()
  const lang = useLang()
  const author = personOf(team, m.author)
  const card = m.kind !== 'text'
  const right = mine && !card
  // Right click = the message's menu (mouse only: a tap shows its tools on touch screens, a long press selects text).
  const ctx = useContextMenu({ disabled: selecting || m.deleted || m.sending, touch: false })
  return (
    <div
      {...ctx.props}
      id={`tm-${m.id}`}
      className={cn(
        'group/msg relative flex gap-2 rounded-xl outline-none',
        tight ? 'mt-0.5' : 'mt-3',
        selecting && 'cursor-pointer select-none -mx-2 px-2 py-0.5 transition-colors hover:bg-muted',
        selecting && selected && 'bg-primary/[0.07] hover:bg-primary/10',
      )}
      onClick={selecting ? (e) => onSelect(e.shiftKey) : undefined}
      tabIndex={selecting ? undefined : -1}
    >
      {selecting && (
        <span className="flex w-5 shrink-0 items-center self-center">
          <Tick on={selected} className="size-[18px] bg-background transition-colors" />
        </span>
      )}
      <div className={cn('flex min-w-0 flex-1 gap-2', right && 'flex-row-reverse')}>
        <span className="w-7 shrink-0 self-end">{(showAvatar || card) && <Avatar profile={author} size="md" />}</span>
        <div className={cn('flex min-w-0 flex-col', card ? 'flex-1' : 'max-w-[85%]', right && 'items-end')}>
          {(showName || card) && (
            <span className="mb-1 flex min-w-0 max-w-full items-baseline gap-2 px-1 text-[12px]">
              <span className="min-w-0 truncate font-semibold" style={{ color: mine ? undefined : projectColor(author.color || 'zinc') }}>
                {mine ? t('team.you') : author.name}
              </span>
              {!mine && author.peer && !author.contact && (
                <span className="shrink-0 text-muted-foreground" title={t('team.notContactHint')}>{t('team.notContact')}</span>
              )}
              {card && <span className="shrink-0 text-muted-foreground tabular-nums">{clock(m.at, lang)}</span>}
            </span>
          )}
          <div className={cn('relative flex max-w-full min-w-0 flex-col gap-1', right && 'items-end', selecting && 'pointer-events-none')}>
            {!!m.reply_to && (
              <button
                type="button"
                onClick={() => document.getElementById(`tm-${m.reply_to}`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })}
                className={cn('flex max-w-full min-w-0 items-stretch gap-2 rounded-lg bg-muted py-1 pr-2.5 pl-1 text-left text-[12px] hover:bg-muted', right && 'self-end')}
              >
                <span className="w-[3px] shrink-0 rounded-full bg-primary/60" />
                <span className="min-w-0">
                  <span className="block font-medium">{quoted ? nameOf(team, quoted.author, t('team.you')) : t('team.msg.unknown')}</span>
                  <span className="line-clamp-2 text-muted-foreground [overflow-wrap:anywhere]">
                    {!quoted ? '' : quoted.deleted ? t('team.msg.deleted') : quoted.kind === 'poll' ? `📊 ${quoted.poll?.question}` : quoted.text || `📎 ${quoted.files?.map((f) => f.name).join(', ')}`}
                  </span>
                </span>
              </button>
            )}
            {m.deleted ? (
              <div className="rounded-2xl border border-dashed px-3.5 py-2 text-[13px] text-muted-foreground italic">{t('team.msg.deleted')}</div>
            ) : (
              !!m.files?.length && <Files files={m.files} right={right} />
            )}
            {m.deleted ? null : m.kind === 'summary' ? (
              <SummaryCard m={m} />
            ) : m.kind === 'poll' ? (
              <PollCard team={team} chat={chat} m={m} />
            ) : m.text ? (
              <div
                className={cn(
                  'max-w-full rounded-2xl px-3.5 py-2 text-[14px] leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]',
                  mine ? 'bg-primary text-primary-foreground selection:bg-primary-foreground/35' : 'bg-muted text-foreground',
                  mine ? (tight ? 'rounded-tr-md' : '') : tight ? 'rounded-tl-md' : '',
                )}
              >
                <Linkified text={m.text} mine={mine} />
                <span className={cn('ml-2 inline-flex translate-y-0.5 items-center gap-1 text-[10.5px] tabular-nums', mine ? 'text-primary-foreground/70' : 'text-muted-foreground')}>
                  {pinned && <PinMark mine={mine} />}
                  {!!m.edited && <span>{t('team.msg.edited')}</span>}
                  {clock(m.at, lang)}
                  {mine && !!m.pending?.length && (
                    <span title={t('team.notDelivered', { names: m.pending.map((p) => personOf(team, p).name).join(', ') })}>
                      <Clock className="size-3" />
                    </span>
                  )}
                </span>
              </div>
            ) : null}
            {!selecting && !m.deleted && !m.sending && (
              <MessageTools team={team} chat={chat} m={m} mine={right} own={mine} compact={compact} onForward={() => onForward(m)} onReply={onReply} onEdit={onEdit} onDelete={onDelete} onPin={onPin} pinned={pinned} />
            )}
            {ctx.open && ctx.menu(<MessageMenuItems chat={chat} m={m} own={mine} onEdit={onEdit} onDelete={onDelete} onReply={onReply} onForward={() => onForward(m)} onPin={onPin} pinned={pinned} />, { className: 'w-48' })}
          </div>
          {!!m.reactions && Object.keys(m.reactions).length > 0 && <Reactions team={team} chat={chat} m={m} />}
          {!!m.sent?.length && (
            <div className={cn('mt-1 flex min-w-0 max-w-full flex-wrap gap-1', right && 'justify-end')}>
              {m.sent.map((s, i) => (
                <Link
                  key={i}
                  to={`/sessions/${s.session}`}
                  className="relative inline-flex min-w-0 max-w-full items-center gap-1 rounded-full border bg-background px-2 py-0.5 text-[11px] pointer-coarse:before:absolute pointer-coarse:before:-inset-y-2 pointer-coarse:before:inset-x-0 text-muted-foreground hover:border-primary/50 hover:text-foreground"
                >
                  <MessageSquareShare className="size-3 text-primary" />
                  <span className="min-w-0 truncate">{t('team.sentTo', { title: s.title || s.session })}</span>
                </Link>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

/** A message's text with its web links clickable (opened in a new tab, nothing else is interpreted). */
function Linkified({ text, mine }: { text: string; mine: boolean }) {
  const parts = linkParts(text)
  return (
    <>
      {parts.map((part, i) =>
        i % 2 ? (
          <a key={i} href={part} target="_blank" rel="noopener noreferrer nofollow" className={cn('underline underline-offset-2', mine ? 'decoration-primary-foreground/50' : 'text-primary decoration-primary/40')} onClick={(e) => e.stopPropagation()}>
            {part}
          </a>
        ) : (
          part
        ),
      )}
    </>
  )
}

/** Files of a message: pictures as thumbnails, other files as chips; a click opens the file viewer. */
function Files({ files: all, right }: { files: (TeamFile & { pending?: boolean; failed?: boolean })[]; right: boolean }) {
  const t = useT()
  const files = all.filter((f) => f.path)
  const waiting = all.filter((f) => !f.path)
  const paths = files.map((f) => f.path)
  const images = files.filter((f) => f.mime.startsWith('image/'))
  const others = files.filter((f) => !f.mime.startsWith('image/'))
  return (
    <div className={cn('flex max-w-full min-w-0 flex-col gap-1', right && 'items-end')}>
      {!!images.length && (
        <div className={cn('flex flex-wrap gap-1', right && 'justify-end')}>
          {images.map((f) => (
            <button key={f.path} type="button" onClick={() => openFileViewer(f.path, paths)} className="max-w-full overflow-hidden rounded-xl border bg-muted transition-opacity hover:opacity-90">
              <img src={fileRawUrl(f.path)} alt={f.name} loading="lazy" className={cn('block max-w-full object-cover', images.length > 1 ? 'size-36' : 'max-h-60 w-auto sm:max-w-[300px]')} />
            </button>
          ))}
        </div>
      )}
      {waiting.map((f) => (
        <span key={f.name} className={cn('flex max-w-full items-center gap-2.5 rounded-xl border border-dashed px-3 py-2 text-[12.5px]', f.failed ? 'text-destructive' : 'text-muted-foreground')}>
          {f.failed ? <X className="size-4" /> : <Loader2 className="size-4 animate-spin" />}
          <span className="min-w-0 truncate">{f.name}</span>
          <span className="shrink-0">{f.failed ? t('team.fileFailed') : `${fmtBytes(f.size)} · ${t('team.fileLoading')}`}</span>
        </span>
      ))}
      {others.map((f) => (
        <button
          key={f.path}
          type="button"
          onClick={() => openFileViewer(f.path, paths)}
          className="flex max-w-full min-w-0 items-center gap-2.5 rounded-xl border bg-card px-3 py-2 text-left sm:max-w-[300px] transition-colors hover:border-primary/50"
        >
          <span className="inline-flex size-8 shrink-0 items-center justify-center rounded-lg bg-primary/10 text-primary">
            <FileText className="size-4" />
          </span>
          <span className="min-w-0">
            <span className="block truncate text-[13px] font-medium">{f.name}</span>
            <span className="block text-[11.5px] text-muted-foreground">{fmtBytes(f.size)}</span>
          </span>
        </button>
      ))}
    </div>
  )
}

function MessageTools({
  team, chat, m, mine, own, compact, onForward, onReply, onEdit, onDelete, onPin, pinned,
}: Acts & { team: TeamState | undefined; chat: TeamChat; m: TeamMessage; mine: boolean; own: boolean; compact?: boolean; onForward: () => void }) {
  const t = useT()
  const react = useTeamReact()
  const [open, setOpen] = React.useState(false)
  const [menu, setMenu] = React.useState(false)
  const tool = 'inline-flex size-7 shrink-0 pointer-coarse:size-10 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground'
  return (
    <div
      className={cn(
        'absolute -top-3.5 z-10 flex w-max items-center gap-0.5 rounded-lg border bg-popover p-0.5 opacity-0 shadow-sm transition-opacity group-hover/msg:opacity-100 focus-within:opacity-100 group-focus-within/msg:opacity-100 pointer-coarse:pointer-events-none pointer-coarse:group-focus-within/msg:pointer-events-auto',
        (open || menu) && 'pointer-events-auto opacity-100',
        mine ? 'right-1' : 'left-1',
      )}
    >
      {onReply && !chat.left && (
        <Tooltip content={t('team.msg.reply')}>
          <button type="button" onClick={onReply} className={tool} aria-label={t('team.msg.reply')}>
            <Reply className="size-4" />
          </button>
        </Tooltip>
      )}
      <Popover open={open} onOpenChange={setOpen}>
        <PopoverTrigger asChild>
          <button type="button" className={tool} aria-label={t('team.react')}>
            <Smile className="size-4" />
          </button>
        </PopoverTrigger>
        <PopoverContent side="top" className="flex w-auto gap-0.5 p-1">
          {(team?.reactions || []).map((e) => (
            <button
              key={e}
              type="button"
              className="inline-flex size-8 items-center justify-center rounded-md text-lg transition-transform hover:scale-125 hover:bg-accent"
              onClick={() => {
                react.mutate({ cid: chat.id, mid: m.id, emoji: e })
                setOpen(false)
              }}
            >
              {e}
            </button>
          ))}
        </PopoverContent>
      </Popover>
      <Tooltip content={t('team.forward')}>
        <button type="button" onClick={onForward} className="inline-flex h-7 items-center gap-1 rounded-md px-1.5 text-[12px] font-medium text-primary hover:bg-primary/10 shrink-0 pointer-coarse:h-10 pointer-coarse:px-3" aria-label={t('team.forward')}>
          <MessageSquareShare className="size-4" />
          {!compact && t('team.toSession')}
        </button>
      </Tooltip>
      <DropdownMenu open={menu} onOpenChange={setMenu}>
        <DropdownMenuTrigger asChild>
          <button type="button" className={tool} aria-label={t('common.more')}>
            <MoreHorizontal className="size-4" />
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align={mine ? 'end' : 'start'} className="w-48">
          <MessageMenuItems chat={chat} m={m} own={own} onEdit={onEdit} onDelete={onDelete} onPin={onPin} pinned={pinned} />
        </DropdownMenuContent>
      </DropdownMenu>
    </div>
  )
}

/** A message's menu: its "..." (copy, edit, delete) and, on a right click, Reply and Forward first. */
function MessageMenuItems({
  chat, m, own, onEdit, onDelete, onReply, onForward, onPin, pinned,
}: Acts & { chat: TeamChat; m: TeamMessage; own: boolean; onForward?: () => void }) {
  const t = useT()
  const copy = () => {
    void copyText(m.text, () => toast.success(t('team.copied')), () => toast.error(t('team.copyFailed')))
  }
  return (
    <>
      {onReply && !chat.left && (
        <DropdownMenuItem onSelect={onReply}>
          <Reply className="size-4" /> {t('team.msg.reply')}
        </DropdownMenuItem>
      )}
      {onForward && (
        <DropdownMenuItem onSelect={onForward}>
          <MessageSquareShare className="size-4" /> {t('team.forward')}
        </DropdownMenuItem>
      )}
      {(onReply || onForward) && <DropdownMenuSeparator />}
      {onPin && (
        <DropdownMenuItem onSelect={onPin}>
          {pinned ? <PinOff className="size-4" /> : <Pin className="size-4" />} {pinned ? t('team.pins.unpin') : t('team.pins.pin')}
        </DropdownMenuItem>
      )}
      {!!m.text && (
        <DropdownMenuItem onSelect={copy}>
          <Copy className="size-4" /> {t('team.copy')}
        </DropdownMenuItem>
      )}
      {own && m.kind === 'text' && !chat.left && (
        <DropdownMenuItem onSelect={onEdit}>
          <Pencil className="size-4" /> {t('team.msg.edit')}
        </DropdownMenuItem>
      )}
      {own && !chat.left && (
        <>
          <DropdownMenuSeparator />
          <DropdownMenuItem destructive onSelect={onDelete}>
            <Trash2 className="size-4" /> {t('team.msg.delete')}
          </DropdownMenuItem>
        </>
      )}
    </>
  )
}

function Reactions({ team, chat, m }: { team: TeamState | undefined; chat: TeamChat; m: TeamMessage }) {
  const react = useTeamReact()
  const me = team?.me || 'me'
  return (
    <div className="mt-1 flex flex-wrap gap-1 px-1">
      {Object.entries(m.reactions || {}).map(([e, who]) => (
        <Tooltip key={e} content={who.map((w) => (w === me ? '✓' : personOf(team, w).name)).join(', ')}>
          <button
            type="button"
            onClick={() => react.mutate({ cid: chat.id, mid: m.id, emoji: e })}
            className={cn(
              'inline-flex h-6 items-center gap-1 rounded-full border px-1.5 text-[12px] tabular-nums transition-colors pointer-coarse:h-10 pointer-coarse:px-2.5',
              who.includes(me) ? 'border-primary/50 bg-primary/10 text-foreground' : 'bg-background text-muted-foreground hover:bg-accent',
            )}
          >
            <span>{e}</span>
            {who.length}
          </button>
        </Tooltip>
      ))}
    </div>
  )
}

/** A summary may come from another server: no remote picture (it would tell its owner who reads it, and when), and
 *  no live card (a ```pr-review block would be one click from a review published in the owner's name). */
const SUMMARY_PARTS = { ...PLAIN_BLOCKS, img: ({ alt }: { alt?: string }) => (alt ? <span className="text-muted-foreground">[{alt}]</span> : null) }

function SummaryCard({ m }: { m: TeamMessage }) {
  const t = useT()
  const s = m.summary
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border border-primary/30 bg-gradient-to-b from-primary/[0.07] to-transparent">
      <div className="flex items-center gap-2 border-b border-primary/20 px-3.5 py-2 text-[12px] font-medium">
        <Sparkles className="size-3.5 text-primary" />
        {t('team.summaryBy')}
        {s && <span className="ml-auto font-normal text-muted-foreground">{t('team.summaryOf', { count: s.count })}</span>}
      </div>
      <Markdown components={SUMMARY_PARTS} className="min-w-0 px-3.5 py-2.5 text-[13.5px] [overflow-wrap:anywhere] [&_p]:my-1.5 [&_pre]:max-w-full [&_pre]:overflow-x-auto [&_table]:block [&_table]:max-w-full [&_table]:overflow-x-auto [&_ul]:my-1">{m.text}</Markdown>
    </div>
  )
}

/** A poll: round buttons for one choice, square boxes when several answers are allowed. */
function PollCard({ team, chat, m }: { team: TeamState | undefined; chat: TeamChat; m: TeamMessage }) {
  const t = useT()
  const vote = useTeamVote()
  const me = team?.me || 'me'
  const poll = m.poll!
  const voters = new Set(poll.options.flatMap((o) => o.votes)).size
  const max = Math.max(1, ...poll.options.map((o) => o.votes.length))
  return (
    <div className="min-w-0 overflow-hidden rounded-xl border bg-card">
      <div className="flex items-center gap-2 px-3.5 pt-3 pb-1">
        <BarChart3 className="size-4 text-primary" />
        <span className="text-[11px] font-medium tracking-wide text-muted-foreground uppercase">{poll.multi ? t('team.poll.multi') : t('team.poll.single')}</span>
      </div>
      <div className="px-3.5 pb-2 text-[15px] font-semibold [overflow-wrap:anywhere]">{poll.question}</div>
      <div className="flex flex-col gap-1.5 px-2.5 pb-2.5">
        {poll.options.map((o) => {
          const pct = voters ? Math.round((o.votes.length / voters) * 100) : 0
          const mineVote = o.votes.includes(me)
          return (
            <button
              key={o.id}
              type="button"
              onClick={() => vote.mutate({ cid: chat.id, mid: m.id, option: o.id })}
              className={cn('relative flex items-center gap-2.5 overflow-hidden rounded-lg border px-3 py-2 text-left transition-colors pointer-coarse:min-h-10 hover:border-primary/50', mineVote && 'border-primary/60')}
            >
              <span
                className={cn('absolute inset-y-0 left-0 transition-[width] duration-500', mineVote ? 'bg-primary/15' : 'bg-muted', o.votes.length === max && voters > 0 && !mineVote && 'bg-muted-foreground/15')}
                style={{ width: `${pct}%` }}
              />
              <Tick on={mineVote} size="size-2.5" className={cn('relative size-4 shrink-0', poll.multi && 'rounded-[4px]')} />
              <span className="relative min-w-0 flex-1 truncate text-[13.5px] font-medium">{o.label}</span>
              <span className="relative flex -space-x-1.5">
                {o.votes.slice(0, 4).map((v) => (
                  <Avatar key={v} profile={personOf(team, v)} size="sm" className="ring-2 ring-card" />
                ))}
              </span>
              <span className="relative w-9 text-right text-[12px] text-muted-foreground tabular-nums">{pct}%</span>
            </button>
          )
        })}
      </div>
      <div className="flex items-center gap-2 border-t px-3.5 py-2 text-[11.5px] text-muted-foreground">
        <Users className="size-3.5" />
        {t('team.poll.voters', { count: voters })}
      </div>
    </div>
  )
}

/* ------------------------------------------------------------------------------------------------ composer */
type Pending = { key: string; name: string; file?: TeamFile; failed?: boolean }

/* The text being written in a chat is kept in localStorage (`mx-draft:team:<chat>`, cleared at sign-out with the
 * session drafts): another page, another chat or a reload unmounts the box, the text is there when it comes back. */
const teamDraftKey = (chatId: string) => `mx-draft:team:${chatId}`
const loadTeamDraft = (chatId: string) => ls.get(teamDraftKey(chatId)) || ''
const saveTeamDraft = (chatId: string, text: string) => (text ? ls.set(teamDraftKey(chatId), text) : ls.remove(teamDraftKey(chatId)))

function Composer({
  chatId, title, compact, onPoll, replyTo, replyName, onCancelReply, onRestoreReply, editing, onCancelEdit, onEditLast, ref,
}: {
  chatId: string; title: string; compact?: boolean; onPoll: () => void; replyTo: TeamMessage | null; replyName: string; onCancelReply: () => void
  onRestoreReply: (m: TeamMessage) => void
  editing: TeamMessage | null; onCancelEdit: () => void; onEditLast: () => void; ref?: React.Ref<{ add: (files: File[]) => void }>
}) {
  const t = useT()
  const send = useTeamSend()
  const edit = useTeamEdit()
  const draft = React.useRef('')
  const upload = useTeamUpload()
  const typing = useTeamTyping()
  const lastTyping = React.useRef(0)
  // One box per chat (the parent keys it by chat): the draft of this chat, saved as it is typed - not while a sent
  // message is being edited (that text is not a draft).
  const [text, setText] = React.useState(() => loadTeamDraft(chatId))
  const [pending, setPending] = React.useState<Pending[]>([])
  const input = React.useRef<HTMLTextAreaElement>(null)
  const alive = React.useRef(true)
  React.useEffect(() => {
    alive.current = true
    input.current?.focus()
    return () => {
      alive.current = false
    }
  }, [])
  React.useEffect(() => {
    if (!editing) saveTeamDraft(chatId, text)
  }, [chatId, text, editing])
  // Written from outside the box (a dictation that ended while it was gone): show it - except while a sent message is
  // edited: the box holds that message, so the draft only waits for the end of the edit.
  const editingNow = React.useRef(editing)
  editingNow.current = editing
  React.useEffect(() => {
    const onDraft = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== `team:${chatId}`) return
      if (editingNow.current) draft.current = loadTeamDraft(chatId)
      else setText(loadTeamDraft(chatId))
    }
    window.addEventListener(DRAFT_EVENT, onDraft)
    return () => window.removeEventListener(DRAFT_EVENT, onDraft)
  }, [chatId])
  // editing a message: its text in the box (the draft comes back after); replying: the focus. Only the step from
  // writing to editing keeps the draft: going from one edited message to another, the box holds the first one's text.
  const wasEditing = React.useRef(false)
  React.useEffect(() => {
    if (editing) {
      if (!wasEditing.current) draft.current = text
      setText(editing.text)
    }
    wasEditing.current = !!editing
    input.current?.focus()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [editing?.id, replyTo?.id])
  const stopEditing = () => {
    setText(draft.current)
    onCancelEdit()
  }
  const add = (files: File[]) => {
    if (editingNow.current) return // an edit changes the text only: a file added now would leave with the next message
    const batch = files.map((f, i) => ({ key: `${Date.now()}-${i}-${f.name}`, name: f.name }))
    setPending((p) => [...p, ...batch])
    // mutateAsync: mutate's own callbacks only run for the last call, a second drop during an upload left the first stuck
    upload.mutateAsync(files).then(
      (r) => setPending((p) => p.map((x) => { const i = batch.findIndex((b) => b.key === x.key); return i >= 0 ? { ...x, file: r.files[i] } : x })),
      () => setPending((p) => p.map((x) => (batch.some((b) => b.key === x.key) ? { ...x, failed: true } : x))),
    )
  }
  // the drop zone is the whole chat (ChatView): its files come here
  React.useImperativeHandle(ref, () => ({ add }))
  const uploading = pending.some((p) => !p.file && !p.failed)
  const ready = pending.filter((p) => p.file)
  const submit = (heard?: string) => {
    const typed = text.trim()
    const v = heard ? [typed, heard].filter(Boolean).join('\n\n') : typed
    if (editing) {
      if (!v && !editing.files?.length) return
      edit.mutate({ cid: chatId, mid: editing.id, text: v })
      return stopEditing()
    }
    if ((!v && !ready.length) || uploading) return
    const files = ready.map((p) => p.file!)
    const sent = pending
    const reply = replyTo
    setText('')
    setPending([])
    lastTyping.current = 0
    // A failed send puts its text back, in the box or (the box is gone: another page) in the chat's draft; in the box
    // its files and the message it answered come back too.
    send.mutateAsync({ cid: chatId, text: v, files, reply_to: reply?.id }).catch(() => {
      const join = (cur: string) => [v, cur].filter(Boolean).join('\n\n')
      if (alive.current) {
        setText(join)
        setPending((p) => [...sent, ...p])
        if (reply) onRestoreReply(reply)
      } else saveTeamDraft(chatId, join(loadTeamDraft(chatId)))
    })
    onCancelReply()
  }
  // The files of the message, drawn as in every other box (Team uploads give no progress: "…" until done).
  const atts: Att[] = pending.map((p) => ({
    lid: p.key,
    name: p.file?.name || p.name,
    size: p.file?.size || 0,
    path: p.file?.path || null,
    progress: p.file ? 1 : -1,
    error: p.failed ? t('common.failed') : null,
    preview: p.file?.mime.startsWith('image/') ? fileRawUrl(p.file.path) : null,
  }))
  // Dictation: put at the caret for review, or sent at once (voice setting "send automatically") when it can be.
  const onTranscript = (heard: string, autoSend: boolean) => {
    if (autoSend && !editing && !uploading) return submit(heard)
    const next = insertAtCaret(input.current, text, heard)
    setText(next.text)
    requestAnimationFrame(() => {
      input.current?.focus({ preventScroll: true })
      input.current?.setSelectionRange(next.caret, next.caret)
    })
  }
  const voice = React.useRef(onTranscript)
  voice.current = onTranscript
  const onVoice = React.useCallback((heard: string, autoSend: boolean) => voice.current(heard, autoSend), [])
  const banner = editing || replyTo
  return (
    <MessageBox
      compact={compact}
      widthClassName="max-w-3xl md:px-5"
      above={
        <TuckedCard open={!!banner}>
          {banner && (
            <TuckedHead icon={editing ? <Pencil /> : <Reply />} onClose={editing ? stopEditing : onCancelReply} closeLabel={t('common.cancel')} className="pb-4.5">
              <span className="font-medium text-foreground">{editing ? t('team.msg.editing') : t('team.msg.replyingTo', { name: replyName })}</span>
              {!editing && replyTo && <> · {replyTo.text || replyTo.poll?.question || replyTo.files?.map((f) => f.name).join(', ')}</>}
            </TuckedHead>
          )}
        </TuckedCard>
      }
      atts={atts}
      onRemoveAtt={(lid) => setPending((x) => x.filter((y) => y.key !== lid))}
      textareaRef={input}
      textarea={{
        value: text,
        onChange: (e) => {
          setText(e.target.value)
          const now = Date.now()
          if (!editing && e.target.value.trim() && now - lastTyping.current > 2500) {
            lastTyping.current = now
            typing.mutate(chatId)
          }
        },
        onPaste: (e) => {
          const files = [...e.clipboardData.files]
          if (files.length) {
            e.preventDefault()
            add(files)
          }
        },
        onKeyDown: (e) => {
          if (e.nativeEvent.isComposing) return
          if (e.key === 'Enter' && (e.metaKey || e.ctrlKey || !e.shiftKey)) {
            // as in every box: on a touch keyboard Enter is a new line, the button sends
            if (!e.metaKey && !e.ctrlKey && window.matchMedia('(pointer: coarse)').matches) return
            e.preventDefault()
            submit()
          } else if (e.key === 'Escape' && (editing || replyTo)) {
            e.preventDefault()
            if (editing) stopEditing()
            else onCancelReply()
          } else if (e.key === 'ArrowUp' && !text && !editing && !pending.length) {
            e.preventDefault()
            onEditLast()
          }
        },
        maxRows: 8,
        placeholder: t('team.placeholder', { chat: title }),
      }}
      onFiles={editing ? undefined : add}
      attachLabel={t('team.attach')}
      toolbar={
        <Tooltip content={t('team.poll.new')}>
          <Button size="icon-sm" variant="ghost" onClick={onPoll} aria-label={t('team.poll.new')}>
            <BarChart3 />
          </Button>
        </Tooltip>
      }
      voice={editing ? null : <VoiceButton draftKey={`team:${chatId}`} onTranscript={onVoice} />}
      send={{
        onClick: () => submit(),
        disabled: editing ? !text.trim() && !editing.files?.length : (!text.trim() && !ready.length) || uploading,
        label: editing ? t('team.msg.save') : t('team.send'),
        icon: editing ? <Check /> : undefined,
      }}
      reason={uploading ? t('sessions.composer.uploading') : null}
    />
  )
}
