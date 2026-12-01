// Settings -> Providers (/settings/providers): who the models are paid to. A subscription is signed in by its engine
// (Settings -> Engine); a key provider uses the vault entry chosen here, among those of Settings -> Keys - one named
// like its usual variable is offered, never taken without being chosen.
import { Link } from 'react-router'
import { ExternalLink } from 'lucide-react'
import { useT } from '@/i18n'
import { useEngines, useProviders, useSaveProvider } from '@/lib/queries'
import type { Provider } from '@/lib/types'
import { Badge, Button, Select, Skeleton } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { SectionStack, SettingsCard } from '@/pages/settings/sections/ui'
import { AccountsBlock, AutoSwitch } from './AccountsBlock'

const NONE = '__none__'

export function ProvidersSettingsSection() {
  const t = useT()
  const { data } = useProviders(true)
  const { data: st } = useEngines()
  if (!data) return <Skeleton className="h-40" />
  const label = (id: string) => st?.engines.find((e) => e.id === id)?.label || id
  const subs = data.providers.filter((p) => p.kind === 'subscription')
  const keys = data.providers.filter((p) => p.kind === 'key')
  const severalAccounts = !!st?.engines.some((e) => (e.account_count ?? 0) >= 2)
  return (
    <SectionStack>
      <SettingsCard title={t('providers.subs.title')} description={t('providers.subs.desc')}>
        <div className="divide-y" data-testid="providers-subs">
          {subs.map((p) => {
            const eng = st?.engines.find((e) => e.id === p.engines[0])
            return (
              <div key={p.id}>
                <SettingRow label={p.label} description={t('providers.usedBy', { engines: p.engines.map(label).join(', ') })}>
                  <Button size="sm" variant="outline" asChild>
                    <Link to={`/settings/engine?engine=${encodeURIComponent(p.engines[0])}`}>{t('providers.signIn')}</Link>
                  </Button>
                </SettingRow>
                {eng?.accounts && <AccountsBlock e={eng} />}
              </div>
            )
          })}
        </div>
        {severalAccounts && <div className="mt-3"><AutoSwitch /></div>}
      </SettingsCard>
      <SettingsCard title={t('providers.keys.title')} description={t('providers.keys.desc')}>
        <div className="divide-y" data-testid="providers-keys">
          {keys.map((p) => <KeyRow key={p.id} p={p} names={data.keys} engines={p.engines.map(label).join(', ')} />)}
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
