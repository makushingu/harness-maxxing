// Settings -> Providers (/settings/providers): who the models are paid to. A subscription is signed in here, with its
// engine's own sign-in (the same panel as "Add another account"; an engine not installed yet: a link to its panel of
// Settings -> Engine); a key provider uses the vault entry chosen here, among those of Settings -> Keys - one named
// like its usual variable is offered, never taken without being chosen.
import * as React from 'react'
import { Link } from 'react-router'
import { ExternalLink } from 'lucide-react'
import { useT } from '@/i18n'
import { useEngines, useProviders, useSaveProvider } from '@/lib/queries'
import type { Engine, Provider } from '@/lib/types'
import { Badge, Button, Select, Skeleton } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { SectionStack, SettingsCard } from '@/pages/settings/sections/ui'
import { AccountsBlock, AutoSwitch, SignInPanel, canSignInHere } from './AccountsBlock'

const NONE = '__none__'

export function ProvidersSettingsSection() {
  const t = useT()
  const { data } = useProviders(true)
  const order = React.useRef<string[] | null>(null)
  const { data: st } = useEngines()
  if (!data) return <Skeleton className="h-40" />
  const label = (id: string) => st?.engines.find((e) => e.id === id)?.label || id
  const subs = data.providers.filter((p) => p.kind === 'subscription')
  // the keys in use first, in the order of the first display (a row never jumps when its key is chosen)
  if (!order.current) order.current = data.providers.filter((p) => p.kind === 'key').sort((x, y) => Number(!!y.connected) - Number(!!x.connected)).map((p) => p.id)
  const rank = order.current
  const keys = data.providers.filter((p) => p.kind === 'key').sort((x, y) => (rank.indexOf(x.id) + 1 || 99) - (rank.indexOf(y.id) + 1 || 99))
  const severalAccounts = !!st?.engines.some((e) => (e.account_count ?? 0) >= 2)
  return (
    <SectionStack>
      <SettingsCard title={t('providers.subs.title')} description={t('providers.subs.desc')}>
        <div className="divide-y" data-testid="providers-subs">
          {subs.map((p) => (
            <SubRow key={p.id} p={p} e={st?.engines.find((e) => e.id === p.engines[0])} engines={p.engines.map(label).join(', ')} />
          ))}
          {/* a plan used with its key or token: chosen like a key, no sign-in */}
          {keys.filter((p) => p.plan).map((p) => <KeyRow key={p.id} p={p} names={data.keys} engines={p.engines.map(label).join(', ')} />)}
        </div>
        {severalAccounts && <div className="mt-3"><AutoSwitch /></div>}
      </SettingsCard>
      <SettingsCard title={t('providers.keys.title')} description={t('providers.keys.desc')}>
        <div className="divide-y" data-testid="providers-keys">
          {keys.filter((p) => !p.plan).map((p) => <KeyRow key={p.id} p={p} names={data.keys} engines={p.engines.map(label).join(', ')} />)}
        </div>
        {!data.keys.length && (
          <p className="mt-3 text-sm text-muted-foreground">
            {t('providers.noKeys')} <Link to="/settings/keys" className="underline">{t('providers.keysLink')}</Link>
          </p>
        )}
      </SettingsCard>
    </SectionStack>
  )
}

/** A subscription: connected or not; not connected, **Sign in** opens its engine's sign-in right here. */
function SubRow({ p, e, engines }: { p: Provider; e?: Engine; engines: string }) {
  const t = useT()
  const [open, setOpen] = React.useState(false)
  const close = React.useCallback(() => setOpen(false), [])
  const connected = !!e?.signed_in
  return (
    // the row is alone in its wrapper: the wrapper carries the row spacing (SettingRow's first:/last: would remove it)
    <div className="grid gap-3 py-4 first:pt-0 last:pb-0" data-testid={`provider-${p.id}`}>
      <SettingRow
        className="py-0"
        label={
          <span className="flex flex-wrap items-center gap-2">
            {p.label}
            <Badge variant={connected ? 'success' : 'muted'}>{t(connected ? 'providers.connected' : 'providers.notConnected')}</Badge>
          </span>
        }
        description={t('providers.usedBy', { engines })}
      >
        {e && !connected && !open && (canSignInHere(e) ? (
          <Button size="sm" variant="outline" data-testid="provider-signin" onClick={() => setOpen(true)}>{t('providers.signIn')}</Button>
        ) : (
          <Button size="sm" variant="outline" asChild>
            <Link to={`/settings/engine?engine=${encodeURIComponent(e.id)}`}>{t('providers.setUp', { engine: e.label })}</Link>
          </Button>
        ))}
      </SettingRow>
      {e && open && !connected && <SignInPanel e={e} onDone={close} onCancel={close} />}
      {e?.accounts && <AccountsBlock e={e} />}
    </div>
  )
}

function KeyRow({ p, names, engines }: { p: Provider; names: string[]; engines: string }) {
  const t = useT()
  const save = useSaveProvider()
  const lost = !!p.key && !names.includes(p.key)
  const usd = (n: number) => '$' + n.toFixed(2)
  return (
    <SettingRow
      label={
        <span className="flex flex-wrap items-center gap-2">
          {p.label}
          <Badge variant={p.connected ? 'success' : 'muted'}>{t(p.connected ? 'providers.connected' : 'providers.notConnected')}</Badge>
          {p.url && (
            <a href={p.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-normal text-muted-foreground underline">
              {t('providers.getKey')} <ExternalLink className="size-3" />
            </a>
          )}
        </span>
      }
      description={
        <span className="grid gap-0.5">
          <span>{t('providers.usedBy', { engines })}</span>
          {lost && <span className="text-destructive">{t('providers.lost', { name: p.key! })}</span>}
          {p.usage && (
            <span>
              {p.usage.remaining != null
                ? t('providers.credits', { left: usd(p.usage.remaining), limit: usd(p.usage.limit ?? 0) })
                : t('providers.used', { used: usd(p.usage.used) })}
            </span>
          )}
        </span>
      }
    >
      <div className="flex flex-wrap items-center justify-end gap-2" data-testid={`provider-${p.id}`}>
        {!p.key && p.suggested && (
          <Button size="sm" variant="outline" onClick={() => save.mutate({ id: p.id, key: p.suggested! })} loading={save.isPending}>
            {t('providers.use', { name: p.suggested })}
          </Button>
        )}
        <Select
          value={p.key || NONE}
          onValueChange={(v) => save.mutate({ id: p.id, key: v === NONE ? '' : v })}
          options={[{ value: NONE, label: t('providers.noKey') }, ...names.map((n) => ({ value: n, label: n }))]}
          className="w-auto min-w-44 font-mono text-[13px]"
          aria-label={t('providers.keyOf', { provider: p.label })}
        />
      </div>
    </SettingRow>
  )
}
