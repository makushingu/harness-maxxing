// Feature page "Accounts" (/accounts, Settings -> Features -> accounts_feature): the Hub. Several people on this server,
// each with a Harness of their own in a container. The list on the left: the accounts, then what the organization
// decides (rules per feature, keys and connection given to accounts, brand) and the journal of what the administrator
// did. An account opens as a page (?a=<id>), a new one too (?new=1): no dialog. The tab is in the URL (?tab=rules).
import * as React from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'
import { Building2, Check, CircleAlert, History, MessageSquarePlus, Palette, Plus, RefreshCw, Settings2, SlidersHorizontal, Users } from 'lucide-react'
import { useT } from '@/i18n'
import { useHub, useHubDns, useSettings } from '@/lib/queries'
import type { HubStatus } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button, EmptyState, Skeleton, StatusDot } from '@/components/ui'
import { Callout } from '@/features/common'
import { Page } from '@/components/shell/Page'
import { PageList } from '@/components/shell/PageList'
import { draftUrl } from '@/features/agents/EditWithClaude'
import { useHarnessTopic } from '@/pages/settings/sections/harnessTopic'
import { AccountDetail, AccountList, NewAccount, tone } from './accounts'
import { Brand, Journal, Organization, Rules } from './org'

type Tab = 'accounts' | 'rules' | 'org' | 'brand' | 'journal'
const TABS: Tab[] = ['accounts', 'rules', 'org', 'brand', 'journal']
const ICON = { accounts: Users, rules: SlidersHorizontal, org: Building2, brand: Palette, journal: History } as const

function Nav({ tab, account, st, go }: { tab: Tab; account: string; st?: HubStatus; go: (p: Record<string, string>) => void }) {
  const t = useT()
  const item = 'relative flex h-9 w-full items-center gap-2.5 rounded-md px-2.5 text-sm max-md:text-[15px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground'
  const on = 'bg-accent font-medium text-foreground hover:bg-accent'
  return (
    <PageList id="accounts" label={t('nav.accounts')}>
      <nav aria-label={t('nav.accounts')} className="min-h-0 flex-1 overflow-y-auto p-2" data-testid="accounts-nav">
        <ul className="grid gap-0.5">
          {TABS.map((id) => {
            const Icon = ICON[id]
            return (
              <React.Fragment key={id}>
                {id === 'rules' && <li className="mt-4 mb-1 px-2.5 text-[11px] font-semibold tracking-wider text-muted-foreground/80 uppercase">{t('accounts.nav.org')}</li>}
                <li>
                  <button type="button" onClick={() => go({ tab: id })} aria-current={tab === id && !account ? 'page' : undefined} className={cn(item, tab === id && !account && on)} data-testid={`accounts-tab-${id}`}>
                    <Icon className={cn('size-4 shrink-0', tab === id && !account && 'text-primary')} />
                    <span className="flex-1 truncate text-left">{t(`accounts.tab.${id}`)}</span>
                    {id === 'accounts' && !!st?.accounts && <span className="text-xs tabular-nums text-muted-foreground">{st.accounts.length}</span>}
                  </button>
                </li>
                {id === 'accounts' &&
                  (st?.accounts || []).map((a) => (
                    <li key={a.id}>
                      <button type="button" onClick={() => go({ a: a.id })} aria-current={account === a.id ? 'page' : undefined} className={cn(item, 'pl-9', account === a.id && on)} data-testid={`accounts-nav-${a.id}`}>
                        <span className="flex-1 truncate text-left">{a.name || a.id}</span>
                        <StatusDot tone={tone(a.status)} label={t(`accounts.status.${a.status}`)} />
                      </button>
                    </li>
                  ))}
              </React.Fragment>
            )
          })}
        </ul>
      </nav>
    </PageList>
  )
}

/** The three things a server needs before its first account, as a list that ticks itself: containers (a session
 * installs Incus, skill maxxing-accounts), the domain of the accounts, and its DNS record, checked from here. Shown
 * while one of them is missing. */
function Setup({ st, go }: { st: HubStatus; go: (p: Record<string, string>) => void }) {
  const t = useT()
  const navigate = useNavigate()
  const topic = useHarnessTopic()
  const problems = (st.check?.problems || []).filter((p) => p !== 'no_disk_quota')
  const domain = st.org?.domain || ''
  const { data: dns, isFetching, refetch } = useHubDns(domain)
  // hidden only once the record is known to be right (not while it is asked, nor when it cannot be told)
  if (!problems.length && dns?.ok === true) return null
  const server = problems.filter((p) => p !== 'no_domain')
  const prompt = [
    'Prepare this server for the Accounts page (skill maxxing-accounts).',
    '',
    `Context: \`maxxing hub check\` reports: ${problems.join(', ')}. This server has ${st.host?.cpus ?? '?'} processor cores, ${Math.round((st.host?.memory ?? 0) / 2 ** 30)} GB of memory and ${Math.round((st.host?.disk_free ?? 0) / 2 ** 30)} GB of free disk.`,
    'Run `maxxing hub setup` (tell me the size of the storage pool first), then `maxxing hub check`, and tell me which DNS record the accounts need.',
  ].join('\n')
  const record = dns?.record || `*.${domain}`
  const ip = dns?.expected.join(', ') || ''
  const row = (n: number, done: boolean, title: string, body: React.ReactNode, action?: React.ReactNode) => (
    <li className="flex flex-wrap items-center gap-3 py-3 first:pt-0 last:pb-0" data-testid={`accounts-setup-${n}`} data-done={done}>
      <span className={cn('grid size-6 shrink-0 place-items-center rounded-full border text-xs tabular-nums', done ? 'border-transparent bg-success/15 text-success' : 'text-muted-foreground')}>
        {done ? <Check className="size-4" /> : n}
      </span>
      <div className="grid min-w-0 flex-[1_1_14rem] gap-0.5">
        <span className="text-sm font-medium">{title}</span>
        <span className="text-[13px] text-muted-foreground">{body}</span>
      </div>
      {action}
    </li>
  )
  return (
    <div className="rounded-xl border bg-card p-4" data-testid="accounts-setup">
      <div className="mb-3 text-sm font-semibold">{t('accounts.setup.title')}</div>
      <ol className="divide-y">
        {row(
          1,
          !server.length,
          t('accounts.setup.server'),
          server.length ? server.map((p) => <span key={p} className="block">{t(`accounts.problem.${p}`)}</span>) : t('accounts.setup.serverOk'),
          server.length && !server.includes('managed') ? <Button size="sm" onClick={() => navigate(draftUrl(topic, prompt))} data-testid="accounts-prepare"><MessageSquarePlus /> {t('accounts.prepare')}</Button> : undefined,
        )}
        {row(
          2,
          !!domain,
          t('accounts.setup.domain'),
          domain ? t('accounts.setup.domainOk', { domain }) : t('accounts.setup.domainDo'),
          domain ? undefined : <Button size="sm" variant={server.length ? 'outline' : 'default'} onClick={() => go({ tab: 'org' })}><Settings2 /> {t('accounts.tab.org')}</Button>,
        )}
        {row(
          3,
          dns?.ok === true,
          t('accounts.setup.dns'),
          !domain ? (
            t('accounts.setup.dnsAfter')
          ) : dns?.ok === true ? (
            t('accounts.setup.dnsOk', { record })
          ) : (
            <>
              <span className="block">{ip ? t('accounts.setup.dnsDo', { record, ip }) : t('accounts.setup.dnsDoNoIp', { record })}</span>
              {dns && <span className="block">{dns.ok === null ? t('accounts.setup.dnsUnknown') : dns.found.length ? t('accounts.setup.dnsElse', { found: dns.found.join(', ') }) : t('accounts.setup.dnsNone')}</span>}
            </>
          ),
          domain && dns?.ok !== true ? <Button size="sm" variant="outline" loading={isFetching} onClick={() => refetch()} data-testid="accounts-dns-check"><RefreshCw /> {t('accounts.setup.check')}</Button> : undefined,
        )}
      </ol>
    </div>
  )
}

export default function AccountsPage() {
  const t = useT()
  const { data: s } = useSettings()
  const on = !!s?.accounts_feature
  const [params, setParams] = useSearchParams()
  const account = params.get('a') || ''
  const creating = params.get('new') === '1'
  const asked = params.get('tab') as Tab | null
  const tab: Tab = asked && TABS.includes(asked) ? asked : 'accounts'
  const { data: st, isLoading, isError, refetch } = useHub(on, 5000)
  const go = (p: Record<string, string>) => setParams(new URLSearchParams(p))

  if (s && !on)
    return (
      <Page title={t('nav.accounts')} description={t('accounts.desc')}>
        <EmptyState
          icon={Building2}
          title={s.managed ? t('accounts.managedTitle') : t('accounts.off')}
          description={s.managed ? t('accounts.managedDesc', { org: s.managed.org || '-' }) : t('accounts.offDesc')}
          action={s.managed ? undefined : <Button asChild><Link to="/settings/features"><Settings2 /> {t('accounts.turnOn')}</Link></Button>}
        />
      </Page>
    )

  const ready = !!st?.check?.ready
  const current = st?.accounts?.find((a) => a.id === account)
  const title = account ? current?.name || account : creating ? t('accounts.new.title') : t(`accounts.tab.${tab}`)
  const description = account ? current?.url : creating ? t('accounts.new.desc') : t(`accounts.tabDesc.${tab}`)
  return (
    <>
      <Nav tab={tab} account={account} st={st} go={go} />
      <Page
        title={title}
        description={description}
        width="wide"
        actions={tab === 'accounts' && !account && !creating && ready ? <Button onClick={() => go({ new: '1' })} data-testid="accounts-new"><Plus /> {t('accounts.new.button')}</Button> : undefined}
      >
        {!st && isError ? (
          <EmptyState icon={CircleAlert} title={t('accounts.readFailed')} action={<Button variant="outline" onClick={() => refetch()}><RefreshCw /> {t('common.retry')}</Button>} />
        ) : st && !st.on ? (
          <EmptyState icon={Building2} title={t('accounts.off')} description={t('accounts.offDesc')} />
        ) : isLoading || !st?.org ? (
          <div className="grid gap-3">{[0, 1, 2].map((i) => <Skeleton key={i} className="h-28 rounded-xl" />)}</div>
        ) : account ? (
          <AccountDetail key={account} st={st} id={account} back={() => go({})} />
        ) : creating ? (
          <NewAccount st={st} done={(id) => go(id ? { a: id } : {})} />
        ) : tab === 'accounts' ? (
          <div className="grid grid-cols-1 gap-4">
            <Setup st={st} go={go} />
            {st.check?.problems.includes('no_disk_quota') && <Callout tone="info">{t('accounts.problem.no_disk_quota')}</Callout>}
            <AccountList st={st} open={(id) => go({ a: id })} />
          </div>
        ) : tab === 'rules' ? (
          <Rules st={st} />
        ) : tab === 'org' ? (
          <Organization st={st} />
        ) : tab === 'brand' ? (
          <Brand st={st} />
        ) : (
          <Journal />
        )}
      </Page>
    </>
  )
}
