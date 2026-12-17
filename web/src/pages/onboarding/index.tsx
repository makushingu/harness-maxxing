// /welcome — first-run wizard. Resumable: the current step lives in ?step= and localStorage.
// Every step reuses the components of Settings (src/features/*).
import * as React from 'react'
import { ENGINE_UI } from '@/engines'
import { store as lsStore } from '@/lib/utils'
import { useNavigate, useSearchParams } from 'react-router'
import { ArrowLeft, ArrowRight, BookOpen, Check, ChevronDown, Clock, FolderOpen, ListChecks, MessagesSquare, Send, ToggleRight, type LucideIcon } from 'lucide-react'
import { useActiveEngine, useClaudeStatus, useCompleteOnboarding, useMessaging, useOnboarding, useProfile, useRegister, useSaveProfile, useSaveRegister, useSaveSettings, useSettings, qk } from '@/lib/queries'
import { useQueryClient } from '@tanstack/react-query'
import { browserTimezone } from '@/lib/timezones'
import { useUI } from '@/stores/ui'
import { cn } from '@/lib/utils'
import { useT, type TKey } from '@/i18n'
import type { Language, OnboardingState } from '@/lib/types'
import { Badge, Button, Input, Label, Sensitive, Skeleton, Switch, toast } from '@/components/ui'
import { useBootReady } from '@/lib/bootLoader'
import { LogoMark } from '@/components/shell/Logo'
import { useDocumentTitle } from '@/components/shell/Page'
import { RegionFields } from '@/features/general/RegionFields'
import { ClaudeConnect } from '@/features/claude/ClaudeConnect'
import { ClaudeDefaults } from '@/features/claude/ClaudeDefaults'
import { ActiveEngineSetup, EngineSettingsSection } from '@/features/engines/EnginesSettings'
import { ProvidersSettingsSection } from '@/features/engines/ProvidersSettings'
import { CreateProjectTopic } from '@/features/workspace/CreateProjectTopic'
import { TelegramSetup } from '@/features/telegram/TelegramSetup'
import { BackupSetup, BackupWhy } from '@/features/backup/BackupSetup'
import { Callout, SettingRow } from '@/features/common'
import { VoiceQuickSetup } from '@/features/voice/VoiceSetup'
import { ImportWizard } from '@/features/import/ImportWizard'
import { PackChooser } from '@/features/packs/PackPicker'
import { FeaturePages } from '@/features/settings/FeaturePages'
import { usePermission } from '@/pages/settings/sections/Notifications'
import { RegisterFields, validEmail, type RegisterValues } from '@/features/profile/Register'

type StepId = 'language' | 'profile' | 'claude' | 'import' | 'workspace' | 'features' | 'telegram' | 'backup' | 'done'
const STEPS: { id: StepId; label: TKey; optional?: boolean }[] = [
  { id: 'language', label: 'onb.step.language' },
  { id: 'profile', label: 'onb.step.profile', optional: true },
  { id: 'claude', label: 'onb.step.claude' },
  { id: 'import', label: 'onb.step.import', optional: true },
  { id: 'workspace', label: 'onb.step.workspace' },
  { id: 'features', label: 'onb.step.features', optional: true },
  { id: 'telegram', label: 'onb.step.telegram', optional: true },
  { id: 'backup', label: 'onb.step.backup', optional: true },
  { id: 'done', label: 'onb.step.done' },
]
const LS_KEY = 'mx-onboarding-step'
/** Set once the language step saved a time zone: a UTC chosen there is a choice, not the default to guess over. */
const LS_TZ = 'mx-onboarding-tz'

function stepDone(id: StepId, o: OnboardingState | undefined): boolean {
  if (!o) return false
  if (id === 'language') return true
  if (id === 'done') return o.completed
  return !!o.steps[id as keyof OnboardingState['steps']]
}

export default function OnboardingPage() {
  const t = useT()
  useBootReady()
  useDocumentTitle(t('onb.title'))
  const [params, setParams] = useSearchParams()
  const { data: onboarding } = useOnboarding()
  const fromUrl = params.get('step') as StepId | null
  const stored = lsStore.get(LS_KEY) as StepId | null
  const current: StepId = STEPS.some((s) => s.id === fromUrl) ? fromUrl! : STEPS.some((s) => s.id === stored) ? stored! : 'language'
  const idx = STEPS.findIndex((s) => s.id === current)
  const top = React.useRef<HTMLDivElement>(null)
  // The page scrolls inside this box, not the document: on a touch screen html and body never scroll (globals.css)
  const scroller = React.useRef<HTMLDivElement>(null)

  const go = React.useCallback(
    (id: StepId) => {
      lsStore.set(LS_KEY, id)
      setParams({ step: id })
      top.current?.focus({ preventScroll: true })
      scroller.current?.scrollTo({ top: 0 })
    },
    [setParams],
  )
  const next = () => go(STEPS[Math.min(idx + 1, STEPS.length - 1)].id)
  const back = () => go(STEPS[Math.max(idx - 1, 0)].id)

  return (
    <div ref={scroller} className="h-dvh overflow-y-auto overscroll-contain bg-background pt-[var(--safe-top)] pb-[var(--safe-bottom)]">
      <div aria-hidden className="pointer-events-none fixed inset-x-0 top-0 h-80 bg-[radial-gradient(50rem_20rem_at_30%_-20%,color-mix(in_oklch,var(--primary)_12%,transparent),transparent_70%)]" />
      <div className="relative mx-auto grid max-w-5xl gap-8 px-4 py-6 md:grid-cols-[220px_1fr] md:gap-12 md:px-8 md:py-12">
        {/* Stepper */}
        <aside className="md:sticky md:top-12 md:self-start">
          <div className="mb-6 flex items-center gap-2.5 md:mb-10">
            <LogoMark boot />
            <span className="text-[15px] font-semibold tracking-tight">Harness Maxxing</span>
          </div>
          {/* Mobile: compact progress */}
          <div className="md:hidden">
            <div className="mb-2 flex items-center justify-between text-[13px]">
              <span className="font-medium">{t(STEPS[idx].label)}</span>
              <span className="text-muted-foreground tabular-nums">{t('onb.stepOf', { n: idx + 1, total: STEPS.length })}</span>
            </div>
            <div className="grid gap-1" style={{ gridTemplateColumns: `repeat(${STEPS.length}, minmax(0, 1fr))` }}>
              {STEPS.map((s, i) => (
                <span key={s.id} className={cn('h-1 rounded-full', i <= idx ? 'bg-primary' : 'bg-muted')} />
              ))}
            </div>
          </div>
          {/* Desktop: vertical stepper */}
          <nav aria-label={t('onb.progress')} className="max-md:hidden">
            <ol className="grid gap-1">
              {STEPS.map((s, i) => {
                const done = s.id === 'language' ? idx > 0 : s.id !== 'done' && stepDone(s.id, onboarding)
                const active = i === idx
                return (
                  <li key={s.id}>
                    <button
                      type="button"
                      onClick={() => go(s.id)}
                      aria-current={active ? 'step' : undefined}
                      className={cn(
                        'group flex w-full items-center gap-3 rounded-md px-2 py-2 text-left text-sm outline-none transition-colors hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring',
                        active ? 'font-medium text-foreground' : 'text-muted-foreground',
                      )}
                    >
                      <span
                        className={cn(
                          'flex size-6 shrink-0 items-center justify-center rounded-full border text-xs font-semibold tabular-nums transition-colors',
                          active && 'border-primary bg-primary text-primary-foreground',
                          done && !active && 'border-success/40 bg-success/15 text-success',
                        )}
                      >
                        {done && !active ? <Check className="size-3.5" strokeWidth={3} /> : i + 1}
                      </span>
                      <span className="flex-1">{t(s.label)}</span>
                      {s.optional && <span className="text-[11px] text-muted-foreground">{t('onb.optional')}</span>}
                    </button>
                  </li>
                )
              })}
            </ol>
          </nav>
        </aside>

        {/* Step content */}
        <main ref={top} tabIndex={-1} className="min-w-0 outline-none" key={current}>
          <div className="animate-in">
            {current === 'language' && <LanguageStep onNext={next} />}
            {current === 'profile' && <ProfileStep onNext={next} onBack={back} />}
            {current === 'claude' && <ClaudeStep onNext={next} onBack={back} />}
            {current === 'import' && <ImportStep onNext={next} onBack={back} />}
            {current === 'workspace' && <WorkspaceStep onNext={next} onBack={back} />}
            {current === 'features' && <FeaturesStep onNext={next} onBack={back} />}
            {current === 'telegram' && <TelegramStep onNext={next} onBack={back} done={stepDone('telegram', onboarding)} />}
            {current === 'backup' && <BackupStep onNext={next} onBack={back} done={stepDone('backup', onboarding)} />}
            {current === 'done' && <DoneStep onBack={back} onboarding={onboarding} />}
          </div>
        </main>
      </div>
    </div>
  )
}

function StepHeader({ step, title, description }: { step: StepId; title: string; description?: React.ReactNode }) {
  const t = useT()
  const s = STEPS.find((x) => x.id === step)!
  return (
    <div className="mb-8 grid gap-2">
      <div className="flex items-center gap-2 text-[13px] text-muted-foreground max-md:hidden">
        {t('onb.stepOf', { n: STEPS.indexOf(s) + 1, total: STEPS.length })}
        {s.optional && <Badge variant="muted">{t('onb.optional')}</Badge>}
      </div>
      <h1 className="text-2xl font-semibold tracking-tight text-balance md:text-[28px]">{title}</h1>
      {description && <p className="max-w-2xl text-[15px] text-muted-foreground">{description}</p>}
    </div>
  )
}

function StepFooter({ onBack, onNext, nextLabel, nextDisabled, loading, onSkip, skipLabel, busy }: { onBack?: () => void; onNext?: () => void; nextLabel?: string; nextDisabled?: boolean; loading?: boolean; onSkip?: () => void; skipLabel?: string; busy?: boolean }) {
  const t = useT()
  return (
    <div className="mt-10 flex flex-col-reverse gap-3 border-t pt-6 sm:flex-row sm:items-center">
      {onBack && (
        <Button variant="ghost" onClick={onBack} disabled={busy}>
          <ArrowLeft /> {t('common.back')}
        </Button>
      )}
      <div className="flex-1" />
      {onSkip && (
        <Button variant="outline" onClick={onSkip} disabled={busy}>
          {skipLabel || t('onb.skip')}
        </Button>
      )}
      {onNext && (
        <Button onClick={onNext} disabled={nextDisabled} loading={loading}>
          {nextLabel || t('common.continue')} <ArrowRight />
        </Button>
      )}
    </div>
  )
}

/** A step whose data could not be read (the server did not answer): say it, and try again. */
function StepLoadError({ onRetry }: { onRetry: () => void }) {
  const t = useT()
  return (
    <Callout
      tone="error"
      title={t('onb.loadFailed')}
      action={
        <Button size="sm" variant="outline" onClick={onRetry}>
          {t('common.retry')}
        </Button>
      }
    >
      {t('onb.loadFailedDesc')}
    </Callout>
  )
}

function LanguageStep({ onNext }: { onNext: () => void }) {
  const t = useT()
  const { data: settings, isError, refetch } = useSettings()
  const save = useSaveSettings()
  const language = useUI((s) => s.language)
  const setLanguage = useUI((s) => s.setLanguage)
  const [tz, setTz] = React.useState<string | null>(null)
  React.useEffect(() => {
    if (settings && tz === null) setTz(!settings.timezone || (settings.timezone === 'UTC' && !lsStore.get(LS_TZ)) ? browserTimezone() : settings.timezone)
  }, [settings, tz])
  return (
    <>
      <StepHeader step="language" title={t('onb.language.title')} description={t('onb.language.desc')} />
      {tz === null && isError ? (
        <StepLoadError onRetry={() => void refetch()} />
      ) : tz === null ? (
        <div className="grid gap-5">
          <Skeleton className="h-16 w-64" />
          <Skeleton className="h-16" />
        </div>
      ) : (
        <div className="max-w-lg">
          <RegionFields language={language} timezone={tz} onLanguage={(l: Language) => setLanguage(l)} onTimezone={setTz} />
        </div>
      )}
      <StepFooter
        loading={save.isPending}
        nextDisabled={tz === null}
        onNext={() =>
          save.mutate(
            { language, timezone: tz || 'UTC' },
            {
              onSuccess: () => {
                lsStore.set(LS_TZ, '1')
                onNext()
              },
            },
          )
        }
      />
    </>
  )
}

function ProfileStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const t = useT()
  const profileQ = useProfile()
  const regQ = useRegister()
  const profile = profileQ.data
  const reg = regQ.data
  const saveProfile = useSaveProfile()
  const saveRegister = useSaveRegister()
  const [name, setName] = React.useState<string | null>(null)
  const [v, setV] = React.useState<RegisterValues | null>(null)
  React.useEffect(() => {
    if (profile && name === null) setName(profile.name)
  }, [profile, name])
  React.useEffect(() => {
    // the email only: the anonymous counter (on by default) is in Settings -> Profile
    if (reg && v === null) setV({ email: reg.email, news: reg.news, count: reg.count })
  }, [reg, v])
  const ready = profile && reg && name !== null && v !== null
  const failed = !ready && (profileQ.isError || regQ.isError)
  // Back (or the stepper) while the saves run: this step is gone, the page stays where the user went
  const alive = React.useRef(true)
  React.useEffect(() => {
    alive.current = true
    return () => {
      alive.current = false
    }
  }, [])
  const go = async () => {
    if (!ready) return
    try {
      if (name.trim() !== profile.name) await saveProfile.mutateAsync({ ...profile, name: name.trim().slice(0, 32) })
      await saveRegister.mutateAsync({ email: v.email.trim(), news: v.news, asked: true })
    } catch {
      return // the error is shown by the save itself
    }
    if (alive.current) onNext()
  }
  return (
    <>
      <StepHeader step="profile" title={t('onb.profile.title')} description={t('onb.profile.desc')} />
      {failed ? (
        <StepLoadError
          onRetry={() => {
            if (profileQ.isError) void profileQ.refetch()
            if (regQ.isError) void regQ.refetch()
          }}
        />
      ) : !ready ? (
        <div className="grid gap-5">
          <Skeleton className="h-16 w-64" />
          <Skeleton className="h-28" />
        </div>
      ) : (
        <div className="grid max-w-lg gap-5">
          <div className="grid gap-1.5">
            <Label htmlFor="onb-pseudo">{t('profile.name')}</Label>
            <Input id="onb-pseudo" value={name} maxLength={32} placeholder={t('profile.namePlaceholder')} onChange={(e) => setName(e.target.value)} className="max-w-sm" />
            <p className="text-xs text-muted-foreground">{t('onb.profile.pseudoDesc')}</p>
          </div>
          <RegisterFields v={v} onChange={setV} counter={false} />
          <p className="text-xs text-muted-foreground">{t(reg.count && !reg.count_blocked ? 'onb.profile.counterOn' : 'register.privacy')}</p>
        </div>
      )}
      <StepFooter onBack={onBack} onNext={go} onSkip={failed ? onNext : undefined} loading={saveProfile.isPending || saveRegister.isPending} nextDisabled={!ready || !validEmail(v.email)} />
    </>
  )
}

function ClaudeStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const t = useT()
  const { data: s } = useClaudeStatus()
  const { id, caps } = useActiveEngine()
  // the engine is chosen here too, not only in the installer: the tiles of Settings -> Engine (look at an engine,
  // install it, connect it, switch), folded until asked for; after a switch this step is that engine's
  const [other, setOther] = React.useState(false)
  const others = (
    <section className="grid gap-4 border-t pt-6" data-testid="onb-other-engine">
      <button type="button" className="flex items-start gap-3 text-left" aria-expanded={other} data-testid="onb-other-engine-toggle" onClick={() => setOther((v) => !v)}>
        <span className="grid flex-1 gap-1">
          <span className="text-[15px] font-semibold">{t('onb.engine.other')}</span>
          <span className="text-sm text-muted-foreground">{t('onb.engine.otherDesc')}</span>
        </span>
        <ChevronDown className={cn('mt-1 size-4 shrink-0 text-muted-foreground transition-transform', other && 'rotate-180')} />
      </button>
      {other && (
        <div className="grid gap-6">
          <EngineSettingsSection />
          {/* the subscriptions and keys of every engine: a key is pasted here, no detour by Settings -> Keys */}
          <ProvidersSettingsSection />
        </div>
      )}
    </section>
  )
  if (!ENGINE_UI[id]?.ownOnboarding) {            // an engine without a step of its own: the generic one connects it
    const ready = !!caps?.ready
    return (
      <>
        <StepHeader step="claude" title={t('onb.engine.title', { engine: caps?.label || id })} description={t('onb.engine.desc')} />
        <div className="grid gap-10">
          {!other && <ActiveEngineSetup />}
          {others}
        </div>
        <StepFooter onBack={onBack} onNext={onNext} onSkip={ready ? undefined : onNext} skipLabel={t('onb.claude.later')} nextDisabled={!ready} />
      </>
    )
  }
  const ok = !!s?.auth.ok
  return (
    <>
      <StepHeader step="claude" title={t('onb.claude.title')} description={t('onb.claude.desc')} />
      <div className="grid gap-10">
        <ClaudeConnect />
        {others}
        <section className={cn('grid gap-4 transition-opacity', !ok && 'pointer-events-none opacity-50')} aria-disabled={!ok}>
          <div className="grid gap-1">
            <h2 className="text-[15px] font-semibold">{t('onb.claude.defaults')}</h2>
            <p className="text-sm text-muted-foreground">{t('onb.claude.defaultsDesc')}</p>
          </div>
          <ClaudeDefaults />
        </section>
      </div>
      <StepFooter onBack={onBack} onNext={onNext} onSkip={ok ? undefined : onNext} skipLabel={t('onb.claude.later')} nextDisabled={!ok} />
    </>
  )
}

function WorkspaceStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const t = useT()
  const [own, setOwn] = React.useState(false)
  const [created, setCreated] = React.useState<string | null>(null)
  return (
    <>
      <StepHeader step="workspace" title={t('onb.workspace.title')} description={t('onb.workspace.desc')} />
      <div className="grid gap-6">
        <PackChooser
          onDone={onNext}
          footer={(next, busy, waiting) => (
            <>
              <div className="grid gap-3">
                {created ? (
                  <Callout tone="success" title={t('onb.workspace.created')}>
                    <span className="font-mono">
                      <Sensitive>{created}</Sensitive>
                    </span>
                  </Callout>
                ) : own ? (
                  <div className="max-w-lg">
                    <CreateProjectTopic onCreated={(tp) => setCreated(tp.path)} />
                  </div>
                ) : (
                  <button type="button" className="w-fit text-sm font-medium text-primary hover:underline pointer-coarse:min-h-10 pointer-coarse:px-2" onClick={() => setOwn(true)}>
                    {t('onb.workspace.own')}
                  </button>
                )}
              </div>
              <StepFooter onBack={onBack} onNext={next} loading={busy} busy={busy} nextDisabled={waiting} />
            </>
          )}
        />
      </div>
    </>
  )
}

function ImportStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const t = useT()
  const [done, setDone] = React.useState(false)
  const [busy, setBusy] = React.useState(false)
  return (
    <>
      <StepHeader step="import" title={t('onb.import.title')} description={t('onb.import.desc')} />
      <ImportWizard compact autoFinish onApplied={() => setDone(true)} onBusy={setBusy} onDone={onNext} />
      <StepFooter busy={busy} onBack={onBack} onNext={done ? onNext : undefined} onSkip={done ? undefined : onNext} skipLabel={done ? undefined : t('onb.import.skip')} />
    </>
  )
}

/** 2.0.0a132: the optional pages, switched on here at once (each switch saves; nothing blocks the next step). */
function FeaturesStep({ onNext, onBack }: { onNext: () => void; onBack: () => void }) {
  const t = useT()
  return (
    <>
      <StepHeader step="features" title={t('onb.features.title')} description={t('onb.features.desc')} />
      <div className="rounded-xl border p-4">
        <FeaturePages compact />
      </div>
      <StepFooter onBack={onBack} onNext={onNext} />
    </>
  )
}

// The generic setup of the other messaging apps: its own chunk, loaded when one of them is picked.
const AppSetupLazy = React.lazy(() => import('@/features/messaging/AppSetup').then((m) => ({ default: m.AppSetup })))

/** Telegram (recommended) or one of the other messaging apps: any app linked marks the step done (server). */
function TelegramStep({ onNext, onBack, done }: { onNext: () => void; onBack: () => void; done: boolean }) {
  const t = useT()
  const [pick, setPick] = React.useState('telegram')
  const { data } = useMessaging()
  const apps = data?.apps ?? []
  const app = apps.find((a) => a.id === pick)
  // the welcome page has no bus: an app linked (seen by the list's poll) marks the step done here
  const qc = useQueryClient()
  const linked = apps.filter((a) => a.linked).length
  React.useEffect(() => {
    if (linked) void qc.invalidateQueries({ queryKey: qk.onboarding })
  }, [linked, qc])
  const chip = (id: string, label: React.ReactNode, on: boolean) => (
    <button
      key={id}
      type="button"
      aria-pressed={pick === id}
      onClick={() => setPick(id)}
      className={cn(
        'inline-flex items-center gap-1.5 rounded-full border px-3 py-1.5 text-sm transition-colors pointer-coarse:min-h-10',
        pick === id ? 'border-primary bg-primary text-primary-foreground' : 'hover:bg-accent',
      )}
    >
      {label}
      {on && <Check className="size-3.5" strokeWidth={3} />}
    </button>
  )
  return (
    <>
      <StepHeader step="telegram" title={t('onb.telegram.title')} description={t('onb.telegram.desc')} />
      <div className="mb-6 grid gap-2">
        <span className="text-[13px] text-muted-foreground">{t('msg.onbPick')}</span>
        <div className="flex flex-wrap gap-2" role="group" aria-label={t('msg.onbPick')}>
          {chip('telegram', <>Telegram <span className={cn('text-xs', pick === 'telegram' ? 'opacity-80' : 'text-muted-foreground')}>{t('msg.recommended')}</span></>, false)}
          {apps.map((a) => chip(a.id, a.name, a.linked))}
        </div>
      </div>
      {pick === 'telegram' ? (
        <TelegramSetup />
      ) : app ? (
        <React.Suspense fallback={<Skeleton className="h-64 rounded-xl" />}>
          <div className="rounded-xl border p-4 sm:p-5">
            <h3 className="mb-4 text-[15px] font-semibold tracking-tight">{app.name}</h3>
            <AppSetupLazy key={app.id} app={app} />
          </div>
        </React.Suspense>
      ) : (
        <Skeleton className="h-64 rounded-xl" />
      )}
      <div className="mt-6">
        <VoiceQuickSetup />
      </div>
      <StepFooter onBack={onBack} onNext={done ? onNext : undefined} onSkip={done ? undefined : onNext} />
    </>
  )
}

function BackupStep({ onNext, onBack, done }: { onNext: () => void; onBack: () => void; done: boolean }) {
  const t = useT()
  return (
    <>
      <StepHeader step="backup" title={t('onb.backup.title')} description={t('onb.backup.desc')} />
      <div className="grid gap-6">
        <BackupWhy />
        <BackupSetup />
      </div>
      <StepFooter onBack={onBack} onNext={done ? onNext : undefined} onSkip={done ? undefined : onNext} />
    </>
  )
}

const TOUR: { icon: LucideIcon; title: TKey; desc: TKey }[] = [
  { icon: MessagesSquare, title: 'nav.sessions', desc: 'onb.tour.sessions' },
  { icon: FolderOpen, title: 'nav.files', desc: 'onb.tour.files' },
  { icon: ListChecks, title: 'nav.tasks', desc: 'onb.tour.tasks' },
  { icon: Clock, title: 'nav.crons', desc: 'onb.tour.crons' },
  { icon: Send, title: 'settings.telegram', desc: 'onb.tour.telegram' },
  { icon: BookOpen, title: 'nav.docs', desc: 'onb.tour.docs' },
]
/** In place of the Tasks card while Tasks is off (new installs): the optional pages, Tasks among them. */
const FEATURES_CARD = { icon: ToggleRight, title: 'settings.features', desc: 'onb.tour.features' } as const

function DoneStep({ onBack, onboarding }: { onBack: () => void; onboarding: OnboardingState | undefined }) {
  const t = useT()
  const navigate = useNavigate()
  const complete = useCompleteOnboarding()
  const { data: settings } = useSettings()
  const tour = TOUR.map((c) => (c.title === 'nav.tasks' && settings && !settings.tasks_page ? FEATURES_CARD : c))
  const ui = useUI()
  const [perm, ask] = usePermission()
  const toggleDone = async (on: boolean) => {
    ui.setNotify({ notifyDone: on })
    if (on && perm !== 'granted' && (await ask()) === 'denied') toast.error(t('notify.blocked'), t('notify.blockedDesc'))
  }
  // another engine than Claude: its own connection, not Claude's
  const { id: engine, caps } = useActiveEngine()
  const ownEngine = !ENGINE_UI[engine]?.ownOnboarding
  const rows: { label: TKey; text?: string; ok: boolean; optional?: boolean }[] = [
    { label: 'onb.summary.password', ok: !!onboarding?.steps.password },
    ownEngine
      ? { label: 'onb.summary.engine', text: t('onb.summary.engine', { engine: caps?.label || engine }), ok: !!caps?.ready }
      : { label: 'onb.summary.claude', ok: !!onboarding?.steps.claude },
    { label: 'onb.summary.workspace', ok: !!onboarding?.steps.workspace },
    { label: 'onb.summary.telegram', ok: !!onboarding?.steps.telegram, optional: true },
    { label: 'onb.summary.backup', ok: !!onboarding?.steps.backup, optional: true },
  ]
  return (
    <>
      <StepHeader step="done" title={t('onb.done.title')} description={t('onb.done.desc')} />
      <div className="grid gap-8">
        <ul className="grid gap-2 rounded-xl border p-4 sm:grid-cols-2">
          {rows.map((r) => (
            <li key={r.label} className="flex items-center gap-2.5 text-sm">
              <span className={cn('flex size-5 items-center justify-center rounded-full', r.ok ? 'bg-success/15 text-success' : 'bg-muted text-muted-foreground')}>
                {r.ok ? <Check className="size-3.5" strokeWidth={3} /> : <span className="size-1.5 rounded-full bg-current" />}
              </span>
              <span className={cn(!r.ok && 'text-muted-foreground')}>{r.text ?? t(r.label)}</span>
              {!r.ok && <span className="text-xs text-muted-foreground">{r.optional ? t('onb.summary.skipped') : t('onb.summary.todo')}</span>}
            </li>
          ))}
        </ul>
        <div className="rounded-xl border p-4">
          <SettingRow label={t('onb.done.notify')} description={t('onb.done.notifyDesc')} htmlFor="onb-notify">
            <Switch id="onb-notify" checked={ui.notifyDone} onCheckedChange={toggleDone} />
          </SettingRow>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {tour.map((c) => (
            <div key={c.title} className="rounded-xl border bg-card p-4">
              <c.icon className="mb-3 size-5 text-primary" strokeWidth={1.8} />
              <div className="text-sm font-medium">{t(c.title)}</div>
              <p className="mt-1 text-[13px] text-muted-foreground">{t(c.desc)}</p>
            </div>
          ))}
        </div>
      </div>
      <StepFooter
        onBack={onBack}
        loading={complete.isPending}
        nextLabel={t('onb.done.finish')}
        onNext={() =>
          complete.mutate(undefined, {
            onSuccess: () => {
              lsStore.remove(LS_KEY)
              navigate('/sessions', { replace: true })
            },
          })
        }
      />
    </>
  )
}
