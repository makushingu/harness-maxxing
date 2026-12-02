// Settings -> Providers: the subscription accounts of an engine (server/maxxing/engines/accounts.py). With one account
// the block is only a discreet "Add another account"; from the second, the list (Active, limit reached, Use, Rename,
// Remove) appears. "Add an account" runs the engine's own sign-in (SignInPanel: engines/index.tsx `addAccount`, or
// its device code) after telling the server that the NEXT sign-in is a new account. The first sign-in of a
// subscription (ProvidersSettings) opens the same panel, without that mark. A credential never reaches this file.
import * as React from 'react'
import { CircleCheck, Plus } from 'lucide-react'
import { useT } from '@/i18n'
import { useQueryClient } from '@tanstack/react-query'
import { errorMessage } from '@/lib/api'
import { useAccountAction, useEngineAccounts, useSaveSettings, useSettings } from '@/lib/queries'
import type { Engine } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Badge, Button, Checkbox, Input, confirm } from '@/components/ui'
import { ENGINE_UI } from '@/engines'
import { DeviceSignIn } from './EnginesSettings'

const clock = (at: number) => new Date(at * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })

/** An engine signs in to its subscription here, in the page: its own form, or its device code. */
export const canSignInHere = (e: Engine) => !!e.installed && (!!ENGINE_UI[e.id]?.addAccount || e.login === 'device')

/** The one sign-in of Settings -> Providers: the first account of a subscription and "Add another account". */
export function SignInPanel({ e, onDone, onCancel }: { e: Engine; onDone: () => void; onCancel: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const SignIn = ENGINE_UI[e.id]?.addAccount
  const done = React.useCallback(() => {
    qc.invalidateQueries({ queryKey: ['engines'] })
    onDone()
  }, [qc, onDone])
  return (
    <div className="grid gap-3 rounded-lg border p-3 md:p-4" data-testid={`signin-${e.id}`}>
      <React.Suspense fallback={null}>
        {SignIn ? <SignIn e={e} onDone={done} /> : e.login === 'device' ? <DeviceSignIn e={e} onDone={done} onCancel={onCancel} autoStart /> : null}
      </React.Suspense>
      {/* the device code has its own Cancel (it also stops the sign-in): never two */}
      {(SignIn || e.login !== 'device') && (
        <div>
          <Button size="sm" variant="ghost" onClick={onCancel}>{t('common.cancel')}</Button>
        </div>
      )}
    </div>
  )
}

export function AccountsBlock({ e }: { e: Engine }) {
  const t = useT()
  const { data } = useEngineAccounts(e.id, !!e.signed_in || !!e.account_count)
  const act = useAccountAction(e.id)
  const [adding, setAdding] = React.useState<null | 'name' | 'signin'>(null)
  const [name, setName] = React.useState('')
  const [editing, setEditing] = React.useState<{ id: string; label: string } | null>(null)
  const [error, setError] = React.useState('')
  const done = React.useCallback(() => setAdding(null), [])
  const list = data?.accounts ?? []
  if (!data || (!list.length && !e.signed_in)) return null

  const start = () =>
    act.begin.mutate(name.trim(), { onSuccess: () => setAdding('signin'), onError: (x) => setError(errorMessage(x)) })
  const cancel = () => {
    if (adding === 'signin') act.remove.mutate('pending')
    setAdding(null)
    setName('')
  }
  return (
    <div className="grid gap-3" data-testid={`accounts-${e.id}`}>
      {/* one account too: a subscription already signed in is shown as such, with its name and its date */}
      {list.length > 0 && (
        <ul className="grid gap-2">
          {list.map((a) => (
            <li key={a.id} className={cn('flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-lg border px-3 py-2', a.active && 'border-success/30 bg-success/5')} data-testid={`account-${a.id}`}>
              <div className="flex min-w-0 items-start gap-2.5">
              {a.active ? <CircleCheck className="mt-0.5 size-4 shrink-0 text-success" /> : <span className="size-4 shrink-0" />}
              <div className="grid min-w-0 gap-0.5">
                {editing?.id === a.id ? (
                  <Input
                    autoFocus
                    maxLength={40}
                    value={editing.label}
                    className="h-8 w-56 max-w-full"
                    onChange={(x) => setEditing({ id: a.id, label: x.target.value })}
                    onBlur={() => setEditing(null)}
                    onKeyDown={(x) => {
                      if (x.key === 'Escape') setEditing(null)
                      if (x.key === 'Enter' && editing.label.trim()) act.rename.mutate({ aid: a.id, label: editing.label }, { onSettled: () => setEditing(null) })
                    }}
                  />
                ) : (
                  <span className="flex min-w-0 flex-wrap items-center gap-2 text-sm font-medium">
                    <span className="min-w-0 [overflow-wrap:anywhere]">{a.label}</span>
                    {a.active && <Badge variant="success">{t(list.length > 1 ? 'providers.accounts.active' : 'providers.connected')}</Badge>}
                  </span>
                )}
                {a.added > 0 && <span className="text-xs text-muted-foreground">{t('providers.accounts.since', { date: new Date(a.added * 1000).toLocaleDateString() })}</span>}
                {a.limited_until > 0 && <span className="text-xs text-muted-foreground">{t('providers.accounts.limited', { time: clock(a.limited_until) })}</span>}
              </div>
              </div>
              <div className="flex flex-wrap gap-1">
                {!a.active && (
                  <Button size="sm" variant="outline" loading={act.use.isPending && act.use.variables === a.id} onClick={() => act.use.mutate(a.id)}>
                    {t('providers.accounts.use')}
                  </Button>
                )}
                <Button size="sm" variant="ghost" onMouseDown={(x) => x.preventDefault()} onClick={() => setEditing({ id: a.id, label: a.label })}>
                  {t('providers.accounts.rename')}
                </Button>
                {list.length > 1 && <Button
                  size="sm"
                  variant="ghost"
                  className="text-destructive hover:text-destructive"
                  onClick={async () => {
                    if (await confirm({ title: t('providers.accounts.removeTitle', { name: a.label }), description: t('providers.accounts.removeDesc'), destructive: true, confirmText: t('common.remove') })) act.remove.mutate(a.id)
                  }}
                >
                  {t('providers.accounts.remove')}
                </Button>}
              </div>
            </li>
          ))}
        </ul>
      )}
      {!adding && (
        <div>
          <Button size="sm" variant="ghost" className="-ml-2" data-testid="account-add" onClick={() => setAdding('name')}>
            <Plus /> {t('providers.accounts.add')}
          </Button>
        </div>
      )}
      {adding === 'name' && (
        <div className="grid gap-2 rounded-lg border p-3">
          <p className="text-sm text-muted-foreground">{t('providers.accounts.addHint')}</p>
          <div className="flex flex-wrap items-center gap-2">
            <Input autoFocus maxLength={40} value={name} placeholder={t('providers.accounts.namePlaceholder')} className="w-56 max-w-full"
              onChange={(x) => setName(x.target.value)} onKeyDown={(x) => x.key === 'Enter' && start()} />
            <Button size="sm" loading={act.begin.isPending} onClick={start}>{t('providers.accounts.next')}</Button>
            <Button size="sm" variant="ghost" onClick={cancel}>{t('common.cancel')}</Button>
          </div>
          {error && <span className="text-sm text-destructive">{error}</span>}
        </div>
      )}
      {adding === 'signin' && <SignInPanel e={e} onDone={done} onCancel={cancel} />}
    </div>
  )
}

/** The one checkbox, for every engine: shown from the second account of one of them. */
export function AutoSwitch() {
  const t = useT()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  return (
    <label className="flex cursor-pointer items-start gap-3 rounded-lg border bg-fill-1 px-3 py-2.5" data-testid="account-auto">
      <Checkbox className="mt-0.5" checked={!!s?.account_auto_switch} disabled={!s} onCheckedChange={(v) => save.mutate({ account_auto_switch: v === true })} />
      <span className="grid gap-0.5">
        <span className="text-sm font-medium">{t('providers.accounts.auto')}</span>
        <span className="text-xs text-muted-foreground">{t('providers.accounts.autoDesc')}</span>
      </span>
    </label>
  )
}
