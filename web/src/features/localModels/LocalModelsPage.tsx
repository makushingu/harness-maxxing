// Feature page "Local models" (/local-models, Settings -> Features -> local_models_feature): every AI model that runs on
// this server, found by a scan, by use (text, vision, search, images, dictation, voice, video when one is found); all
// of them answer at one address with an API key, the voice models of Harness itself too. Installing an engine, adding
// or removing a model opens a session draft (AskSession): the session picks the engine that suits the machine. The tab
// is in the URL (?tab=images). The Usage tab: what each model did and who asked (Usage.tsx).
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { AudioLines, BarChart3, Boxes, Clapperboard, Cpu, Image, KeyRound, LayoutGrid, MessageSquareText, Mic, ScanEye, Search, Server, Settings2, type LucideIcon } from 'lucide-react'
import { useT } from '@/i18n'
import { useLocalModels, useSettings } from '@/lib/queries'
import type { LocalKind, LocalModelsStatus } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Button, EmptyState, Skeleton, StatusDot } from '@/components/ui'
import { Callout } from '@/features/common'
import { Page } from '@/components/shell/Page'
import { PageList } from '@/components/shell/PageList'
import { Access, AskSession, Engines, Example, Keys, Models, Suggestions } from './parts'
import { Usage } from './Usage'

/** The tabs of a use, and the kind of model each one lists (server: local_models.KINDS). */
const KIND = { text: 'text', vision: 'vision', search: 'embeddings', images: 'image', dictation: 'transcript', voice: 'tts', video: 'video' } as const satisfies Record<string, LocalKind>
type KindTab = keyof typeof KIND
type Tab = 'overview' | KindTab | 'access' | 'usage' | 'engines'
const KIND_TABS = Object.keys(KIND) as KindTab[]
const TABS: Tab[] = ['overview', ...KIND_TABS, 'access', 'usage', 'engines']
const ICON: Record<Tab, LucideIcon> = {
  overview: LayoutGrid, text: MessageSquareText, vision: ScanEye, search: Search, images: Image, dictation: Mic, voice: AudioLines,
  video: Clapperboard, access: KeyRound, usage: BarChart3, engines: Server,
}
/** The requests "Ask a session" offers on each tab (i18n keys local.ask.<tab>N). */
const ASKS: Record<KindTab, number> = { text: 2, vision: 1, search: 2, images: 2, dictation: 2, voice: 2, video: 1 }
const isKindTab = (t: Tab): t is KindTab => t in KIND

const ofKind = (st: LocalModelsStatus, tab: KindTab) => (st.models || []).filter((m) => m.kind === KIND[tab])
/** Video only once an engine serves one: nothing installs it here, and a CPU server cannot run it. */
const shown = (st: LocalModelsStatus | undefined, tab: Tab) => tab !== 'video' || (!!st && ofKind(st, 'video').length > 0)

function Nav({ tab, onTab, st }: { tab: Tab; onTab: (t: Tab) => void; st?: LocalModelsStatus }) {
  const t = useT()
  const section: Partial<Record<Tab, string>> = { text: t('local.nav.models'), access: t('local.nav.use') }
  const count = (id: Tab) =>
    !st?.models ? null : isKindTab(id) ? ofKind(st, id).length : id === 'access' ? st.keys?.length : id === 'engines' ? st.servers?.length : null
  return (
    <PageList id="local-models" label={t('nav.localModels')}>
      <nav aria-label={t('nav.localModels')} className="min-h-0 flex-1 overflow-y-auto p-2" data-testid="local-nav">
        <ul className="grid gap-0.5">
          {TABS.filter((id) => shown(st, id)).map((id) => {
            const Icon = ICON[id]
            const n = count(id)
            return (
              <React.Fragment key={id}>
                {section[id] && <li className="mt-4 mb-1 px-2.5 text-[11px] font-semibold tracking-wider text-muted-foreground/80 uppercase">{section[id]}</li>}
                <li>
                  <button
                    type="button"
                    onClick={() => onTab(id)}
                    aria-current={tab === id ? 'page' : undefined}
                    className={cn(
                      'relative flex h-9 w-full items-center gap-2.5 rounded-md px-2.5 text-sm max-md:text-[15px] text-muted-foreground transition-colors hover:bg-muted hover:text-foreground pointer-coarse:h-11',
                      tab === id && 'bg-accent font-medium text-foreground hover:bg-accent',
                    )}
                    data-testid={`local-tab-${id}`}
                  >
                    <Icon className={cn('size-4 shrink-0', tab === id && 'text-primary')} />
                    <span className="flex-1 truncate text-left">{t(`local.tab.${id}`)}</span>
                    {n != null && <span className="min-w-5 text-right text-xs tabular-nums text-muted-foreground">{n}</span>}
                    {n != null && isKindTab(id) && (
                      <StatusDot tone={n ? 'ok' : 'idle'} label={n ? t('local.nav.ready') : t('local.nav.empty')} />
                    )}
                  </button>
                </li>
              </React.Fragment>
            )
          })}
        </ul>
      </nav>
    </PageList>
  )
}

/** Without a graphics card everything still works, slowly: said once, where it matters. */
function NoGpu({ st, images }: { st: LocalModelsStatus; images?: boolean }) {
  const t = useT()
  if (!st.machine || st.machine.gpu) return null
  return <Callout tone="warning" title={t('local.gpu.none')}>{t(images ? 'local.gpu.images' : 'local.gpu.text', { ram: st.machine.ram_gb })}</Callout>
}

function Overview({ st, onTab }: { st: LocalModelsStatus; onTab: (t: Tab) => void }) {
  const t = useT()
  const m = st.machine
  return (
    <div className="grid gap-5">
      {m && (
        <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-xl border bg-card px-4 py-3 text-[13px]" data-testid="local-machine">
          <span className="flex items-center gap-2 font-medium"><Cpu className="size-4 text-muted-foreground" /> {t('local.ov.machine')}</span>
          <span className="text-muted-foreground">{t('local.ov.ram', { ram: m.ram_gb })}</span>
          {!!m.cpus && <span className="text-muted-foreground">{t('local.ov.cpus', { count: m.cpus })}</span>}
          <span className={cn('flex items-center gap-1.5', m.gpu ? 'text-success' : 'text-warning')}>
            <StatusDot tone={m.gpu ? 'ok' : 'warn'} /> {m.gpu ? t('local.ov.gpu') : t('local.ov.noGpu')}
          </span>
        </div>
      )}
      <NoGpu st={st} images />
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {KIND_TABS.filter((id) => shown(st, id)).map((id) => {
          const Icon = ICON[id]
          const list = ofKind(st, id)
          const names = [...new Set(list.map((x) => x.source.split(' (')[0]))]
          return (
            <button key={id} type="button" onClick={() => onTab(id)} className="grid content-start gap-2 rounded-xl border bg-card p-4 text-left transition-colors hover:bg-accent" data-testid={`local-tile-${id}`}>
              <span className="flex items-center gap-2.5">
                <span className="flex size-8 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary"><Icon className="size-4" /></span>
                <span className="flex-1 text-[15px] font-semibold">{t(`local.tab.${id}`)}</span>
                {list.length > 0 && <span className="text-xs tabular-nums text-muted-foreground">{t('local.ov.models', { count: list.length })}</span>}
              </span>
              <span className="text-[13px] text-muted-foreground">{t(`local.tabDesc.${id}`)}</span>
              <span className="flex items-center gap-2 text-[13px]">
                <StatusDot tone={list.length ? 'ok' : 'idle'} />
                {names.length ? t('local.ov.servedBy', { names: names.join(', ') }) : <span className="text-muted-foreground">{t('local.ov.noEngine')}</span>}
              </span>
            </button>
          )
        })}
      </div>
      <div className="grid gap-1.5 rounded-xl border bg-card p-4 text-[13px]">
        <span className="font-semibold">{t('local.ov.addressTitle')}</span>
        <span className="text-muted-foreground">{t('local.ov.addressDesc')}</span>
        <code className="mt-1 truncate rounded-md border bg-sunken px-2.5 py-1.5 font-mono text-[12.5px]">{st.url || st.local_url}</code>
        <span><Button size="sm" variant="outline" className="mt-1" onClick={() => onTab('access')}><KeyRound /> {t('local.ov.toAccess')}</Button></span>
      </div>
    </div>
  )
}

/** Dictation and voice: which model Harness itself uses, and where that is chosen. */
function HarnessUses({ st, tab }: { st: LocalModelsStatus; tab: KindTab }) {
  const t = useT()
  const used = ofKind(st, tab).find((m) => m.used)
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border bg-card px-4 py-3 text-[13px]" data-testid="local-harness-uses">
      <StatusDot tone={used ? 'ok' : 'idle'} />
      <span className="flex-1">{used ? t('local.harness.uses', { name: used.id }) : t('local.harness.none')}</span>
      <Button size="sm" variant="outline" asChild><Link to="/settings/voice"><Settings2 /> {t('local.harness.settings')}</Link></Button>
    </div>
  )
}

function KindPanel({ st, tab }: { st: LocalModelsStatus; tab: KindTab }) {
  const t = useT()
  const list = ofKind(st, tab)
  return (
    <div className="grid grid-cols-1 gap-4">
      {(tab === 'dictation' || tab === 'voice') && <HarnessUses st={st} tab={tab} />}
      {['text', 'vision', 'images', 'video'].includes(tab) && <NoGpu st={st} images={tab === 'images' || tab === 'video'} />}
      <Models st={st} models={list} title={t('local.models.title')} empty={t('local.models.none')} codeFilter={tab === 'text'} />
      <Suggestions st={st} kinds={[KIND[tab]]} />
      <AskSession st={st} title={t('local.ask.title')} description={t('local.ask.desc')} testid={`local-ask-${tab}`}
        asks={Array.from({ length: ASKS[tab] }, (_, i) => t(`local.ask.${tab}${i + 1}` as 'local.ask.text1'))} />
      {list.length > 0 && tab !== 'video' && <Example st={st} kind={KIND[tab]} model={(list.find((m) => m.used) || list[0]).id} />}
    </div>
  )
}

export default function LocalModelsPage() {
  const t = useT()
  const { data: s } = useSettings()
  const on = !!s?.local_models_feature
  const { data: st, isLoading } = useLocalModels(on, 30000)
  const [params, setParams] = useSearchParams()
  const asked = params.get('tab') as Tab | null
  const tab: Tab = asked && TABS.includes(asked) ? asked : 'overview'
  const onTab = (next: Tab) => {
    const p = new URLSearchParams(params)
    p.set('tab', next)
    setParams(p)
  }

  if (s && !on)
    return (
      <Page title={t('nav.localModels')} description={t('local.desc')}>
        <EmptyState
          icon={Boxes}
          title={t('local.off')}
          description={t('local.offDesc')}
          action={
            <Button asChild>
              <Link to="/settings/features"><Settings2 /> {t('local.turnOn')}</Link>
            </Button>
          }
        />
      </Page>
    )

  return (
    <>
      <Nav tab={tab} onTab={onTab} st={st} />
      <Page title={t(`local.tab.${tab}`)} description={t(`local.tabDesc.${tab}`)} width="wide">
        {isLoading || !st?.models ? (
          <div className="grid gap-3">
            {[0, 1, 2].map((i) => <Skeleton key={i} className="h-28 rounded-xl" />)}
          </div>
        ) : tab === 'overview' ? (
          <Overview st={st} onTab={onTab} />
        ) : isKindTab(tab) ? (
          <KindPanel key={tab} st={st} tab={tab} />
        ) : tab === 'usage' ? (
          <Usage />
        ) : tab === 'access' ? (
          <div className="grid grid-cols-1 gap-4">
            <Access st={st} />
            <Keys st={st} />
          </div>
        ) : (
          <Engines st={st} />
        )}
      </Page>
    </>
  )
}
