// /settings/:section — left sub-nav on desktop, scrollable top tabs on mobile.
// Each section is its own component in ./sections/*.tsx (Telegram/Backup/Claude reuse src/features).
import * as React from 'react'
import { Link, Navigate, NavLink, useLocation, useNavigate, useParams } from 'react-router'
import { ChevronRight, Search, X } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT, withGroups } from '@/i18n'
import { PageHeader, useDocumentTitle } from '@/components/shell/Page'
import { useIsMobile } from '@/stores/media'
import { Input } from '@/components/ui'
import { SECTION_MOVED, SETTINGS_GROUPS, SETTINGS_SECTIONS, type SettingsSectionId } from './sections'
import { GeneralSection } from './sections/General'
import { ProfileSection } from './sections/Profile'
import { FeaturesSection } from './sections/Features'
import { SecuritySection } from './sections/Security'
import { TelegramSection } from './sections/Telegram'
import { BackupSection } from './sections/Backup'
import { VoiceSection } from './sections/Voice'
import { KeysSection } from './sections/Keys'
import { McpSection } from './sections/Mcp'
import { PagesSection, ViewsSection, WidgetsSection } from './sections/Extensions'
import { ThemesSection } from './sections/Themes'
import { CommunitySection } from './sections/Community'
import { SystemSection } from './sections/System'
import { TrashSection } from './sections/Trash'
import { TemplatesSection } from './sections/Templates'
import { ImportSection } from './sections/Import'
import { AppearanceSection } from './sections/Appearance'
import { SkillsSection } from './sections/Skills'
import { AlertsSection, FeedSection } from './sections/Notifications'
import { UsageSection } from './sections/Usage'
import { AboutSection } from './sections/About'
import { MemorySection } from './sections/Memory'
import { UpdatesSection } from './sections/Updates'

// The browser section: its own chunk (and texts), loaded when it opens.
const BrowserSection = React.lazy(withGroups(['browser'], () => import('@/features/browser/BrowserSettings').then((m) => ({ default: m.BrowserSettingsSection }))))

// The devices section: its own chunk (and texts), loaded when it opens.
// Local models: its own chunk (and texts).
const DevicesSection = React.lazy(withGroups(['devices'], () => import('@/features/devices/DevicesSettings').then((m) => ({ default: m.DevicesSettingsSection }))))

// The engine section (Claude Code, OpenCode...): its own chunk (and texts), loaded when it opens.
const ProvidersSection = React.lazy(withGroups(['engines'], () => import('@/features/engines/ProvidersSettings').then((m) => ({ default: m.ProvidersSettingsSection }))))
const EngineSection = React.lazy(withGroups(['engines'], () => import('@/features/engines/EnginesSettings').then((m) => ({ default: m.EngineSettingsSection }))))

// The crons section is a whole page (list, history, editor): its own chunk, loaded when it opens.
const CronsSection = React.lazy(() => import('@/pages/crons'))

// Messaging (WhatsApp, Discord, Slack...): its own chunk, loaded when it opens (texts: the settings group).
const MessagingSection = React.lazy(() => import('./sections/Messaging').then((m) => ({ default: m.MessagingSection })))

// Webhooks and Events: one chunk (and texts) for both, loaded when one of them opens.
const loadHooks = withGroups(['webhooks'], () => import('@/features/webhooks/WebhooksSettings'))
const WebhooksSection = React.lazy(() => loadHooks().then((m) => ({ default: m.WebhooksSection })))
const EventsSection = React.lazy(() => loadHooks().then((m) => ({ default: m.EventsSection })))

const COMPONENTS: Record<SettingsSectionId, React.ComponentType> = {
  general: GeneralSection,
  appearance: AppearanceSection,
  skills: SkillsSection,
  profile: ProfileSection,
  features: FeaturesSection,
  alerts: AlertsSection,
  feed: FeedSection,
  usage: UsageSection,
  about: AboutSection,
  memory: MemorySection,
  security: SecuritySection,
  engine: EngineSection,
  providers: ProvidersSection,
  telegram: TelegramSection,
  messaging: MessagingSection,
  voice: VoiceSection,
  backup: BackupSection,
  keys: KeysSection,
  mcp: McpSection,
  widgets: WidgetsSection,
  pages: PagesSection,
  views: ViewsSection,
  themes: ThemesSection,
  community: CommunitySection,
  templates: TemplatesSection,
  import: ImportSection,
  trash: TrashSection,
  system: SystemSection,
  updates: UpdatesSection,
  crons: CronsSection,
  webhooks: WebhooksSection,
  events: EventsSection,
  browser: BrowserSection,
  devices: DevicesSection,
}

/** Lower case, no accents: "Sécurité" is found by "securite". */
const fold = (v: string) => v.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()

/** The sections whose name, description or keywords hold every word of the query (all of them when it is empty). */
function useSectionSearch(query: string) {
  const t = useT()
  return React.useMemo(() => {
    const words = fold(query).split(/\s+/).filter(Boolean)
    if (!words.length) return SETTINGS_SECTIONS
    return SETTINGS_SECTIONS.filter((s) => {
      const hay = fold(`${s.id} ${t(s.label)} ${t(s.description)} ${s.keywords ?? ''}`)
      return words.every((w) => hay.includes(w))
    })
  }, [query, t])
}

/** The search field at the top of the settings: filters the sections, Enter opens the first one, Escape clears. */
function SettingsSearch({ value, onChange, onEnter, className }: { value: string; onChange: (v: string) => void; onEnter: () => void; className?: string }) {
  const t = useT()
  return (
    <div className={cn('relative', className)}>
      <Search aria-hidden className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
      <Input
        type="search"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.nativeEvent.isComposing) return // Enter / Escape confirm a word being composed (IME), nothing else
          if (e.key === 'Enter') { e.preventDefault(); onEnter() }
          else if (e.key === 'Escape' && value) { e.preventDefault(); e.stopPropagation(); onChange('') }
        }}
        placeholder={t('settings.search')}
        aria-label={t('settings.search')}
        data-testid="settings-search"
        autoComplete="off"
        spellCheck={false}
        className="pr-8 pl-8 [&::-webkit-search-cancel-button]:hidden"
      />
      {value && (
        <button type="button" aria-label={t('settings.clearSearch')} onClick={() => onChange('')} className="absolute top-1/2 right-1.5 flex size-6 -translate-y-1/2 items-center justify-center rounded text-muted-foreground hover:text-foreground">
          <X className="size-3.5" />
        </button>
      )}
    </div>
  )
}

export default function SettingsRoute() {
  const { section } = useParams()
  const mobile = useIsMobile()
  if (section) return <SettingsPage section={section} />
  // a phone opens on the list of the sections (26 of them: too many for the tab strip alone), a computer on General
  return mobile ? <SettingsList /> : <Navigate to="/settings/general" replace />
}

/** Phones: /settings is the grouped list of the sections, as in the column of a computer. */
function SettingsList() {
  const t = useT()
  const navigate = useNavigate()
  const [query, setQuery] = React.useState('')
  const found = useSectionSearch(query)
  useDocumentTitle(t('nav.settings'))
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PageHeader title={t('nav.settings')} sensitiveTitle={t('nav.settings')} />
      <nav aria-label={t('nav.settings')} data-testid="settings-list" className="grid gap-5 px-4 py-4">
        <SettingsSearch value={query} onChange={setQuery} onEnter={() => found[0] && navigate(`/settings/${found[0].id}`)} />
        {!found.length && <p className="px-1 text-sm text-muted-foreground">{t('common.noResults')}</p>}
        {SETTINGS_GROUPS.filter((g) => found.some((s) => s.group === g.id)).map((g) => (
          <div key={g.id} className="grid gap-1">
            <div className="px-1 text-xs font-medium tracking-wide text-muted-foreground uppercase">{t(g.label)}</div>
            <ul className="divide-y overflow-hidden rounded-xl border bg-card">
              {found.filter((s) => s.group === g.id).map((s) => (
                <li key={s.id}>
                  <Link to={`/settings/${s.id}`} className="flex min-h-12 items-center gap-3 px-3.5 py-2 text-[15px] outline-none active:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset">
                    <s.icon className="size-[18px] shrink-0 text-muted-foreground" />
                    <span className="min-w-0 flex-1 truncate">{t(s.label)}</span>
                    <ChevronRight aria-hidden className="size-4 shrink-0 text-muted-foreground" />
                  </Link>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </nav>
    </div>
  )
}

function SettingsPage({ section }: { section: string }) {
  const t = useT()
  const navigate = useNavigate()
  const { search, hash: anchor } = useLocation()
  const [query, setQuery] = React.useState('')
  const found = useSectionSearch(query)
  const meta = SETTINGS_SECTIONS.find((s) => s.id === section)
  useDocumentTitle(meta ? `${t(meta.label)} · ${t('nav.settings')}` : t('nav.settings'))
  const tabs = React.useRef<HTMLUListElement>(null)
  const side = React.useRef<HTMLElement>(null)
  const mark = React.useRef<HTMLSpanElement>(null)
  // phones: the next section slides in from the side of its tab (decided once per section change, so a
  // re-render during the animation does not cut it)
  const slide = React.useRef({ section, cls: '' })
  if (slide.current.section !== section) {
    const from = SETTINGS_SECTIONS.findIndex((s) => s.id === slide.current.section)
    const to = SETTINGS_SECTIONS.findIndex((s) => s.id === section)
    slide.current = { section, cls: from < 0 || to < 0 ? '' : to > from ? 'max-md:animate-[mx-slide-x-r_240ms_cubic-bezier(0.22,1,0.36,1)]' : 'max-md:animate-[mx-slide-x-l_240ms_cubic-bezier(0.22,1,0.36,1)]' }
  }
  React.useLayoutEffect(() => {
    // The highlight slides to the active section (measured: group headings sit between the rows).
    const item = side.current?.querySelector<HTMLElement>('[aria-current=page]')
    const m = mark.current
    if (m) {
      const first = m.style.opacity !== '1' // no slide from the top when the page opens
      if (first) m.style.transition = 'none'
      m.style.opacity = item ? '1' : '0'
      if (item) m.style.transform = `translateY(${item.offsetTop}px)`
      if (first) {
        void m.offsetHeight
        m.style.transition = ''
      }
    }
  }, [section, found])
  React.useEffect(() => {
    // Keep the active mobile tab visible (horizontal scroll only, never moves the page).
    const ul = tabs.current
    const el = ul?.querySelector<HTMLElement>('[data-active]')
    if (ul && el) ul.scrollTo({ left: el.offsetLeft - ul.clientWidth / 2 + el.clientWidth / 2, behavior: 'smooth' })
    // Desktop list taller than the window: it scrolls on its own; keep the active section in it (never moves the page).
    const nav = side.current
    const item = nav?.querySelector<HTMLElement>('[aria-current=page]')
    if (nav && item && nav.scrollHeight > nav.clientHeight) {
      // where the item is in the list's scrolled content (offsetTop is relative to the box under the search field)
      const top = item.getBoundingClientRect().top - nav.getBoundingClientRect().top + nav.scrollTop, bottom = top + item.offsetHeight
      if (top < nav.scrollTop) nav.scrollTop = top
      else if (bottom > nav.scrollTop + nav.clientHeight) nav.scrollTop = bottom - nav.clientHeight
    }
  }, [section])
  if (!meta) {
    const moved = Object.hasOwn(SECTION_MOVED, section) ? SECTION_MOVED[section] : undefined   // never constructor, __proto__…
    if (moved) {
      const [where, hash = ''] = moved.split('#')
      const [path, query] = where.split('?')
      return <Navigate to={{ pathname: path, search: query ? `?${query}` : search, hash: hash || anchor }} replace />   // an old link's anchor kept
    }
    return <Navigate to="/settings/general" replace />
  }
  const Cmp = COMPONENTS[meta.id]
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <PageHeader title={t('nav.settings')} sensitiveTitle={t('nav.settings')} />
      {/* Mobile tabs: same order as the column, a thin bar between groups */}
      <nav aria-label={t('nav.settings')} className="sticky top-[calc(var(--header-h)+var(--safe-top))] z-10 -mt-px border-b bg-background md:hidden">
        <ul ref={tabs} className="flex items-center gap-1 overflow-x-auto px-3 py-2 [scrollbar-width:none]">
          {SETTINGS_SECTIONS.map((s, i) => (
            <React.Fragment key={s.id}>
              {i > 0 && SETTINGS_SECTIONS[i - 1].group !== s.group && <li aria-hidden className="mx-1 h-5 w-px shrink-0 bg-border" />}
              <li className="shrink-0">
                <NavLink
                  to={`/settings/${s.id}`}
                  data-active={s.id === section || undefined}
                  className={({ isActive }) =>
                    cn('flex h-9 max-md:h-10 pointer-coarse:h-10 items-center rounded-full px-3.5 text-sm font-medium whitespace-nowrap text-muted-foreground transition-colors duration-200', isActive && 'bg-secondary text-foreground')
                  }
                >
                  {t(s.label)}
                </NavLink>
              </li>
            </React.Fragment>
          ))}
        </ul>
      </nav>
      <div className="mx-auto flex w-full max-w-6xl flex-1 gap-10 px-4 py-6 md:px-6 md:py-8">
        <nav
          ref={side}
          aria-label={t('nav.settings')}
          className="sticky top-[calc(var(--header-h)+2rem)] -m-1 hidden max-h-[calc(100dvh-var(--header-h)-4rem-var(--safe-bottom))] w-54 shrink-0 self-start overflow-y-auto overscroll-contain p-1 [scrollbar-width:thin] md:block"
        >
          <SettingsSearch className="mb-4" value={query} onChange={setQuery} onEnter={() => found[0] && navigate(`/settings/${found[0].id}`)} />
          {!found.length && <p className="px-2.5 text-sm text-muted-foreground">{t('common.noResults')}</p>}
          <div className="relative grid gap-4">
            <span
              ref={mark}
              aria-hidden
              className="pointer-events-none absolute inset-x-0 top-0 h-9 pointer-coarse:h-10 rounded-md bg-accent opacity-0 transition-transform duration-[260ms] ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
            />
            {SETTINGS_GROUPS.filter((g) => found.some((s) => s.group === g.id)).map((g) => (
              <div key={g.id} className="grid gap-0.5">
                <div className="px-2.5 pb-1 text-[11px] font-medium tracking-wide text-muted-foreground/80 uppercase">{t(g.label)}</div>
                <ul className="grid gap-0.5">
                  {found.filter((s) => s.group === g.id).map((s) => (
                    <li key={s.id}>
                      <NavLink
                        to={`/settings/${s.id}`}
                        className={({ isActive }) =>
                          cn(
                            'relative flex h-9 pointer-coarse:h-10 items-center gap-2.5 rounded-md px-2.5 text-sm text-muted-foreground outline-none transition-colors hover:bg-muted hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring',
                            isActive && 'font-medium text-foreground hover:bg-transparent',
                          )
                        }
                      >
                        <s.icon className="size-4" />
                        {t(s.label)}
                      </NavLink>
                    </li>
                  ))}
                </ul>
              </div>
            ))}
          </div>
        </nav>
        <div className={cn('min-w-0 flex-1', slide.current.cls)} key={section}>
          <div className="mx-rise mb-6 grid gap-1">
            <h2 className="text-xl font-semibold tracking-tight">{t(meta.label)}</h2>
            <p className="text-sm text-muted-foreground">{t(meta.description)}</p>
          </div>
          <React.Suspense fallback={null}>
            <Cmp />
          </React.Suspense>
        </div>
      </div>
    </div>
  )
}
