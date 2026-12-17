// What the organization decides, on the Accounts page (AccountsPage.tsx): who decides each feature (Rules), the
// name, the domain, the default limits, the keys and the Claude connection given to accounts (Organization), the
// product name and logo shown instead of the Harness ones (Brand), and what the administrator did (Journal).
import * as React from 'react'
import { History, ImagePlus, RefreshCw, Trash2 } from 'lucide-react'
import { tDyn, useLang, useT } from '@/i18n'
import { useHubJournal, useHubLogo, useSaveHubClaude, useSaveHubOrg, useSecrets } from '@/lib/queries'
import type { HubLimits, HubRuleMode, HubStatus } from '@/lib/types'
import { fmtBytes, fmtRelative } from '@/lib/format'
import { Badge, Button, Checkbox, EmptyState, FormField, Input, SecretInput, Segmented, Skeleton, Switch, confirm, toast } from '@/components/ui'
import { Callout } from '@/features/common'
import { SettingsCard } from '@/pages/settings/sections/ui'
import { LimitFields, featureLabel, keepTyped, limitChanges, useRunHubUpdate } from './accounts'

/** Tells which accounts could not be told a change (stopped ones are told when they start). */
function synced(t: ReturnType<typeof useT>, sync: Record<string, string>) {
  const failed = Object.entries(sync).filter(([, e]) => e)
  if (failed.length) toast.error(t('accounts.sync.failed'), failed.map(([k, e]) => `${k}: ${e}`).join('\n'))
}

export function Rules({ st }: { st: HubStatus }) {
  const t = useT()
  const save = useSaveHubOrg()
  const org = st.org!
  const modes: { value: HubRuleMode; label: string }[] = [
    { value: 'free', label: t('accounts.rules.free') },
    { value: 'all', label: t('accounts.rules.all') },
    { value: 'account', label: t('accounts.rules.account') },
  ]
  return (
    <SettingsCard title={t('accounts.rules.title')} description={t('accounts.rules.desc')}>
      <ul className="divide-y" data-testid="accounts-rules">
        {(st.features || []).map((f) => {
          const r = org.features[f]
          const set = (mode: HubRuleMode, value: boolean) => save.mutate({ features: { [f]: { mode, value } } }, { onSuccess: (d) => synced(t, d.sync) })
          return (
            <li key={f} className="flex flex-wrap items-center gap-x-4 gap-y-2 py-3 first:pt-0 last:pb-0">
              <div className="grid min-w-[min(100%,12rem)] flex-1 gap-0.5">
                <span className="text-sm font-medium">{t(featureLabel(f))}</span>
                <span className="text-[13px] text-muted-foreground">{t(`accounts.rules.${r.mode}Hint`, { state: t(r.value ? 'accounts.rules.on' : 'accounts.rules.off') })}</span>
              </div>
              <Segmented size="sm" value={r.mode} onChange={(m) => !save.isPending && set(m, r.value)} options={modes} aria-label={t(featureLabel(f))} />
              <Switch checked={r.value} disabled={r.mode === 'free' || save.isPending} onCheckedChange={(v) => set(r.mode, v)} aria-label={t('accounts.rules.value')} className={r.mode === 'free' ? 'invisible' : undefined} data-testid={`accounts-rule-${f}`} />
            </li>
          )
        })}
      </ul>
    </SettingsCard>
  )
}

export function Organization({ st }: { st: HubStatus }) {
  const t = useT()
  const org = st.org!
  const save = useSaveHubOrg()
  const claude = useSaveHubClaude()
  const up = useRunHubUpdate(st)
  const { data: secrets, isError: secretsFailed } = useSecrets()
  // null = not edited here: what the server has (changed in another tab, by the CLI) is shown and never sent back
  const [nameEdit, setName] = React.useState<string | null>(null)
  const [domainEdit, setDomain] = React.useState<string | null>(null)
  const name = nameEdit ?? org.name
  const domain = domainEdit ?? org.domain
  // only the limits changed here are sent: the others follow what the server has
  const [limitsEdit, setLimits] = React.useState<Partial<HubLimits>>({})
  const limits = { ...org.limits, ...limitsEdit }
  const limitsSent = limitChanges(limitsEdit, org.limits)
  const [kind, setKind] = React.useState<'api_key' | 'token'>(org.claude || 'api_key')
  const [value, setValue] = React.useState('')
  const hasAccounts = !!st.accounts?.length
  const outdated = up.outdated
  const done = { onSuccess: (d: { sync: Record<string, string> }) => synced(t, d.sync) }
  const vault = (secrets || []).map((s) => s.name)
  // a key given to the accounts then deleted from the vault stays listed, to be unticked (the server refuses the list while it is there)
  const gone = org.keys.filter((k) => secrets && !vault.includes(k))
  const names = [...vault, ...gone]
  const users = (st.accounts || []).filter((a) => a.claude === 'org').length
  const toggleKey = async (n: string, on: boolean) => {
    if (!on && !gone.includes(n) && !(await confirm({ title: t('accounts.keys.removeTitle', { name: n }), description: t('accounts.keys.removeDesc'), destructive: true, confirmText: t('accounts.keys.remove') }))) return
    // the keys deleted from the vault go too: the server refuses the whole list while one of them is in it
    const kept = org.keys.filter((k) => k !== n && !gone.includes(k))
    save.mutate({ keys: on ? [...kept, n] : kept }, done)
  }
  const saveOrg = () => {
    const body: { name?: string; domain?: string } = {}
    if (nameEdit != null && nameEdit !== org.name) body.name = nameEdit
    if (!hasAccounts && domainEdit != null && domainEdit !== org.domain) body.domain = domainEdit
    // what was typed during the request stays in the field
    const sent = { name: nameEdit, domain: domainEdit }
    save.mutate(body, { onSuccess: (d) => { setName((cur) => (cur === sent.name ? null : cur)); setDomain((cur) => (cur === sent.domain ? null : cur)); synced(t, d.sync) } })
  }
  const removeClaude = async () => {
    const ok = await confirm({
      title: t('accounts.orgClaude.removeTitle'),
      description: users ? t('accounts.orgClaude.removeDesc', { count: users }) : t('accounts.orgClaude.removeDescNone'),
      destructive: true,
      confirmText: t('accounts.orgClaude.remove'),
    })
    if (ok) claude.mutate({ kind: null }, done)
  }
  return (
    <div className="grid grid-cols-1 gap-4">
      <SettingsCard
        title={t('accounts.org.title')}
        description={t('accounts.org.desc')}
        actions={<Button size="sm" loading={save.isPending} disabled={name === org.name && (hasAccounts || domain === org.domain)} onClick={saveOrg} data-testid="accounts-org-save">{t('common.save')}</Button>}
      >
        <div className="grid items-start gap-3 sm:grid-cols-2">
          <FormField label={t('accounts.org.name')}>
            <Input value={name} onChange={(e) => setName(e.target.value)} placeholder="Acme" data-testid="accounts-org-name" />
          </FormField>
          <FormField label={t('accounts.org.domain')} hint={hasAccounts ? t('accounts.org.domainLocked') : t('accounts.org.domainHint', { domain: domain || 'example.com' })}>
            <Input value={domain} onChange={(e) => setDomain(e.target.value)} disabled={hasAccounts} placeholder="example.com" autoCapitalize="none" spellCheck={false} data-testid="accounts-org-domain" />
          </FormField>
        </div>
      </SettingsCard>
      <SettingsCard
        title={t('accounts.org.limits')}
        description={t('accounts.org.limitsDesc')}
        actions={<Button size="sm" loading={save.isPending} disabled={!Object.keys(limitsSent).length} onClick={() => save.mutate({ limits: limitsSent }, { onSuccess: (d) => { setLimits((cur) => keepTyped(cur, limitsSent)); synced(t, d.sync) } })}>{t('common.save')}</Button>}
      >
        <LimitFields value={limits} onChange={(v) => setLimits(limitChanges(v, org.limits))} />
      </SettingsCard>
      <SettingsCard title={t('accounts.share.title')} description={t('accounts.share.desc')}>
        <div className="grid gap-3">
          <label className="flex items-center justify-between gap-4 text-sm font-medium">
            {t('accounts.share.switch')}
            <Switch checked={org.share} disabled={save.isPending} onCheckedChange={(v) => save.mutate({ share: v }, done)} data-testid="accounts-share" />
          </label>
          {org.share && st.share && (
            <p className="break-words text-[13px] text-muted-foreground">
              {t('accounts.share.where', { path: st.share.path })}
              {st.share.size != null && <> · {t('accounts.share.size', { size: fmtBytes(st.share.size) })}</>}
            </p>
          )}
          {org.share && st.share?.warn && <Callout tone="warning">{t('accounts.share.warn')}</Callout>}
          <p className="text-[13px] text-muted-foreground">{t('accounts.share.note')}</p>
        </div>
      </SettingsCard>
      <SettingsCard title={t('accounts.keys.title')} description={t('accounts.keys.desc')}>
        {secretsFailed && !secrets ? (
          <p className="text-[13px] text-destructive">{t('accounts.readFailed')}</p>
        ) : !names.length ? (
          <p className="text-[13px] text-muted-foreground">{t('accounts.keys.none')}</p>
        ) : (
          <ul className="grid gap-2 sm:grid-cols-2" data-testid="accounts-keys">
            {names.map((n) => (
              <li key={n}>
                <label className="flex items-center gap-2.5 font-mono text-[13px]">
                  <Checkbox checked={org.keys.includes(n)} disabled={save.isPending} onCheckedChange={(v) => void toggleKey(n, v === true)} />
                  <span className={gone.includes(n) ? 'text-muted-foreground line-through' : undefined} title={gone.includes(n) ? t('accounts.keys.gone') : undefined}>{n}</span>
                </label>
              </li>
            ))}
          </ul>
        )}
      </SettingsCard>
      <SettingsCard
        title={t('accounts.orgClaude.title')}
        description={t('accounts.orgClaude.desc')}
        actions={org.claude ? <Badge variant="success">{t(`accounts.orgClaude.${org.claude}`)}</Badge> : undefined}
      >
        <div className="grid gap-3">
          <Segmented value={kind} onChange={setKind} aria-label={t('accounts.orgClaude.title')} options={[{ value: 'api_key', label: t('accounts.orgClaude.api_key') }, { value: 'token', label: t('accounts.orgClaude.token') }]} />
          {kind === 'token' && <Callout tone="warning" title={t('accounts.orgClaude.warnTitle')}>{t('accounts.orgClaude.warn')}</Callout>}
          <div className="flex flex-wrap items-end gap-2">
            <SecretInput className="min-w-56 flex-1" value={value} onChange={(e) => setValue(e.target.value)} aria-label={t('accounts.orgClaude.title')} placeholder={kind === 'api_key' ? 'sk-ant-api…' : 'sk-ant-oat…'} data-testid="accounts-claude-value" />
            <Button variant="outline" disabled={value.length < 20} loading={claude.isPending} onClick={() => claude.mutate({ kind, value }, { onSuccess: (d) => { setValue(''); synced(t, d.sync) } })}>{t('common.save')}</Button>
            {org.claude && <Button variant="ghost" loading={claude.isPending} onClick={removeClaude} data-testid="accounts-claude-remove"><Trash2 /> {t('accounts.orgClaude.remove')}</Button>}
          </div>
        </div>
      </SettingsCard>
      <SettingsCard title={t('accounts.update.card')} description={t('accounts.update.cardDesc', { version: st.version || '' })}>
        <div className="flex flex-wrap items-center gap-3">
          <Button variant="outline" disabled={!hasAccounts} loading={up.pending} onClick={up.run} data-testid="accounts-update"><RefreshCw /> {t('accounts.update.go')}</Button>
          <span className="text-[13px] text-muted-foreground">{outdated ? t('accounts.update.behind', { count: outdated }) : hasAccounts ? t('accounts.update.upToDate') : ''}</span>
        </div>
      </SettingsCard>
    </div>
  )
}

function LogoSlot({ st, dark }: { st: HubStatus; dark?: boolean }) {
  const t = useT()
  const logo = useHubLogo()
  const input = React.useRef<HTMLInputElement>(null)
  const has = dark ? st.org!.brand.logo_dark : st.org!.brand.logo
  const [rev, setRev] = React.useState(0)
  const done = { onSuccess: (d: { sync: Record<string, string> }) => { setRev((n) => n + 1); synced(t, d.sync) } }
  const remove = async () => {
    if (await confirm({ title: t('accounts.brand.removeTitle'), description: t('accounts.brand.removeDesc'), destructive: true, confirmText: t('accounts.brand.remove') })) logo.mutate({ file: null, dark }, done)
  }
  return (
    <div className="grid justify-items-start gap-2">
      <span className="text-sm font-medium">{t(dark ? 'accounts.brand.logoDark' : 'accounts.brand.logo')}</span>
      <span className={`flex size-20 items-center justify-center rounded-xl border ${dark ? 'bg-zinc-900' : 'bg-white'}`}>
        {has ? <img src={`/api/brand/logo?dark=${dark ? 1 : 0}&v=${rev}`} alt="" className="size-14 object-contain" /> : <ImagePlus className="size-6 text-muted-foreground" />}
      </span>
      <input ref={input} type="file" accept="image/png,image/svg+xml,image/webp,image/jpeg" hidden onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) logo.mutate({ file: f, dark }, done) }} data-testid={`accounts-logo-${dark ? 'dark' : 'light'}`} />
      <span className="flex gap-2">
        <Button size="sm" variant="outline" loading={logo.isPending} onClick={() => input.current?.click()}>{t('accounts.brand.choose')}</Button>
        {has && <Button size="sm" variant="ghost" disabled={logo.isPending} onClick={remove} aria-label={t('accounts.brand.remove')}><Trash2 /></Button>}
      </span>
    </div>
  )
}

export function Brand({ st }: { st: HubStatus }) {
  const t = useT()
  const save = useSaveHubOrg()
  const [name, setName] = React.useState(st.org!.brand.name)
  return (
    <div className="grid grid-cols-1 gap-4">
      <SettingsCard
        title={t('accounts.brand.title')}
        description={t('accounts.brand.desc')}
        actions={<Button size="sm" loading={save.isPending} disabled={name === st.org!.brand.name} onClick={() => save.mutate({ brand_name: name }, { onSuccess: (d) => synced(t, d.sync) })} data-testid="accounts-brand-save">{t('common.save')}</Button>}
      >
        <FormField label={t('accounts.brand.name')} hint={t('accounts.brand.nameHint')}>
          <Input value={name} onChange={(e) => setName(e.target.value)} maxLength={40} placeholder="Acme AI" data-testid="accounts-brand-name" />
        </FormField>
      </SettingsCard>
      <SettingsCard title={t('accounts.brand.logos')} description={t('accounts.brand.logosDesc')}>
        <div className="flex flex-wrap gap-8">
          <LogoSlot st={st} />
          <LogoSlot st={st} dark />
        </div>
      </SettingsCard>
      <Callout tone="info">{t('accounts.brand.theme')}</Callout>
    </div>
  )
}

export function Journal() {
  const t = useT()
  const lang = useLang()
  const { data, isLoading, isError, refetch } = useHubJournal()
  if (isLoading) return <Skeleton className="h-40 rounded-xl" />
  if (isError) return <EmptyState icon={History} title={t('accounts.readFailed')} action={<Button variant="outline" onClick={() => refetch()}><RefreshCw /> {t('common.retry')}</Button>} />
  if (!data?.events.length) return <EmptyState title={t('accounts.journal.none')} />
  return (
    <SettingsCard title={t('accounts.tab.journal')} description={t('accounts.tabDesc.journal')}>
      <ul className="divide-y" data-testid="accounts-journal">
        {data.events.map((e, i) => (
          <li key={i} className="flex flex-wrap items-baseline gap-x-3 py-2 text-[13px]">
            <span className="font-medium">{tDyn(t, `accounts.journal.${e.action}`, e.action)}</span>
            <span className="font-mono text-muted-foreground">{e.account}</span>
            {e.detail && <span className="text-muted-foreground">{e.detail}</span>}
            <span className="ml-auto text-xs text-muted-foreground">{fmtRelative(e.at, lang)}</span>
          </li>
        ))}
      </ul>
    </SettingsCard>
  )
}
