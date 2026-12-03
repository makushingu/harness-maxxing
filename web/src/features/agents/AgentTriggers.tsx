// What starts an agent ("When it works" in its profile panel): its schedules (normal Claude cron jobs in its folder,
// also on the Crons page), its feed triggers (a webhook made for it is a feed source + a trigger on it: its address,
// what came in, a test), its new-mail triggers (read-only here: set in its settings, E-mail section) and its Telegram
// thread, then its pending follow-ups (one run later, `maxxing agents later`), each with a cancel button.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { AlarmClock, Bot, ChevronRight, Clock, Mail, X, MoreHorizontal, Pencil, Play, Plus, Rss, Send, Trash2, Webhook } from 'lucide-react'
import { useLang, useT } from '@/i18n'
import { agentKeys, useAgents, useMailAccounts, useSettings, useAddAgentCron, useCancelAgentLater, useAddAgentWebhook, useDeleteCron, usePatchAgent, usePatchCron, useRunCron, useTestAgentTrigger } from '@/lib/queries'
import type { AgentChainOn, AgentDetail, AgentTrigger, AgentTriggerInput, AgentWebhookKind, AgentWebhookResult, Cron } from '@/lib/types'
import { fmtRelative } from '@/lib/format'
import { cn } from '@/lib/utils'
import {
  Button, confirm, CopyButton, Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DropdownMenu, DropdownMenuContent,
  DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger, FormField, Input, Label, Select, Sensitive, Switch, Textarea, toast,
  useContextMenu, WithContextMenu,
} from '@/components/ui'
import { Callout } from '@/features/common'
import { CronEditor, type EditorSeed } from '@/features/crons/CronEditor'
import { SchedulePicker } from '@/features/crons/SchedulePicker'
import { FeedTriggerFields, WebhookKindSelect, WebhookMade, agoText, triggerSummary, useSandboxAutoNote } from './parts'

/** "When it works": the agent's triggers as sentences (schedules, webhooks with their address and what came in,
 * feed filters, Telegram), each switchable, then one row that adds one (a menu). */
export function AgentTriggers({ agent: a, onMailSettings }: { agent: AgentDetail; onMailSettings?: () => void }) {
  const t = useT()
  const { data: settings } = useSettings()
  const mailOn = !!settings?.mail_page
  const watching = (a.mail || []).filter((g) => g.trigger?.enabled)
  const { data: mailboxes } = useMailAccounts(mailOn && watching.length > 0)
  const lang = useLang()
  const patch = usePatchAgent()
  const test = useTestAgentTrigger()
  const cancelLater = useCancelAgentLater()
  const [cronSeed, setCronSeed] = React.useState<EditorSeed | null>(null)
  const [addCron, setAddCron] = React.useState(false)
  const [feedEdit, setFeedEdit] = React.useState<AgentTriggerInput | null>(null)
  const [chainEdit, setChainEdit] = React.useState<AgentTriggerInput | null>(null)
  const { data: allAgents } = useAgents()
  const agentName = (path?: string) => allAgents?.agents.find((x) => x.path === path)?.display_name || path?.split('/').pop() || ''
  const [hook, setHook] = React.useState(false)
  const qc = useQueryClient()
  const refresh = () => qc.invalidateQueries({ queryKey: agentKeys.all })

  const boxedNote = useSandboxAutoNote()
  const saveTriggers = (list: AgentTriggerInput[], onSuccess?: () => void) =>
    patch.mutate({ path: a.path, triggers: list.map((x) => ({ ...x, kind: x.kind || 'feed' })) }, { onSuccess: (r) => (boxedNote(r), onSuccess?.()) })
  const toInput = (x: AgentTrigger): AgentTriggerInput =>
    x.kind === 'agent'
      ? { id: x.id, kind: 'agent', enabled: x.enabled, agent: x.agent, on: x.on, match: x.match, prompt: x.prompt }
      : { id: x.id, kind: 'feed', enabled: x.enabled, source: x.source, levels: x.levels, match: x.match, prompt: x.prompt, hook_id: x.hook_id }
  // a trigger edited (or added) in a dialog, saved with the others; the dialog closes once saved
  const upsert = (v: AgentTriggerInput, done: () => void) =>
    saveTriggers(v.id ? a.triggers.map((y) => (y.id === v.id ? v : toInput(y))) : [...a.triggers.map(toInput), v], done)
  const hooks = new Map((a.webhooks || []).map((h) => [h.id, h]))

  return (
    <div className="grid min-w-0 grid-cols-[minmax(0,1fr)] gap-2" data-testid="agent-triggers">
      {a.crons.map((j) => (
        <CronRow key={j.id} job={j} onEdit={() => setCronSeed({ mode: 'edit', job: j })} onChanged={refresh} />
      ))}
      {a.triggers.map((x) => {
        const h = x.hook_id ? hooks.get(x.hook_id) : undefined
        const st = a.trigger_stats?.[x.id]
        const triggerItems = (
          <>
            <DropdownMenuItem onSelect={() => (x.kind === 'agent' ? setChainEdit(toInput(x)) : setFeedEdit(toInput(x)))}>
              <Pencil /> {t('common.edit')}
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              destructive
              onSelect={async () => {
                if (!(await confirm({ title: t('agents.trigger.removeTitle'), description: x.hook_id ? t('agents.trigger.removeHookDesc') : undefined, destructive: true, confirmText: t('common.remove') }))) return
                saveTriggers(a.triggers.filter((y) => y.id !== x.id).map(toInput))
              }}
            >
              <Trash2 /> {t('common.remove')}
            </DropdownMenuItem>
          </>
        )
        return (
          <WithContextMenu key={x.id} items={triggerItems}>
            <div className="grid grid-cols-[minmax(0,1fr)] gap-2 rounded-xl border bg-card px-3 py-2.5" data-testid="agent-trigger">
              <div className="flex items-center gap-2">
                {x.kind === 'agent' ? <Bot className="size-4 shrink-0 text-primary" /> : x.hook_id ? <Webhook className="size-4 shrink-0 text-primary" /> : <Rss className="size-4 shrink-0 text-primary" />}
                <span className="min-w-0 flex-1 text-sm">
                  <Sensitive length={10}>
                    {x.kind === 'agent'
                      ? t(`agents.when.after.${x.on || 'ok'}` as 'agents.when.after.ok', { name: agentName(x.agent) }) + (x.match ? ` · ${t('agents.trigger.matchShort', { match: x.match })}` : '')
                      : x.hook_id
                      ? !h || h.kind === 'generic'
                        ? t('agents.when.webhookAny')
                        : t('agents.when.webhook', { service: t(`agents.hook.${h.kind}` as 'agents.hook.generic') })
                      : t('agents.when.feed', { source: triggerSummary(t, x) })}
                  </Sensitive>
                </span>
                <Switch
                  checked={x.enabled !== false}
                  onCheckedChange={(v) => saveTriggers(a.triggers.map((y) => (y.id === x.id ? { ...toInput(y), enabled: v } : toInput(y))))}
                  aria-label={t('agents.trigger.enabled')}
                />
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="ghost" size="icon-sm" aria-label={t('common.more')}>
                      <MoreHorizontal />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">{triggerItems}</DropdownMenuContent>
                </DropdownMenu>
              </div>
              {h && (
                <div className="flex items-center gap-1 rounded-lg bg-muted py-0.5 pr-0.5 pl-2">
                  <code className="min-w-0 flex-1 truncate font-mono text-[11px]" data-testid="agent-trigger-url">
                    <Sensitive>{h.url}</Sensitive>
                  </code>
                  <CopyButton text={h.url} />
                </div>
              )}
              {h && h.kind !== 'generic' && !h.has_secret && <p className="text-xs text-warning">{t('agents.when.noSecret')}</p>}
              {x.prompt && (
                <p className="truncate text-xs text-muted-foreground">
                  <Sensitive length={12}>{x.prompt}</Sensitive>
                </p>
              )}
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
                <span className={cn('size-1.5 rounded-full', st?.events ? 'bg-success' : 'bg-muted-foreground/40')} aria-hidden />
                <span className="min-w-0 flex-1">
                  {x.kind === 'agent' && allAgents && !allAgents.agents.some((y) => y.path === x.agent) ? (
                    <span className="text-warning">{t('agents.when.afterGone')}</span>
                  ) : st?.events && st.last_event_at ? (
                    t(x.kind === 'agent' ? 'agents.when.afterStarted' : 'agents.when.received', { count: st.events, when: agoText(st.last_event_at, lang, t) })
                  ) : (
                    t(x.kind === 'agent' ? 'agents.when.afterNone' : 'agents.when.noneReceived')
                  )}
                </span>
                <Button
                  variant="link"
                  size="sm"
                  className="h-auto p-0 text-xs"
                  loading={test.isPending && test.variables?.tid === x.id}
                  disabled={!a.enabled || x.enabled === false}
                  onClick={() => test.mutate({ path: a.path, tid: x.id }, { onSuccess: () => toast.success(t('agents.when.testSent')) })}
                  data-testid="agent-trigger-test"
                >
                  {t(x.kind === 'agent' ? 'agents.when.afterTest' : 'agents.when.test')}
                </Button>
              </div>
              {h?.kind === 'generic' && (
                <details className="text-xs text-muted-foreground">
                  <summary className="cursor-pointer hover:text-foreground">{t('agents.when.howTo')}</summary>
                  <p className="mt-1">{t('agents.when.howToGeneric')}</p>
                  <code className="mt-1 block rounded-md bg-muted px-2 py-1 font-mono text-[11px] break-all">{'{"title": "…", "body": "…", "level": "info", "id": "unique-id"}'}</code>
                </details>
              )}
            </div>
          </WithContextMenu>
        )
      })}
      {mailOn &&
        watching.map((g) => (
          <button
            key={g.account}
            type="button"
            onClick={onMailSettings}
            className="flex items-center gap-2 rounded-xl border bg-card px-3 py-2.5 text-left hover:bg-muted"
            data-testid="agent-mail-trigger-row"
          >
            <Mail className="size-4 shrink-0 text-primary" />
            <span className="min-w-0 flex-1 truncate text-sm">
              <Sensitive length={10}>
                {t('agents.mail.when', { address: mailboxes?.find((x) => x.id === g.account)?.address || g.account, folder: g.trigger?.folder || 'INBOX' })}
              </Sensitive>
            </span>
            <ChevronRight className="size-4 shrink-0 text-muted-foreground" />
          </button>
        ))}
      {a.telegram && (
        <div className="flex items-center gap-2 rounded-xl border bg-card px-3 py-2.5">
          <Send className="size-4 shrink-0 text-primary" />
          <span className="min-w-0 flex-1 text-sm">{t('agents.when.telegram')}</span>
          <Switch checked={a.telegram} onCheckedChange={(v) => patch.mutate({ path: a.path, telegram: v })} aria-label={t('agents.trigger.telegramSwitch')} data-testid="agent-telegram-switch" />
        </div>
      )}
      {a.telegram && <p className="px-1 text-xs text-muted-foreground">{t('agents.trigger.telegramNote')}</p>}
      {(a.followups || []).map((f) => (
        <div key={f.id} className="flex items-start gap-2 rounded-xl border bg-card px-3 py-2.5" data-testid="agent-followup">
          <AlarmClock className="mt-0.5 size-4 shrink-0 text-primary" />
          <span className="grid min-w-0 flex-1 gap-0.5">
            <span className="text-sm">
              {t('agents.later.row', { when: fmtRelative(f.at, lang) })}
              {f.by === 'owner' ? <span className="text-muted-foreground"> · {t('agents.later.byOwner')}</span> : null}
            </span>
            <span className="line-clamp-2 text-xs text-muted-foreground">
              <Sensitive length={12}>{f.prompt}</Sensitive>
            </span>
          </span>
          <Button
            variant="ghost"
            size="icon-sm"
            aria-label={t('agents.later.cancel')}
            title={t('agents.later.cancel')}
            loading={cancelLater.isPending && cancelLater.variables?.id === f.id}
            onClick={() => cancelLater.mutate({ path: a.path, id: f.id }, { onSuccess: () => toast.success(t('agents.later.cancelled')) })}
            data-testid="agent-followup-cancel"
          >
            <X />
          </Button>
        </div>
      ))}
      {/* one row adds any trigger: a schedule, a webhook, a notification, Telegram */}
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <button
            type="button"
            data-testid="agent-add-trigger"
            className="flex w-full items-center gap-2 rounded-xl border border-dashed px-3 py-2 text-left text-sm text-muted-foreground transition-colors hover:bg-accent hover:text-foreground pointer-coarse:min-h-11"
          >
            <Plus className="size-4 shrink-0" /> {t('agents.when.add')}
          </button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="start" className="w-[var(--radix-dropdown-menu-trigger-width)]">
          <DropdownMenuItem onSelect={() => setAddCron(true)} data-testid="agent-add-cron">
            <Clock /> {t('agents.when.addCron')}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setHook(true)} data-testid="agent-add-hook">
            <Webhook /> {t('agents.when.addHook')}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setFeedEdit({ enabled: true, source: '', levels: [], match: '', prompt: '' })} data-testid="agent-add-feed">
            <Rss /> {t('agents.when.addFeed')}
          </DropdownMenuItem>
          <DropdownMenuItem onSelect={() => setChainEdit({ kind: 'agent', enabled: true, agent: '', on: 'ok', match: '', prompt: '' })} data-testid="agent-add-after">
            <Bot /> {t('agents.when.addAfter')}
          </DropdownMenuItem>
          {!a.telegram && (
            <DropdownMenuItem onSelect={() => patch.mutate({ path: a.path, telegram: true })} data-testid="agent-telegram-switch">
              <Send /> {t('agents.when.addTelegram')}
            </DropdownMenuItem>
          )}
          {mailOn && onMailSettings && !watching.length && (
            <DropdownMenuItem onSelect={onMailSettings} data-testid="agent-add-mail">
              <Mail /> {t('agents.when.addMail')}
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>

      <CronEditor seed={cronSeed} onOpenChange={(o) => !o && setCronSeed(null)} onSaved={() => (setCronSeed(null), refresh())} />
      <AddCronDialog open={addCron} onOpenChange={setAddCron} agent={a} />
      <FeedTriggerDialog value={feedEdit} onClose={() => setFeedEdit(null)} pending={patch.isPending} onSave={(v) => upsert(v, () => setFeedEdit(null))} />
      <ChainTriggerDialog value={chainEdit} self={a.path} onClose={() => setChainEdit(null)} pending={patch.isPending} onSave={(v) => upsert(v, () => setChainEdit(null))} />
      <WebhookDialog open={hook} onOpenChange={setHook} agent={a} />
    </div>
  )
}

function CronRow({ job: j, onEdit, onChanged }: { job: Cron; onEdit: () => void; onChanged: () => void }) {
  const t = useT()
  const lang = useLang()
  const patch = usePatchCron()
  const run = useRunCron()
  const del = useDeleteCron()
  // the schedule runs in the time zone of Settings -> General: said when it is not this browser's
  const { data: settings } = useSettings()
  const tz = settings?.timezone
  const zone = tz && tz !== Intl.DateTimeFormat().resolvedOptions().timeZone ? tz.split('/').pop()!.replace(/_/g, ' ') : ''
  const ctx = useContextMenu()
  const items = (
    <>
      <DropdownMenuItem onSelect={() => run.mutate(j.id, { onSuccess: onChanged })}>
        <Play /> {t('agents.trigger.runNow')}
      </DropdownMenuItem>
      <DropdownMenuItem onSelect={onEdit}>
        <Pencil /> {t('common.edit')}
      </DropdownMenuItem>
      <DropdownMenuSeparator />
      <DropdownMenuItem
        destructive
        onSelect={async () => {
          if (!(await confirm({ title: t('agents.trigger.deleteCron', { name: j.name }), destructive: true, confirmText: t('common.delete') }))) return
          del.mutate(j.id, { onSuccess: onChanged })
        }}
      >
        <Trash2 /> {t('common.delete')}
      </DropdownMenuItem>
    </>
  )
  return (
    <div {...ctx.props} className="flex items-center gap-2 rounded-xl border bg-card px-3 py-2.5" data-testid="agent-cron">
      <Clock className="size-4 shrink-0 text-primary" />
      <div className="grid min-w-0 flex-1 gap-0.5">
        <span className="text-sm">
          {t('agents.when.cron', { when: j.human || j.schedule })}
          {zone && <span className="text-muted-foreground"> {t('agents.when.zone', { zone })}</span>}
        </span>
        <span className="truncate text-xs text-muted-foreground">
          <Sensitive length={8}>{j.name}</Sensitive>
          {j.next_run && j.enabled ? ` · ${t('agents.trigger.next', { when: fmtRelative(j.next_run, lang) })}` : ''}
        </span>
      </div>
      <Switch checked={j.enabled} onCheckedChange={(v) => patch.mutate({ id: j.id, enabled: v }, { onSuccess: onChanged })} aria-label={t('agents.trigger.enabled')} />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" aria-label={t('common.more')}>
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">{items}</DropdownMenuContent>
      </DropdownMenu>
      {ctx.menu(items)}
    </div>
  )
}

/** A dialog of the panel: its title and words, its fields, then Cancel and `save` (or `footer` in their place). */
function FormDialog({ open, onClose, title, description, children, footer, save }: {
  open: boolean; onClose: () => void; title: string; description: string; children: React.ReactNode; footer?: React.ReactNode
  save?: { onClick: () => void; pending: boolean; disabled?: boolean; label?: string; testid: string }
}) {
  const t = useT()
  return (
    <Dialog open={open} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {children}
        <DialogFooter>
          {footer ?? (
            <>
              <Button variant="ghost" onClick={onClose}>
                {t('common.cancel')}
              </Button>
              <Button loading={save?.pending} disabled={save?.disabled} onClick={save?.onClick} data-testid={save?.testid}>
                {save?.label ?? t('common.save')}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

function AddCronDialog({ open, onOpenChange, agent: a }: { open: boolean; onOpenChange: (o: boolean) => void; agent: AgentDetail }) {
  const t = useT()
  const add = useAddAgentCron()
  const [schedule, setSchedule] = React.useState('0 8 * * *')
  const [prompt, setPrompt] = React.useState('')
  const [name, setName] = React.useState('')
  React.useEffect(() => {
    if (open) {
      setSchedule('0 8 * * *')
      setPrompt('')
      setName('')
      add.reset()
    }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps
  const save = () => add.mutate({ path: a.path, name: name.trim() || undefined, schedule, prompt: prompt.trim() || t('agents.create.cronDefaultPrompt') }, { onSuccess: () => onOpenChange(false) })
  return (
    <FormDialog
      open={open}
      onClose={() => onOpenChange(false)}
      title={t('agents.trigger.addCron')}
      description={t('agents.trigger.cronDesc')}
      save={{ onClick: save, pending: add.isPending, label: t('common.add'), testid: 'agent-cron-save' }}
    >
      <div className="grid gap-3">
        <FormField label={t('agents.trigger.cronName')}>
          <Input value={name} onChange={(e) => setName(e.target.value)} placeholder={t('agents.trigger.cronNamePlaceholder', { name: a.display_name })} />
        </FormField>
        <SchedulePicker value={schedule} onChange={setSchedule} error={add.error ? add.error.message : undefined} />
        <FormField label={t('agents.trigger.prompt')} hint={t('agents.trigger.cronPromptHint')}>
          <Textarea minRows={2} maxRows={8} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder={t('agents.create.cronDefaultPrompt')} />
        </FormField>
      </div>
    </FormDialog>
  )
}

type TriggerDialogProps = { value: AgentTriggerInput | null; onClose: () => void; onSave: (v: AgentTriggerInput) => void; pending: boolean }

/** The trigger being edited in a dialog, from `value` each time it opens. */
function useTriggerDraft(value: AgentTriggerInput | null) {
  const [v, setV] = React.useState<AgentTriggerInput>({})
  React.useEffect(() => {
    if (value) setV(value)
  }, [value])
  return [v, setV] as const
}

function FeedTriggerDialog({ value, onClose, onSave, pending }: TriggerDialogProps) {
  const t = useT()
  const [v, setV] = useTriggerDraft(value)
  return (
    <FormDialog
      open={!!value}
      onClose={onClose}
      title={value?.id ? t('agents.trigger.editFeed') : t('agents.trigger.addFeed')}
      description={t('agents.trigger.feedDesc')}
      save={{ onClick: () => onSave(v), pending, testid: 'agent-feed-save' }}
    >
      <FeedTriggerFields value={v} onChange={setV} sourceLocked={!!v.hook_id} />
    </FormDialog>
  )
}

/** "After another agent": its automatic runs that end (well, badly, either), with words of its result, start this one. */
function ChainTriggerDialog({ value, self, onClose, onSave, pending }: TriggerDialogProps & { self: string }) {
  const t = useT()
  const { data } = useAgents(!!value)
  const [v, setV] = useTriggerDraft(value)
  const others = (data?.agents || []).filter((x) => x.path !== self)
  const opts = others.map((x) => ({ value: x.path, label: `${x.display_name} · ${x.path.split('/')[3]}` }))
  if (v.agent && !others.some((x) => x.path === v.agent)) opts.push({ value: v.agent, label: v.agent.split('/').pop() || v.agent })
  return (
    <FormDialog
      open={!!value}
      onClose={onClose}
      title={value?.id ? t('agents.trigger.editAfter') : t('agents.trigger.addAfter')}
      description={t('agents.trigger.afterDesc')}
      save={{ onClick: () => onSave(v), pending, disabled: !v.agent, testid: 'agent-after-save' }}
    >
      <div className="grid gap-3">
        <FormField label={t('agents.trigger.afterAgent')}>
          {opts.length ? (
            <Select value={v.agent || ''} onValueChange={(x) => setV({ ...v, agent: x })} options={opts} placeholder={t('agents.trigger.afterPick')} />
          ) : (
            <p className="text-sm text-muted-foreground">{t('agents.trigger.afterNoOther')}</p>
          )}
        </FormField>
        <FormField label={t('agents.trigger.afterOn')}>
          <Select value={v.on || 'ok'} onValueChange={(x) => setV({ ...v, on: x as AgentChainOn })} options={(['ok', 'error', 'any'] as const).map((k) => ({ value: k, label: t(`agents.trigger.afterOn.${k}` as 'agents.trigger.afterOn.ok') }))} />
        </FormField>
        <FormField label={t('agents.trigger.match')} hint={t('agents.trigger.afterMatchHint')}>
          <Input value={v.match || ''} onChange={(e) => setV({ ...v, match: e.target.value })} placeholder={t('agents.trigger.matchPlaceholder')} />
        </FormField>
        <FormField label={t('agents.trigger.prompt')} hint={t('agents.trigger.afterPromptHint')}>
          <Textarea minRows={2} maxRows={8} value={v.prompt || ''} onChange={(e) => setV({ ...v, prompt: e.target.value })} placeholder={t('agents.trigger.promptPlaceholder')} />
        </FormField>
      </div>
    </FormDialog>
  )
}

function WebhookDialog({ open, onOpenChange, agent: a }: { open: boolean; onOpenChange: (o: boolean) => void; agent: AgentDetail }) {
  const t = useT()
  const add = useAddAgentWebhook()
  const boxedNote = useSandboxAutoNote()
  const [kind, setKind] = React.useState<AgentWebhookKind>('generic')
  const [unsigned, setUnsigned] = React.useState(false)
  const [prompt, setPrompt] = React.useState('')
  const [made, setMade] = React.useState<AgentWebhookResult['hook'] | null>(null)
  React.useEffect(() => {
    if (open) {
      setKind('generic')
      setUnsigned(false)
      setPrompt('')
      setMade(null)
      add.reset()
    }
  }, [open]) // eslint-disable-line react-hooks/exhaustive-deps
  const save = () => add.mutate({ path: a.path, kind, prompt: prompt.trim(), unsigned: kind === 'generic' && unsigned }, { onSuccess: (r) => (boxedNote(r.agent), setMade(r.hook)) })
  return (
    <FormDialog
      open={open}
      onClose={() => onOpenChange(false)}
      title={made ? t('agents.hook.madeTitle') : t('agents.trigger.addWebhook')}
      description={made ? t('agents.hook.madeDesc') : t('agents.trigger.webhookDesc')}
      footer={made && <Button onClick={() => onOpenChange(false)}>{t('agents.done')}</Button>}
      save={{ onClick: save, pending: add.isPending, label: t('agents.hook.create'), testid: 'agent-hook-save' }}
    >
      {made ? (
        <WebhookMade hook={made} />
      ) : (
        <div className="grid gap-3">
          <FormField label={t('agents.hook.kind')}>
            <WebhookKindSelect value={kind} onChange={setKind} />
          </FormField>
          {kind === 'generic' && (
            <div className="flex items-start justify-between gap-4">
              <div className="grid gap-0.5">
                <Label htmlFor="agent-hook-unsigned">{t('agents.hook.unsigned')}</Label>
                <p className="text-[13px] text-muted-foreground">{t('agents.hook.unsignedHint')}</p>
              </div>
              <Switch id="agent-hook-unsigned" checked={unsigned} onCheckedChange={setUnsigned} />
            </div>
          )}
          <FormField label={t('agents.trigger.prompt')} hint={t('agents.trigger.promptHint')}>
            <Textarea minRows={2} maxRows={8} value={prompt} onChange={(e) => setPrompt(e.target.value)} placeholder={t('agents.trigger.promptPlaceholder')} />
          </FormField>
          {add.error && <Callout tone="error">{add.error.message}</Callout>}
        </div>
      )}
    </FormDialog>
  )
}
