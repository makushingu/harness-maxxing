// Settings -> MCP: quick connection. A menu of known services (quick-catalog.ts), then three steps:
// pick a service -> configure (name, where, key or folder) -> done (sign in, or check the state).
// It only fills in what the add form (POST /api/mcp) already takes. A key is never typed here: it is chosen among the
// keys of Settings -> Keys and sent as ${NAME}, which the server expands at each start.
import * as React from 'react'
import { Link } from 'react-router'
import { ArrowLeft, Check, LogIn, RefreshCw, Search } from 'lucide-react'
import { Badge, Button, Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, FormField, Input } from '@/components/ui'
import { Combobox } from '@/components/ui/combobox'
import { Callout } from '@/features/common'
import { useMcp, useMcpAdd, useMcpCheck, useSecrets, useTopics } from '@/lib/queries'
import { errorMessage } from '@/lib/api'
import type { McpAddBody } from '@/lib/types'
import { useT, type TKey } from '@/i18n'
import { SERVICES, type QuickAuth, type QuickCategory, type QuickService } from './quick-catalog'

const NAME_RE = /^[A-Za-z0-9_.-]{1,64}$/
// A folder given to a local program: absolute, no space, no shell character (the server splits the command). Not "/" itself.
const PATH_RE = /^\/[A-Za-z0-9_./-]+$/
const CATEGORIES: QuickCategory[] = ['dev', 'work', 'data', 'docs', 'local']
const CATEGORY_KEY: Record<QuickCategory, TKey> = { dev: 'mcp.quick.cat.dev', work: 'mcp.quick.cat.work', data: 'mcp.quick.cat.data', docs: 'mcp.quick.cat.docs', local: 'mcp.quick.cat.local' }
const AUTH_KEY: Record<QuickAuth, TKey> = { none: 'mcp.quick.auth.none', oauth: 'mcp.quick.auth.oauth', key: 'mcp.quick.auth.key' }
const descKey = (s: QuickService) => `mcp.quick.svc.${s.id}` as TKey

type Step = 'pick' | 'setup' | 'done'
type Added = { id: string; name: string; auth: QuickAuth }
type Props = { open: boolean; onOpenChange: (o: boolean) => void; onConnect: (id: string) => void; onManual: () => void }

/** The wizard lives inside DialogContent: it is mounted only while the dialog is open, so it starts from the menu each
 *  time and its queries (keys, topics) run only then. */
export function QuickConnectDialog(props: Props) {
  return (
    <Dialog open={props.open} onOpenChange={props.onOpenChange}>
      <DialogContent className="sm:max-w-2xl">
        <Wizard {...props} />
      </DialogContent>
    </Dialog>
  )
}

function Wizard({ onOpenChange, onConnect, onManual }: Props) {
  const t = useT()
  const add = useMcpAdd()
  const check = useMcpCheck()
  const mcp = useMcp()
  const secrets = useSecrets()
  const { topics } = useTopics()
  const [step, setStep] = React.useState<Step>('pick')
  const [query, setQuery] = React.useState('')
  const [cat, setCat] = React.useState<QuickCategory | 'all'>('all')
  const [svc, setSvc] = React.useState<QuickService | null>(null)
  const [name, setName] = React.useState('')
  const [where, setWhere] = React.useState('')
  const [keyName, setKeyName] = React.useState('')
  const [folder, setFolder] = React.useState('')
  const [errors, setErrors] = React.useState<{ name?: string; folder?: string; form?: string }>({})
  const [added, setAdded] = React.useState<Added | null>(null)

  const servers = mcp.data?.servers ?? []
  const keyNames = React.useMemo(() => (secrets.data ?? []).map((s) => s.name).sort(), [secrets.data])
  const options = React.useMemo(
    () => [{ value: '', label: t('mcp.everywhere') }, ...topics.map((tp) => ({ value: tp.path, label: `${tp.project} / ${tp.name}` }))],
    [topics, t],
  )

  const q = query.trim().toLowerCase()
  const list = SERVICES.filter((s) => (cat === 'all' || s.category === cat) && (!q || `${s.label} ${t(descKey(s))}`.toLowerCase().includes(q)))
  const hasKey = !!keyName && keyNames.includes(keyName)
  const canSubmit = !!svc && (svc.auth !== 'key' || hasKey)

  const pick = (s: QuickService) => {
    setSvc(s)
    setName(s.id)
    setKeyName(s.key?.name ?? '') // the usual key; if it is missing the dialog says so and a key can be picked instead
    setFolder('')
    setErrors({})
    setStep('setup')
  }

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    if (!svc) return
    const n = name.trim()
    const f = folder.trim()
    const errs: typeof errors = {}
    if (!NAME_RE.test(n)) errs.name = t('mcp.nameInvalid')
    else if (servers.some((s) => s.name === n && (s.where.path ?? '') === where)) errs.name = t('mcp.quick.nameTaken')
    if (svc.folder && !PATH_RE.test(f)) errs.folder = t('mcp.quick.folderInvalid')
    setErrors(errs)
    if (Object.keys(errs).length || !canSubmit) return
    const body: McpAddBody = svc.command
      ? { name: n, where, type: 'stdio', command: svc.command.replace('{folder}', () => f) }
      : {
          name: n,
          where,
          type: 'http',
          url: svc.url ?? '',
          // The key is referenced, never written: the server expands ${NAME} from the vault at each start.
          ...(svc.key ? { headers: { [svc.key.header]: `${svc.key.prefix}\${${keyName}}` } } : {}),
        }
    add.mutate(body, {
      onSuccess: (r) => {
        setAdded({ id: r.id, name: n, auth: svc.auth })
        setStep('done')
      },
      onError: (err) => setErrors({ form: errorMessage(err) }),
    })
  }

  const server = added ? servers.find((s) => s.id === added.id) : undefined

  if (step === 'setup' && svc) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>{t('mcp.quick.setup', { service: svc.label })}</DialogTitle>
          <DialogDescription>{t(descKey(svc))}</DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="grid gap-4" noValidate>
          <FormField label={t('mcp.name')} error={errors.name}>
            <Input value={name} onChange={(e) => setName(e.target.value.replace(/[^A-Za-z0-9_.-]/g, '-'))} className="font-mono" autoComplete="off" spellCheck={false} />
          </FormField>
          <FormField label={t('mcp.where')} hint={t('mcp.whereHint')}>
            <Combobox value={where} onChange={setWhere} options={options} labelOf={(v) => options.find((o) => o.value === v)?.label || v} searchPlaceholder={t('mcp.searchTopic')} />
          </FormField>
          {svc.key && (
            <FormField label={t('mcp.quick.keyLabel')} hint={t('mcp.quick.keyHint')}>
              <div className="grid gap-2">
                {keyNames.length > 0 && (
                  <Combobox value={keyName} onChange={setKeyName} options={keyNames.map((k) => ({ value: k, label: k }))} labelOf={(v) => v} searchPlaceholder={t('mcp.quick.keySearch')} aria-label={t('mcp.quick.keyLabel')} />
                )}
                {hasKey ? (
                  <Callout tone="success" icon={Check} title={t('mcp.quick.keyOk', { key: keyName })} />
                ) : (
                  <Callout tone="warning" title={t('mcp.quick.keyMissing', { key: svc.key.name })}>
                    <Link to="/settings/keys" onClick={() => onOpenChange(false)} className="underline underline-offset-2">
                      {t('mcp.quick.keyOpen')}
                    </Link>
                  </Callout>
                )}
              </div>
            </FormField>
          )}
          {svc.auth === 'oauth' && <Callout tone="info">{t('mcp.quick.oauthNote')}</Callout>}
          {svc.command && <Callout tone="info">{t('mcp.quick.localNote')}</Callout>}
          {svc.folder && (
            <FormField label={t('mcp.quick.folderLabel')} hint={t('mcp.quick.folderHint')} error={errors.folder}>
              <Input value={folder} onChange={(e) => setFolder(e.target.value)} placeholder="/srv/shared" className="font-mono text-xs" autoComplete="off" spellCheck={false} />
            </FormField>
          )}
          {errors.form && <Callout tone="error">{errors.form}</Callout>}
          <DialogFooter>
            <Button variant="outline" type="button" onClick={() => setStep('pick')}>
              <ArrowLeft /> {t('common.back')}
            </Button>
            <Button type="submit" loading={add.isPending} disabled={!canSubmit}>
              {t('mcp.quick.addBtn')}
            </Button>
          </DialogFooter>
        </form>
      </>
    )
  }

  if (step === 'done' && added) {
    return (
      <>
        <DialogHeader>
          <DialogTitle>{t('mcp.quick.addedTitle', { name: added.name })}</DialogTitle>
          <DialogDescription>{added.auth === 'oauth' ? t('mcp.quick.oauthNote') : t('mcp.quick.doneDesc')}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          <p className="text-sm" aria-live="polite">
            <span className="text-muted-foreground">{t('mcp.quick.stateLabel')} </span>
            {server ? t(`mcp.state.${server.state}` as TKey) : t('mcp.quick.checking')}
          </p>
          {server?.detail && <p className="text-xs text-muted-foreground">{server.detail}</p>}
          <div className="flex flex-wrap gap-2">
            {added.auth === 'oauth' && (
              <Button
                onClick={() => {
                  onConnect(added.id)
                  onOpenChange(false)
                }}
              >
                <LogIn /> {t('mcp.quick.connectBtn')}
              </Button>
            )}
            <Button variant="outline" onClick={() => check.mutate()} loading={check.isPending}>
              <RefreshCw /> {t('mcp.quick.verify')}
            </Button>
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setStep('pick')}>
            {t('mcp.quick.another')}
          </Button>
          <Button onClick={() => onOpenChange(false)}>{t('mcp.quick.done')}</Button>
        </DialogFooter>
      </>
    )
  }

  return (
    <>
      <DialogHeader>
        <DialogTitle>{t('mcp.quick.title')}</DialogTitle>
        <DialogDescription>{t('mcp.quick.desc')}</DialogDescription>
      </DialogHeader>
      <div className="grid gap-3">
        <div className="relative">
          <Search className="pointer-events-none absolute left-3 top-1/2 size-4 -translate-y-1/2 text-muted-foreground" aria-hidden />
          <Input value={query} onChange={(e) => setQuery(e.target.value)} placeholder={t('mcp.quick.search')} aria-label={t('mcp.quick.search')} className="pl-9" autoComplete="off" />
        </div>
        <div className="flex flex-wrap gap-1.5">
          {(['all', ...CATEGORIES] as const).map((c) => (
            <Button key={c} size="sm" variant={cat === c ? 'default' : 'outline'} aria-pressed={cat === c} onClick={() => setCat(c)}>
              {c === 'all' ? t('mcp.quick.all') : t(CATEGORY_KEY[c])}
            </Button>
          ))}
        </div>
        <ul className="grid max-h-[50dvh] gap-2 overflow-y-auto sm:grid-cols-2">
          {list.map((s) => (
            <li key={s.id}>
              <button
                type="button"
                onClick={() => pick(s)}
                className="flex h-full w-full flex-col items-start gap-1 rounded-lg border p-3 text-left transition-colors hover:bg-fill-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span className="flex w-full items-center justify-between gap-2">
                  <span className="font-medium">{s.label}</span>
                  {servers.some((x) => x.name === s.id) ? <Badge variant="success">{t('mcp.quick.added')}</Badge> : <Badge variant="muted">{t(AUTH_KEY[s.auth])}</Badge>}
                </span>
                <span className="text-xs text-muted-foreground">{t(descKey(s))}</span>
              </button>
            </li>
          ))}
          <li className="sm:col-span-2">
            <button type="button" onClick={onManual} className="flex w-full flex-col items-start gap-1 rounded-lg border border-dashed p-3 text-left transition-colors hover:bg-fill-1 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
              <span className="font-medium">{t('mcp.quick.manual')}</span>
              <span className="text-xs text-muted-foreground">{t('mcp.quick.manualDesc')}</span>
            </button>
          </li>
        </ul>
        {!list.length && <p className="text-sm text-muted-foreground">{t('mcp.quick.empty')}</p>}
      </div>
    </>
  )
}
