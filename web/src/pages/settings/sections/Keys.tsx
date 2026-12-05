import * as React from 'react'
import { Copy, Eye, EyeOff, KeyRound, MoreHorizontal, Pencil, Plus, Search, ShieldCheck, Trash2 } from 'lucide-react'
import { revealSecret, useDeleteSecret, usePutSecret, usePutSecretCheck, useRunSecretCheck, useSaveSettings, useSecrets, useSettings } from '@/lib/queries'
import { errorMessage, isApiError } from '@/lib/api'
import { fmtRelative } from '@/lib/format'
import { copyText } from '@/lib/utils'
import type { Secret } from '@/lib/types'
import { useLang, useT } from '@/i18n'
import {
  Button,
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
  EmptyState,
  FormField,
  Input,
  Label,
  SecretInput,
  Sensitive,
  Skeleton,
  Switch,
  Tooltip,
  confirm,
  toast,
  useContextMenu,
} from '@/components/ui'
import { Callout } from '@/features/common'
import { cn } from '@/lib/utils'
import { SettingsCard, SectionStack } from './ui'
import { KeyFilesCard } from './KeyFiles'
import { KeyScopeLabel, KeyTopics } from './KeyTopics'

const NAME_RE = /^[A-Za-z_][A-Za-z0-9_]{0,63}$/

function SecretDialog({ open, onOpenChange, editing }: { open: boolean; onOpenChange: (o: boolean) => void; editing: Secret | null }) {
  const t = useT()
  const put = usePutSecret()
  const putCheck = usePutSecretCheck()
  const [check, setCheck] = React.useState('')
  const { data: existing } = useSecrets()
  const [name, setName] = React.useState('')
  const [value, setValue] = React.useState('')
  const [note, setNote] = React.useState('')
  const [expose, setExpose] = React.useState(false)
  const [topics, setTopics] = React.useState<string[]>([])
  const [errors, setErrors] = React.useState<{ name?: string; value?: string; form?: string }>({})
  React.useEffect(() => {
    if (!open) return
    setName(editing?.name || '')
    setValue('')
    setNote(editing?.note || '')
    setExpose(editing?.expose || false)
    setTopics(editing?.topics || [])
    setCheck(editing?.check?.command || '')
    setErrors({})
  }, [open, editing])
  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const errs: typeof errors = {}
    const n = name.trim()
    if (!NAME_RE.test(n)) errs.name = t('keys.nameInvalid')
    else if (!editing && existing?.some((s) => s.name === n)) errs.name = t('keys.exists')
    if (!editing && !value) errs.value = t('keys.valueRequired')
    setErrors(errs)
    if (Object.keys(errs).length) return
    put.mutate(
      // create: the server refuses (409) a name added meanwhile instead of replacing that key
      { name: n, note: note.trim(), expose, topics, ...(value ? { value } : {}), ...(editing ? {} : { create: true }) },
      {
        onSuccess: () => {
          toast.success(editing ? t('keys.updated') : t('keys.added'))
          // its health check (a command run with the key as $NAME), saved apart: never with the value
          if (check.trim() !== (editing?.check?.command || '')) putCheck.mutate({ name: n, command: check.trim() })
          onOpenChange(false)
        },
        onError: (err) => {
          if (isApiError(err, 'exists')) setErrors({ name: t('keys.exists') })
          else if (isApiError(err) && ['invalid_name', 'reserved_name'].includes(err.code)) setErrors({ name: errorMessage(err) })
          else if (isApiError(err, 'name_taken')) setErrors({ name: t('keyfiles.err.nameTakenKey') })
          else if (isApiError(err, 'value_required')) setErrors({ value: errorMessage(err) })
          else setErrors({ form: errorMessage(err) })
        },
      },
    )
  }
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{editing ? t('keys.edit') : t('keys.add')}</DialogTitle>
          <DialogDescription>{t('keys.dialogDesc')}</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <FormField label={t('keys.name')} error={errors.name} hint={t('keys.nameHint')}>
            <Input value={name} onChange={(e) => setName(e.target.value.toUpperCase().replace(/[^A-Z0-9_]/g, '_'))} disabled={!!editing} className="font-mono" placeholder="OPENAI_API_KEY" autoComplete="off" spellCheck={false} autoFocus={!editing} />
          </FormField>
          <FormField label={t('keys.value')} error={errors.value} hint={editing ? t('keys.valueKeep') : undefined}>
            <SecretInput value={value} onValueChange={setValue} autoFocus={!!editing} placeholder={editing ? '••••••••' : ''} />
          </FormField>
          <FormField label={t('keys.note')}>
            <Input value={note} onChange={(e) => setNote(e.target.value)} placeholder={t('keys.notePlaceholder')} autoComplete="off" />
          </FormField>
          <Label className="items-start justify-between gap-4 rounded-lg border p-3 leading-snug font-normal">
            <span className="grid gap-0.5">
              <span className="font-medium">{t('keys.expose')}</span>
              <span className="text-[13px] text-muted-foreground">{t('keys.exposeDesc')}</span>
            </span>
            <Switch checked={expose} onCheckedChange={setExpose} />
          </Label>
          {expose && <KeyTopics value={topics} onChange={setTopics} />}
          <FormField label={t('keys.check')} hint={t('keys.checkHint')}>
            <Input value={check} onChange={(e) => setCheck(e.target.value)} className="font-mono text-[13px]" placeholder={`curl -fsS -H "Authorization: Bearer $${name.trim() || 'NAME'}" https://api.example.com/me`} autoComplete="off" spellCheck={false} maxLength={1000} data-testid="key-check-command" />
          </FormField>
          {errors.form && <Callout tone="error">{errors.form}</Callout>}
          <DialogFooter>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {t('common.cancel')}
            </Button>
            <Button type="submit" loading={put.isPending}>
              {editing ? t('common.save') : t('keys.add')}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

/** A key's health check: a dot (ok, failed, not run yet) and when it ran; its output on hover. */
function CheckState({ check }: { check: NonNullable<Secret['check']> }) {
  const t = useT()
  const lang = useLang()
  const text = check.at === null || check.ok === null ? t('keys.checkNever') : t(check.ok ? 'keys.checkOk' : 'keys.checkFailed', { when: fmtRelative(check.at, lang) })
  return (
    <Tooltip content={check.out || check.command}>
      <span className={cn('flex w-fit items-center gap-1.5 text-xs', check.ok === false ? 'text-destructive' : 'text-muted-foreground')} data-testid="key-check-state">
        <span aria-hidden className={cn('size-1.5 shrink-0 rounded-full', check.ok === null ? 'bg-muted-foreground' : check.ok ? 'bg-success' : 'bg-destructive')} />
        {text}
      </span>
    </Tooltip>
  )
}

function SecretRow({ s, onEdit }: { s: Secret; onEdit: () => void }) {
  const t = useT()
  const lang = useLang()
  const put = usePutSecret()
  const del = useDeleteSecret()
  const runCheck = useRunSecretCheck()
  const [revealed, setRevealed] = React.useState<string | null>(null)
  const [loading, setLoading] = React.useState(false)
  // A revealed value is hidden again after 30 s and never kept in a cache.
  React.useEffect(() => {
    if (revealed === null) return
    const id = setTimeout(() => setRevealed(null), 30_000)
    return () => clearTimeout(id)
  }, [revealed])
  const reveal = async () => {
    if (revealed !== null) return setRevealed(null)
    setLoading(true)
    try {
      setRevealed((await revealSecret(s.name)).value)
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setLoading(false)
    }
  }
  const copy = async () => {
    try {
      const v = revealed ?? (await revealSecret(s.name)).value
      if (await copyText(v)) toast.success(t('keys.copied', { name: s.name }))
    } catch (e) {
      toast.error(errorMessage(e))
    }
  }
  const ctx = useContextMenu()
  const items = (
    <>
      <DropdownMenuItem onSelect={onEdit}>
        <Pencil /> {t('common.edit')}
      </DropdownMenuItem>
      {s.check && (
        <DropdownMenuItem
          onSelect={() =>
            runCheck.mutate(s.name, { onSuccess: (r) => (r.ok ? toast.success(t('keys.checkWorked')) : toast.error(t('keys.checkFailedNow', { out: r.out }))) })
          }
        >
          <ShieldCheck /> {t('keys.checkNow')}
        </DropdownMenuItem>
      )}
      <DropdownMenuItem className="md:hidden" onSelect={() => put.mutate({ name: s.name, expose: !s.expose })}>
        <KeyRound /> {s.expose ? t('keys.unexpose') : t('keys.exposeShort')}
      </DropdownMenuItem>
      <DropdownMenuSeparator />
      <DropdownMenuItem
        destructive
        onSelect={async () => {
          if (await confirm({ title: t('keys.deleteTitle', { name: s.name }), description: t('keys.deleteDesc'), destructive: true })) del.mutate(s.name)
        }}
      >
        <Trash2 /> {t('common.delete')}
      </DropdownMenuItem>
    </>
  )
  return (
    <li {...ctx.props} className="grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 px-4 py-3 md:grid-cols-[minmax(0,1.2fr)_minmax(0,1.4fr)_auto_auto]">
      <div className="grid min-w-0 gap-0.5">
        <span className="font-mono text-[13px] font-medium [overflow-wrap:anywhere]">{s.name}</span>
        <span className="flex min-w-0 text-xs text-muted-foreground">
          <span className="truncate">{s.note ? <Sensitive>{s.note}</Sensitive> : t('keys.noNote')}</span>
          <span className="shrink-0 whitespace-pre"> · {fmtRelative(s.updated, lang)}</span>
          {s.expose && <KeyScopeLabel topics={s.topics} />}
        </span>
        {s.check && <CheckState check={s.check} />}
      </div>
      <div className="col-span-2 row-start-2 flex min-w-0 items-center gap-1 md:col-span-1 md:row-start-auto">
        <code className="min-w-0 flex-1 truncate rounded-md bg-muted px-2 py-1 font-mono text-xs">
          <Sensitive length={12}>{revealed ?? s.preview}</Sensitive>
        </code>
        <Tooltip content={revealed !== null ? t('common.hide') : t('keys.reveal')}>
          <Button variant="ghost" size="icon-sm" onClick={reveal} loading={loading} aria-label={revealed !== null ? t('common.hide') : t('keys.reveal')}>
            {revealed !== null ? <EyeOff /> : <Eye />}
          </Button>
        </Tooltip>
        <Tooltip content={t('common.copy')}>
          <Button variant="ghost" size="icon-sm" onClick={copy} aria-label={t('common.copy')}>
            <Copy />
          </Button>
        </Tooltip>
      </div>
      <Tooltip content={t('keys.exposeShort')}>
        <span className="flex items-center gap-2 max-md:hidden">
          <Switch checked={s.expose} onCheckedChange={(v) => put.mutate({ name: s.name, expose: v })} aria-label={`${t('keys.expose')} ${s.name}`} />
        </span>
      </Tooltip>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon-sm" aria-label={t('common.more')} className="col-start-2 row-start-1 md:col-start-auto md:row-start-auto">
            <MoreHorizontal />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">{items}</DropdownMenuContent>
      </DropdownMenu>
      {ctx.menu(items)}
    </li>
  )
}

export function KeysSection() {
  const t = useT()
  const { data, isLoading } = useSecrets()
  const [dialog, setDialog] = React.useState<{ open: boolean; editing: Secret | null }>({ open: false, editing: null })
  const [query, setQuery] = React.useState('')
  // the filter: every word in the name, the note or the topics of the key (never its value)
  const shown = React.useMemo(() => {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean)
    if (!words.length || !data) return data ?? []
    return data.filter((s) => {
      const hay = `${s.name} ${s.note ?? ''} ${(s.topics ?? []).join(' ')}`.toLowerCase()
      return words.every((w) => hay.includes(w))
    })
  }, [data, query])
  const { data: settings } = useSettings()
  const save = useSaveSettings()
  // a GitHub key arrived and the Git page is off (off by default): offer it once here, where the key was added
  const gitHint = !!settings && !settings.git_page && !!data?.some((k) => /^(GITHUB_TOKEN|GH_TOKEN)$|GITHUB/i.test(k.name))
  return (
    <SectionStack>
      {gitHint && (
        <Callout tone="info" title={t('keys.gitSuggest')}>
          <Button size="sm" variant="outline" className="mt-1" loading={save.isPending} onClick={() => save.mutate({ git_page: true })}>
            {t('keys.gitSuggestOn')}
          </Button>
        </Callout>
      )}
      <Callout tone="info" title={t('keys.exposeTitle')}>
        {t('keys.exposeExplain')}
      </Callout>
      <SettingsCard
        title={t('keys.vault')}
        description={t('keys.vaultDesc')}
        actions={
          <Button size="sm" onClick={() => setDialog({ open: true, editing: null })}>
            <Plus /> {t('keys.add')}
          </Button>
        }
        className="[&>div:last-child]:p-0 [&>div:last-child]:pt-4"
      >
        {isLoading ? (
          <div className="grid gap-2 p-4">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-12" />
            ))}
          </div>
        ) : !data?.length ? (
          <EmptyState compact icon={KeyRound} title={t('keys.empty')} description={t('keys.emptyDesc')} />
        ) : (
          <>
            <div className="relative mx-4 mb-3">
              <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape' && query) { e.preventDefault(); e.stopPropagation(); setQuery('') }
                }}
                placeholder={t('keys.filter')}
                aria-label={t('keys.filter')}
                data-testid="keys-filter"
                autoComplete="off"
                spellCheck={false}
                className="pl-8"
              />
            </div>
            <div className="hidden grid-cols-[minmax(0,1.2fr)_minmax(0,1.4fr)_auto_auto] gap-4 border-y bg-fill-1 px-4 py-2 text-xs font-medium text-muted-foreground md:grid">
              <span>{t('keys.name')}</span>
              <span>{t('keys.value')}</span>
              <span>{t('keys.exposeShort')}</span>
              <span className="w-8" />
            </div>
            {!shown.length && <p className="border-t px-4 py-6 text-center text-sm text-muted-foreground">{t('keys.noMatch', { q: query.trim() })}</p>}
            <ul className="divide-y max-md:border-t">
              {shown.map((s) => (
                <SecretRow key={s.name} s={s} onEdit={() => setDialog({ open: true, editing: s })} />
              ))}
            </ul>
          </>
        )}
      </SettingsCard>
      <KeyFilesCard />
      <SecretDialog open={dialog.open} editing={dialog.editing} onOpenChange={(o) => setDialog((d) => ({ ...d, open: o }))} />
    </SectionStack>
  )
}
