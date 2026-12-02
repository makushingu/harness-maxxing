// Project colors: the "Color…" dialog of a project (its ⋯ menu in the sessions sidebar).
import * as React from 'react'
import { create } from 'zustand'
import { useQueryClient } from '@tanstack/react-query'
import { Check, Dices, SlidersHorizontal } from 'lucide-react'
import { Button, Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, useMask } from '@/components/ui'
import { useT, type TKey } from '@/i18n'
import { qk } from '@/lib/queries/keys'
import { useSetProjectColor, useWorkspace } from '@/lib/queries/workspace'
import type { WorkspaceTree } from '@/lib/types'
import { cn } from '@/lib/utils'
import { format, PALETTE, parse, randomColor } from './colors'
import { StylePicker } from './Preview'
import { pcVars } from './store'

const usePicker = create<{ project: string | null }>(() => ({ project: null }))
export const openColorPicker = (project: string) => usePicker.setState({ project })

/** One dialog for the whole app: the first host mounted renders it. */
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

// The hue slider draws the colors it chooses from (brand-neutral swatches of a color picker, DESIGN.md).
const HUE_TRACK = `linear-gradient(90deg, ${[0, 60, 120, 180, 240, 300, 360].map((h) => `oklch(0.65 0.15 ${h})`).join(', ')})`

function ColorDialog({ project, onClose }: { project: string; onClose: () => void }) {
  const t = useT()
  const mask = useMask()
  const { data } = useWorkspace()
  const setColor = useSetProjectColor()
  const current = data?.projects.find((p) => p.name === project)?.color || ''
  const others = (data?.projects ?? []).filter((p) => p.name !== project).map((p) => p.color || '')
  // shown at once (optimistic update). On a computer the dialog stays open, beside the sessions list, so the project's
  // new color is seen; on a phone (the list is behind the sheet) it closes. A refusal comes back as a toast.
  const qc = useQueryClient()
  const wide = React.useMemo(() => matchMedia('(min-width: 768px)').matches, [])
  const saved = React.useRef(current)
  const save = (color: string) => {
    saved.current = color
    setColor.mutate({ project, color })
    if (!wide) onClose()
  }
  /** The tree shows a color without saving it (the custom sliders); undone on close when not applied. */
  const preview = React.useCallback(
    (color: string) => qc.setQueryData(qk.workspace, (d?: WorkspaceTree) => d && { ...d, projects: d.projects.map((p) => (p.name === project ? { ...p, color } : p)) }),
    [qc, project],
  )
  const close = () => {
    if ((qc.getQueryData<WorkspaceTree>(qk.workspace)?.projects.find((p) => p.name === project)?.color || '') !== saved.current) preview(saved.current)
    onClose()
  }
  const cur = parse(current)
  const isCustom = !!cur && !PALETTE.some((p) => p.color === current)
  const [custom, setCustom] = React.useState(isCustom)
  const [h, setH] = React.useState(cur?.h ?? 200)
  const [c, setC] = React.useState(cur?.c ?? 0.15)
  const mine = format(h, c)
  const touched = React.useRef(false)
  React.useEffect(() => {
    if (custom && touched.current) preview(mine)
  }, [custom, mine, preview])
  return (
    <Dialog open onOpenChange={(o) => !o && close()}>
      <DialogContent
        className="md:max-w-[30rem]"
        data-testid="project-color-dialog"
        onOpenAutoFocus={(e) => {
          e.preventDefault()
          ;(e.currentTarget as HTMLElement | null)?.focus()
        }}
      >
        <DialogHeader>
          <DialogTitle>{t('pcolor.title', { name: mask(project) })}</DialogTitle>
          <DialogDescription>{t('pcolor.desc')}</DialogDescription>
        </DialogHeader>
        <StylePicker color={current || PALETTE[0].color} name={mask(project)} />
        <div className="grid grid-cols-6 gap-x-2 gap-y-3">
          {PALETTE.map(({ id, color }) => (
            <button
              key={id}
              type="button"
              onClick={() => save(color)}
              aria-pressed={color === current}
              className="grid justify-items-center gap-1 rounded-md text-[11px] text-muted-foreground outline-none focus-visible:ring-2 focus-visible:ring-ring"
            >
              <span
                className={cn('pc-dot grid size-8 place-items-center rounded-full ring-offset-2 ring-offset-background', color === current && 'ring-2 ring-foreground/70')}
                style={pcVars(color)}
              >
                {color === current && <Check className="size-4 text-white" strokeWidth={3} />}
              </span>
              {t(`pcolor.c.${id}` as TKey)}
            </button>
          ))}
        </div>
        <div className="flex flex-wrap gap-2 pt-1">
          <Button variant="outline" size="sm" onClick={() => save(randomColor(others, current))}>
            <Dices /> {t('pcolor.random')}
          </Button>
          <Button variant="outline" size="sm" onClick={() => save('')} disabled={!current}>
            <span className="size-4 rounded-full border border-dashed border-muted-foreground/70" /> {t('pcolor.none')}
          </Button>
          <Button variant={custom ? 'secondary' : 'outline'} size="sm" onClick={() => setCustom((v) => !v)} aria-expanded={custom}>
            <SlidersHorizontal /> {t('pcolor.custom')}
          </Button>
        </div>
        {custom && (
          <div className="grid gap-3 border-t pt-3" data-testid="pcolor-custom">
            <label className="grid gap-1.5 text-[13px] text-muted-foreground">
              {t('pcolor.hue')}
              <input type="range" min={0} max={359} value={h} onChange={(e) => ((touched.current = true), setH(+e.target.value))} className="h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: HUE_TRACK }} />
            </label>
            <label className="grid gap-1.5 text-[13px] text-muted-foreground">
              {t('pcolor.chroma')}
              <input type="range" min={0} max={0.3} step={0.005} value={c} onChange={(e) => ((touched.current = true), setC(+e.target.value))} className="h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: `linear-gradient(90deg, oklch(0.65 0 ${h}), oklch(0.65 0.3 ${h}))` }} />
            </label>
            <div className="flex items-center gap-3">
              <span className="pc-dot size-8 shrink-0 rounded-full" style={pcVars(mine)} />
              <span className="pc-dot h-7 flex-1 rounded-md" style={pcVars(mine)} />
              <Button size="sm" onClick={() => save(mine)}>
                {t('pcolor.apply')}
              </Button>
            </div>
          </div>
        )}
      </DialogContent>
    </Dialog>
  )
}
