// Project colors: the "Color…" dialog of a project (its menu in the sessions sidebar, Settings -> Appearance).
import * as React from 'react'
import { create } from 'zustand'
import { Dices } from 'lucide-react'
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, useMask } from '@/components/ui'
import { useT } from '@/i18n'
import { useSetProjectColor, useWorkspace } from '@/lib/queries/workspace'
import { cn } from '@/lib/utils'
import { COMPACT, format, LARGE, parse, randomColor } from './colors'
import { pcVars, usePc } from './store'

const usePicker = create<{ project: string | null }>(() => ({ project: null }))
export const openColorPicker = (project: string) => usePicker.setState({ project })

/** A color drawn as its three shades (project, topic, sessions); a button when `onClick` is given. */
export function Swatch({ color, selected, size = 30, onClick }: { color: string; selected?: boolean; size?: number; onClick?: () => void }) {
  const t = useT()
  const body = (
    <span className="pc-swatch rounded-full" style={{ ...pcVars(color), width: size, height: size }}>
      <span />
      <span />
      <span />
    </span>
  )
  if (!onClick) return body
  const c = parse(color)
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={c ? t('pcolor.swatch', { hue: c.h, chroma: c.c }) : color}
      aria-pressed={!!selected}
      className={cn('rounded-full p-0.5 ring-offset-2 ring-offset-background outline-none transition focus-visible:ring-2 focus-visible:ring-ring', selected && 'ring-2 ring-foreground/70')}
    >
      {body}
    </button>
  )
}

/** One dialog for the whole app: the first host mounted renders it (the sessions tree, the settings card). */
const hosts: symbol[] = []
export function ColorPickerHost() {
  const [me] = React.useState(() => Symbol('pcolor-host'))
  const [, force] = React.useReducer((n: number) => n + 1, 0)
  React.useEffect(() => {
    hosts.push(me)
    force()
    return () => {
      hosts.splice(hosts.indexOf(me), 1)
    }
  }, [me])
  const project = usePicker((s) => s.project)
  if (!project || hosts[0] !== me) return null
  return <ColorDialog project={project} onClose={() => usePicker.setState({ project: null })} />
}

const Label = ({ children }: { children: React.ReactNode }) => <div className="text-[11px] font-semibold tracking-wide text-muted-foreground uppercase">{children}</div>

// The hue and chroma sliders draw the colors they choose from: the one place, with the swatches, where colors are
// not theme tokens (DESIGN.md: brand-neutral swatches of a color picker).
const HUE_TRACK = `linear-gradient(90deg, ${[0, 60, 120, 180, 240, 300, 360].map((h) => `oklch(0.65 0.15 ${h})`).join(', ')})`
const HUE_WHEEL = `conic-gradient(${[0, 60, 120, 180, 240, 300, 360].map((h) => `oklch(0.7 0.15 ${h})`).join(', ')})`

function ColorDialog({ project, onClose }: { project: string; onClose: () => void }) {
  const t = useT()
  const mask = useMask()
  const { data } = useWorkspace()
  const palette = usePc((s) => s.palette)
  const setColor = useSetProjectColor()
  const current = data?.projects.find((p) => p.name === project)?.color || ''
  const cur = parse(current)
  const [custom, setCustom] = React.useState(palette === 'custom' && !!cur && !COMPACT.includes(current))
  const [h, setH] = React.useState(cur?.h ?? 200)
  const [c, setC] = React.useState(cur?.c ?? 0.15)
  const save = (color: string) => setColor.mutate({ project, color }, { onSuccess: onClose })
  const grid = (colors: string[]) => (
    <div className="flex flex-wrap gap-1.5">
      {colors.map((col) => (
        <Swatch key={col} color={col} selected={col === current} onClick={() => save(col)} />
      ))}
    </div>
  )
  const mine = format(h, c)
  const others = (data?.projects ?? []).filter((p) => p.name !== project).map((p) => p.color || '')
  return (
    <Dialog open onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-[min(92vw,30rem)]" data-testid="project-color-dialog">
        <DialogHeader>
          <DialogTitle>{t('pcolor.title', { name: mask(project) })}</DialogTitle>
          <DialogDescription>{t('pcolor.desc')}</DialogDescription>
        </DialogHeader>
        <div className="grid gap-3">
          {palette === 'large' ? (
            LARGE.map((g) => (
              <div key={g.group} className="grid gap-2">
                <Label>{t(`pcolor.${g.group}`)}</Label>
                {grid(g.colors)}
              </div>
            ))
          ) : (
            <div className="grid gap-2">
              <Label>{t('pcolor.colors')}</Label>
              {grid(COMPACT)}
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <Button variant="outline" size="sm" onClick={() => save('')} disabled={!current}>
              <span className="size-4 rounded-full border border-dashed border-muted-foreground/70" /> {t('pcolor.none')}
            </Button>
            <Button variant="outline" size="sm" onClick={() => save(randomColor(others, current))}>
              <Dices /> {t('pcolor.random')}
            </Button>
            {palette === 'custom' && (
              <Button variant={custom ? 'secondary' : 'outline'} size="sm" onClick={() => setCustom((v) => !v)} aria-expanded={custom}>
                <span className="size-4 rounded-full" style={{ background: HUE_WHEEL }} /> {t('pcolor.custom')}
              </Button>
            )}
          </div>
          {palette === 'custom' && custom && (
            <div className="grid gap-3 border-t pt-3">
              <label className="grid gap-1.5 text-[13px] text-muted-foreground">
                {t('pcolor.hue')}
                <input type="range" min={0} max={359} value={h} onChange={(e) => setH(+e.target.value)} className="pc-range h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: HUE_TRACK }} />
              </label>
              <label className="grid gap-1.5 text-[13px] text-muted-foreground">
                {t('pcolor.chroma')}
                <input type="range" min={0} max={0.3} step={0.005} value={c} onChange={(e) => setC(+e.target.value)} className="pc-range h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: `linear-gradient(90deg, oklch(0.65 0 ${h}), oklch(0.65 0.3 ${h}))` }} />
              </label>
              <div className="flex items-center gap-3">
                <Swatch color={mine} size={36} />
                <span className="pc-swatch h-7 flex-1 flex-row rounded-md" style={pcVars(mine)}>
                  <span />
                  <span />
                  <span />
                </span>
                <Button size="sm" onClick={() => save(mine)} loading={setColor.isPending}>
                  {t('pcolor.apply')}
                </Button>
              </div>
            </div>
          )}
        </div>
      </DialogContent>
    </Dialog>
  )
}
