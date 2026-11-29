// Project colors: the "Project colors" card of Settings -> Appearance.
import type { ReactNode } from 'react'
import { Archive, ChevronDown, ChevronRight, Hash, Sparkles } from 'lucide-react'
import { Button, Segmented, Sensitive, Switch } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { useT, type TKey } from '@/i18n'
import { useSetProjectColor, useWorkspace } from '@/lib/queries/workspace'
import { cn } from '@/lib/utils'
import { SettingsCard } from '@/pages/settings/sections/ui'
import { autoColors } from './colors'
import { ColorPickerHost, openColorPicker, Swatch } from './ColorPicker'
import { pcGroup, usePc, type PcPalette, type PcStyle } from './store'

const CLEAN: PcStyle[] = ['A', 'B', 'C', 'D', 'E']
const BOLD: PcStyle[] = ['1', '2', '3', '4']
const Label = ({ children }: { children: ReactNode }) => <div className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{children}</div>

export function ProjectColorsCard() {
  const t = useT()
  const pc = usePc()
  const { data } = useWorkspace()
  const setColor = useSetProjectColor()
  const projects = data?.projects ?? []
  const tiles = (list: PcStyle[]) => (
    <div className="grid grid-cols-[repeat(auto-fill,minmax(7.5rem,1fr))] gap-2">
      {list.map((s) => (
        <button
          key={s}
          type="button"
          aria-pressed={pc.style === s}
          onClick={() => pc.set({ style: s })}
          className={cn('grid gap-2 rounded-lg border p-2 text-left text-[12.5px] transition', pc.style === s ? 'border-primary bg-primary/10 font-medium text-foreground' : 'text-muted-foreground hover:bg-accent hover:text-foreground')}
        >
          <span className="pc-tile" data-s={s} aria-hidden>
            <i />
            <i />
            <i />
            <i />
            <i />
          </span>
          {t(`pcolor.style.${s}` as TKey)}
        </button>
      ))}
    </div>
  )
  // one project after the other: each answer is the state of that project's .maxxing.json
  const colorAll = async (colors: string[]) => {
    for (let i = 0; i < projects.length; i++) {
      const color = colors[i] ?? ''
      if ((projects[i].color || '') !== color) await setColor.mutateAsync({ project: projects[i].name, color })
    }
  }
  return (
    <SettingsCard
      title={t('pcolor.card.title')}
      description={t('pcolor.card.desc')}
      actions={<Switch checked={pc.enabled} onCheckedChange={(enabled) => pc.set({ enabled })} aria-label={t('pcolor.card.title')} />}
    >
      <ColorPickerHost />
      <div className={cn('grid gap-6 lg:grid-cols-[minmax(0,1fr)_17rem]', !pc.enabled && 'pointer-events-none opacity-50')} inert={!pc.enabled || undefined} data-testid="project-colors">
        <div className="divide-y">
          <div className="grid gap-3 pb-4">
            <div className="grid gap-0.5">
              <span className="text-sm font-medium">{t('pcolor.style')}</span>
              <p className="text-[13px] text-muted-foreground">{t('pcolor.styleDesc')}</p>
            </div>
            <Label>{t('pcolor.clean')}</Label>
            {tiles(CLEAN)}
            <Label>{t('pcolor.bold')}</Label>
            {tiles(BOLD)}
          </div>
          <SettingRow label={t('pcolor.palette')} description={t('pcolor.paletteDesc')}>
            <Segmented<PcPalette>
              value={pc.palette}
              onChange={(palette) => pc.set({ palette })}
              aria-label={t('pcolor.palette')}
              options={[
                { value: 'large', label: t('pcolor.large') },
                { value: 'custom', label: t('pcolor.compact') },
              ]}
            />
          </SettingRow>
          <SettingRow label={t('pcolor.intensity')} description={t('pcolor.intensityDesc')}>
            <div className="grid w-56 gap-1.5">
              <input type="range" min={0.4} max={1.6} step={0.05} value={pc.intensity} onChange={(e) => pc.set({ intensity: +e.target.value })} aria-label={t('pcolor.intensity')} className="w-full accent-[var(--primary)]" />
              <div className="flex justify-between text-[11px] text-muted-foreground">
                <span>{t('pcolor.softer')}</span>
                <span>{t('pcolor.brighter')}</span>
              </div>
            </div>
          </SettingRow>
          <SettingRow label={t('pcolor.favs')} description={t('pcolor.favsDesc')}>
            <Switch checked={pc.favorites} onCheckedChange={(favorites) => pc.set({ favorites })} aria-label={t('pcolor.favs')} />
          </SettingRow>
          <SettingRow label={t('pcolor.arch')} description={t('pcolor.archDesc')}>
            <Switch checked={pc.paleArchives} onCheckedChange={(paleArchives) => pc.set({ paleArchives })} aria-label={t('pcolor.arch')} />
          </SettingRow>
          <div className="grid gap-3 pt-4">
            <div className="grid gap-0.5">
              <span className="text-sm font-medium">{t('pcolor.each')}</span>
              <p className="text-[13px] text-muted-foreground">{t('pcolor.eachDesc')}</p>
            </div>
            <div className="grid grid-cols-2 gap-2 max-sm:grid-cols-1">
              {projects.map((p) => (
                <button key={p.name} type="button" onClick={() => openColorPicker(p.name)} className="flex min-w-0 items-center gap-2.5 rounded-lg border px-3 py-2 text-left text-[13px] hover:bg-accent">
                  {p.emoji && <span aria-hidden>{p.emoji}</span>}
                  <span className="truncate">
                    <Sensitive>{p.name}</Sensitive>
                  </span>
                  <span className="ml-auto shrink-0">{p.color ? <Swatch color={p.color} size={24} /> : <span className="block size-6 rounded-full border border-dashed border-muted-foreground/60" />}</span>
                </button>
              ))}
            </div>
            <div className="flex flex-wrap gap-2">
              <Button variant="outline" size="sm" disabled={setColor.isPending || !projects.length} onClick={() => void colorAll(autoColors(projects.length))}>
                <Sparkles /> {t('pcolor.auto')}
              </Button>
              <Button variant="outline" size="sm" disabled={setColor.isPending || !projects.some((p) => p.color)} onClick={() => void colorAll([])}>
                {t('pcolor.clear')}
              </Button>
            </div>
          </div>
        </div>
        <Preview />
      </div>
    </SettingsCard>
  )
}

/** A small sidebar drawn with the attributes of the real one, so the live CSS (style, intensity, theme) applies to it. */
function Preview() {
  const t = useT()
  const row = 'flex h-8 items-center gap-1.5 rounded-md text-[13px]'
  const Chevron = ({ open }: { open?: boolean }) => (open ? <ChevronDown className="size-3 text-muted-foreground" /> : <ChevronRight className="size-3 text-muted-foreground" />)
  const Project = ({ name, open }: { name: string; open?: boolean }) => (
    <div data-pc-lvl="p" className={cn(row, 'pl-1.5 font-semibold')}>
      <Chevron open={open} /> {name}
    </div>
  )
  const Topic = ({ name, open }: { name: string; open?: boolean }) => (
    <div data-pc-lvl="t" className={cn(row, 'pl-4')}>
      <Chevron open={open} />
      <Hash className="lucide-hash size-3.5 shrink-0 text-muted-foreground" />
      {name}
    </div>
  )
  const Session = ({ title, hours, selected }: { title: string; hours: number; selected?: boolean }) => (
    <div data-pc-lvl="s" aria-selected={selected} className={cn('flex h-9 flex-col justify-center rounded-md pl-8 leading-tight', selected && 'bg-accent')}>
      <span className="truncate text-[13px]">{title}</span>
      <span className="text-[11px] text-muted-foreground">{t('pcolor.preview.ago', { count: hours })}</span>
    </div>
  )
  return (
    <div className="h-fit rounded-xl border bg-list p-2.5 max-lg:hidden" aria-hidden>
      <div className="px-1.5 pb-2 text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{t('pcolor.preview')}</div>
      <div className="grid gap-1">
        <div {...pcGroup('150/0.16')}>
          <Project name="acme" open />
          <Topic name="blog" open />
          <Session title={t('pcolor.preview.s1')} hours={2} selected />
          <Session title={t('pcolor.preview.s2')} hours={10} />
          <div data-pc-lvl="a" className="ml-6 flex h-7 items-center gap-1.5 rounded-md px-2 text-xs text-muted-foreground">
            <Archive className="size-3.5" /> {t('pcolor.preview.archived', { count: 12 })}
          </div>
          <Topic name="website" />
        </div>
        <div {...pcGroup('25/0.16')}>
          <Project name="shop" />
        </div>
        <Project name="notes" />
        <div {...pcGroup('250/0.16')}>
          <Project name="ops" open />
          <Topic name="server" />
        </div>
      </div>
    </div>
  )
}
