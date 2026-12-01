// Feature page "Local models" (/local-models, Settings -> Features -> local_models_feature): every AI model that runs on
// this server, found by a scan, in two families: the ones served with an API key (text, images: Ollama, LocalAI, any
// OpenAI-compatible server) and the ones only Harness uses (voice: dictation, reading aloud); the address, the keys,
// the servers. Installing an engine, adding or removing a model opens a session draft (AskSession): the session picks
// the engine that suits the machine. The tab is in the URL (?tab=images).
import * as React from 'react'
import { Link, useSearchParams } from 'react-router'
import { AudioLines, Boxes, Cpu, Image, KeyRound, LayoutGrid, MessageSquareText, Server, Settings2, type LucideIcon } from 'lucide-react'
import { useT } from '@/i18n'
import { useLocalModels, useSettings } from '@/lib/queries'
import type { LocalModelsStatus } from '@/lib/types'
import { cn } from '@/lib/utils'
import { Badge, Button, EmptyState, Skeleton, StatusDot } from '@/components/ui'
import { Callout } from '@/features/common'
import { Page } from '@/components/shell/Page'
import { PageList } from '@/components/shell/PageList'
import { Access, AskSession, Keys, Models, Servers, Suggestions } from './parts'
import { VoicePanel } from './VoicePanel'

type Tab = 'overview' | 'text' | 'images' | 'voice' | 'access' | 'servers'
const TABS: Tab[] = ['overview', 'text', 'images', 'voice', 'access', 'servers']
const ICON: Record<Tab, LucideIcon> = { overview: LayoutGrid, text: MessageSquareText, images: Image, voice: AudioLines, access: KeyRound, servers: Server }

const textModels = (st: LocalModelsStatus) => (st.models || []).filter((m) => m.kind === 'text' || m.kind === 'embeddings')
const imageModels = (st: LocalModelsStatus) => (st.models || []).filter((m) => m.kind === 'image')
const voiceCount = (st: LocalModelsStatus) =>
  (st.voice?.dictation?.models.filter((m) => m.present).length || 0) + (st.voice?.reading?.voices.length || 0) + (st.models || []).filter((m) => m.kind === 'voice').length

function Nav({ tab, onTab, st }: { tab: Tab; onTab: (t: Tab) => void; st?: LocalModelsStatus }) {
  const t = useT()
  const n: Partial<Record<Tab, number>> = st?.models
    ? { text: textModels(st).length, images: imageModels(st).length, voice: voiceCount(st), access: st.keys?.length, servers: st.servers?.length }
    : {}
  const section: Partial<Record<Tab, string>> = { text: t('local.nav.served'), voice: t('local.nav.harness'), access: t('local.nav.access') }
  return (
    <PageList id="local-models" label={t('nav.localModels')}>
      <nav aria-label={t('nav.localModels')} className="min-h-0 flex-1 overflow-y-auto p-2" data-testid="local-nav">
        <ul className="grid gap-0.5">
          {TABS.map((id) => {
            const Icon = ICON[id]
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
                    {n[id] != null && <span className="min-w-5 text-right text-xs tabular-nums text-muted-foreground">{n[id]}</span>}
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

function Tile({ icon: Icon, title, badge, lines, onOpen, testid }: { icon: LucideIcon; title: string; badge: string; lines: { ok: boolean; text: string }[]; onOpen: () => void; testid: string }) {
  return (
    <button type="button" onClick={onOpen} className="grid gap-3 rounded-xl border bg-card p-4 text-left transition-colors hover:bg-accent/50" data-testid={testid}>
      <span className="flex items-center gap-2.5">
        <span className="flex size-8 items-center justify-center rounded-lg border border-primary/30 bg-primary/10 text-primary"><Icon className="size-4" /></span>
        <span className="flex-1 text-[15px] font-semibold">{title}</span>
        <Badge variant="muted">{badge}</Badge>
      </span>
      <span className="grid gap-1.5">
        {lines.map((l) => (
          <span key={l.text} className="flex items-center gap-2 text-[13px] text-muted-foreground">
            <StatusDot tone={l.ok ? 'ok' : 'idle'} /> {l.text}
          </span>
        ))}
      </span>
    </button>
  )
}

function Overview({ st, onTab }: { st: LocalModelsStatus; onTab: (t: Tab) => void }) {
  const t = useT()
  const m = st.machine
  const tm = textModels(st).length
  const im = imageModels(st).length
  const d = st.voice?.dictation
  const r = st.voice?.reading
  // the servers that serve models of a kind, by name (Ollama, LocalAI...), from the scan
  const servedBy = (kinds: string[]) => {
    const names = [...new Set((st.models || []).filter((x) => kinds.includes(x.kind)).map((x) => x.source.split(' (')[0]))]
    return names.length ? { ok: true, text: t('local.ov.servedBy', { names: names.join(', ') }) } : { ok: false, text: t('local.ov.noEngine') }
  }
  return (
    <div className="grid gap-5">
      <p className="max-w-3xl text-[13px] text-muted-foreground">{t('local.ov.intro')}</p>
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
      <div className="grid gap-3 md:grid-cols-3">
        <Tile icon={MessageSquareText} title={t('local.tab.text')} badge={t('local.ov.served')} onOpen={() => onTab('text')} testid="local-tile-text"
          lines={[servedBy(['text', 'embeddings']), { ok: tm > 0, text: t('local.ov.models', { count: tm }) }]} />
        <Tile icon={Image} title={t('local.tab.images')} badge={t('local.ov.served')} onOpen={() => onTab('images')} testid="local-tile-images"
          lines={[servedBy(['image']), { ok: im > 0, text: t('local.ov.models', { count: im }) }]} />
        <Tile icon={AudioLines} title={t('local.tab.voice')} badge={t('local.ov.harnessOnly')} onOpen={() => onTab('voice')} testid="local-tile-voice"
          lines={[
            { ok: !!d?.installed, text: d?.installed ? t('local.ov.dictationOn') : t('local.ov.dictationOff') },
            { ok: !!r?.ready, text: r?.ready ? t('local.ov.readingOn', { count: r.voices.length }) : t('local.ov.readingOff') },
          ]} />
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        <div className="grid gap-1.5 rounded-xl border bg-card p-4 text-[13px]">
          <span className="font-semibold">{t('local.ov.servedTitle')}</span>
          <span className="text-muted-foreground">{t('local.ov.servedDesc')}</span>
          <code className="mt-1 truncate rounded-md border bg-sunken px-2.5 py-1.5 font-mono text-[12.5px]">{st.url || st.local_url}</code>
          <span><Button size="sm" variant="outline" className="mt-1" onClick={() => onTab('access')}><KeyRound /> {t('local.ov.toAccess')}</Button></span>
        </div>
        <div className="grid gap-1.5 rounded-xl border bg-card p-4 text-[13px]">
          <span className="font-semibold">{t('local.ov.harnessTitle')}</span>
          <span className="text-muted-foreground">{t('local.ov.harnessDesc')}</span>
          <span><Button size="sm" variant="outline" className="mt-1" asChild><Link to="/settings/voice"><Settings2 /> {t('local.voice.settings')}</Link></Button></span>
        </div>
      </div>
    </div>
  )
}

export default function LocalModelsPage() {
  const t = useT()
  const { data: s } = useSettings()
  const on = !!s?.local_models_feature
  const [fast, setFast] = React.useState(false)
  const { data: st, isLoading } = useLocalModels(on, fast ? 2000 : 30000)
  const busy = st?.voice?.dictation?.install?.state === 'running' || st?.voice?.reading?.install?.state === 'running'
  React.useEffect(() => setFast(busy), [busy])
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
        ) : tab === 'text' ? (
          <div className="grid gap-4">
            <NoGpu st={st} />
            <Models st={st} models={textModels(st)} title={t('local.models.text')} empty={t('local.models.none')} />
            <Suggestions st={st} kinds={['text', 'embeddings']} />
            <AskSession st={st} title={t('local.ask.title')} description={t('local.ask.textDesc')} testid="local-ask-text"
              asks={[t('local.ask.textStart'), t('local.ask.textCode'), t('local.ask.textEmbed')]} />
          </div>
        ) : tab === 'images' ? (
          <div className="grid gap-4">
            <NoGpu st={st} images />
            <Models st={st} models={imageModels(st)} title={t('local.models.images')} empty={t('local.models.noneImages')} />
            <Suggestions st={st} kinds={['image']} />
            <AskSession st={st} title={t('local.ask.title')} description={t('local.ask.imagesDesc')} testid="local-ask-images"
              asks={[t('local.ask.imagesStart'), t('local.ask.imagesBetter')]} />
            {imageModels(st).length > 0 && <Access st={st} images />}
          </div>
        ) : tab === 'voice' ? (
          <VoicePanel st={st} />
        ) : tab === 'access' ? (
          <div className="grid gap-4">
            <Access st={st} />
            <Keys st={st} />
          </div>
        ) : (
          <Servers st={st} />
        )}
      </Page>
    </>
  )
}
