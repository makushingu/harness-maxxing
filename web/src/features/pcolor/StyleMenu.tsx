// "Style" of a project: its emoji and its color in one submenu of the project's ⋯ menu (sessions sidebar). Every choice
// is saved at once (optimistic) and the menu stays open beside the list, so the project shows its new look while one picks.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Check, ChevronDown, Hash, Palette, SlidersHorizontal } from 'lucide-react'
import { DropdownMenuSub, DropdownMenuSubContent, DropdownMenuSubTrigger, useMask } from '@/components/ui'
import { useT, type TKey } from '@/i18n'
import { qk } from '@/lib/queries/keys'
import { useSetProjectColor, useSetProjectEmoji, useWorkspace } from '@/lib/queries/workspace'
import type { Project, WorkspaceTree } from '@/lib/types'
import { cn } from '@/lib/utils'
import { format, PALETTE, parse, randomColor } from './colors'
import { PC_STYLES, pcVars, usePc } from './store'

const EMOJIS = ['🚀', '🧠', '🛒', '📈', '🎬', '🛠️', '🌐', '💼', '💡', '📚', '🎯', '🔥', '🤖', '🧪', '🏠', '❤️']
const HUE_TRACK = `linear-gradient(90deg, ${[0, 60, 120, 180, 240, 300, 360].map((h) => `oklch(0.65 0.15 ${h})`).join(', ')})`
const dot = 'grid aspect-square w-full place-items-center rounded-full outline-none ring-offset-2 ring-offset-popover focus-visible:ring-2 focus-visible:ring-ring'

export function ProjectStyleSub({ project, onMoreEmoji }: { project: Project; onMoreEmoji: () => void }) {
  const t = useT()
  return (
    <DropdownMenuSub>
      <DropdownMenuSubTrigger data-testid="project-style">
        <Palette /> {t('pcolor.style')}
      </DropdownMenuSubTrigger>
      <DropdownMenuSubContent sideOffset={8} className="w-72 p-3" data-testid="project-style-panel">
        <StylePanel name={project.name} onMoreEmoji={onMoreEmoji} />
      </DropdownMenuSubContent>
    </DropdownMenuSub>
  )
}

function StylePanel({ name, onMoreEmoji }: { name: string; onMoreEmoji: () => void }) {
  const t = useT()
  const mask = useMask()
  const qc = useQueryClient()
  const { data } = useWorkspace()
  const setColor = useSetProjectColor()
  const setEmoji = useSetProjectEmoji()
  const p = data?.projects.find((x) => x.name === name)
  const color = p?.color || ''
  const emoji = p?.emoji || ''
  const others = (data?.projects ?? []).filter((x) => x.name !== name).map((x) => x.color || '')
  const cur = parse(color)
  const [custom, setCustom] = React.useState(!!cur && !PALETTE.some((x) => x.color === color))
  const [h, setH] = React.useState(cur?.h ?? 200)
  const [c, setC] = React.useState(cur?.c ?? 0.15)
  const saveColor = (v: string) => setColor.mutate({ project: name, color: v })
  // the sliders show their color in the list while they move, saved when let go
  const preview = (v: string) => qc.setQueryData(qk.workspace, (d?: WorkspaceTree) => d && { ...d, projects: d.projects.map((x) => (x.name === name ? { ...x, color: v } : x)) })
  const slide = (nh: number, nc: number) => {
    setH(nh)
    setC(nc)
    preview(format(nh, nc))
  }
  const commit = () => saveColor(format(h, c))
  const label = 'px-0.5 pb-1.5 text-[10.5px] font-semibold tracking-wider text-muted-foreground uppercase'
  return (
    // keys stay in the panel: the menu's own arrow / letter navigation would take the sliders' keys
    <div className="grid" onKeyDown={(e) => (e.target as HTMLElement).tagName === 'INPUT' && e.stopPropagation()}>
      <div className="mb-2.5 flex items-baseline gap-2">
        <span className="truncate text-sm font-semibold">{t('pcolor.styleOf', { name: mask(name) })}</span>
        <span className="ml-auto shrink-0 text-[11px] text-muted-foreground">{t('pcolor.live')}</span>
      </div>
      <div className={label}>{t('pcolor.emoji')}</div>
      <div className="grid grid-cols-8 gap-0.5" role="listbox" aria-label={t('pcolor.emoji')}>
        {EMOJIS.map((e) => (
          <button
            key={e}
            type="button"
            role="option"
            aria-selected={emoji === e}
            onClick={() => setEmoji.mutate({ project: name, emoji: emoji === e ? '' : e })}
            className={cn('flex aspect-square items-center justify-center rounded-md text-base outline-none hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring', emoji === e && 'bg-primary/15 ring-[1.5px] ring-primary')}
          >
            {e}
          </button>
        ))}
      </div>
      <div className="mt-1 flex items-center justify-between text-[11.5px]">
        <button type="button" className="rounded px-0.5 text-muted-foreground hover:text-foreground disabled:opacity-40" disabled={!emoji} onClick={() => setEmoji.mutate({ project: name, emoji: '' })}>
          {t('pcolor.noEmoji')}
        </button>
        <button type="button" className="rounded px-0.5 font-medium text-primary hover:underline" onClick={onMoreEmoji} data-testid="project-style-more-emoji">
          {emoji && !EMOJIS.includes(emoji) ? `${emoji} · ` : ''}
          {t('pcolor.moreEmoji')}
        </button>
      </div>
      <div className={cn(label, 'mt-3')}>{t('pcolor.color')}</div>
      <div className="grid grid-cols-7 gap-[7px]">
        {PALETTE.map(({ id, color: v }) => (
          <button key={id} type="button" title={t(`pcolor.c.${id}` as TKey)} aria-label={t(`pcolor.c.${id}` as TKey)} aria-pressed={v === color} onClick={() => (setCustom(false), saveColor(v))} className={cn(dot, 'pc-dot', v === color && 'ring-2 ring-foreground/70')} style={pcVars(v)}>
            {v === color && <Check className="size-3.5 text-white" strokeWidth={3} />}
          </button>
        ))}
        <button
          type="button"
          title={t('pcolor.random')}
          aria-label={t('pcolor.random')}
          onClick={() => saveColor(randomColor(others, color))}
          className={dot}
          style={{ background: 'conic-gradient(oklch(0.65 0.17 30), oklch(0.65 0.17 142), oklch(0.65 0.17 256), oklch(0.65 0.17 312), oklch(0.65 0.17 30))' }}
        />
        <button type="button" title={t('pcolor.none')} aria-label={t('pcolor.none')} aria-pressed={!color} onClick={() => saveColor('')} className={cn(dot, 'border-[1.5px] border-dashed border-muted-foreground/70 text-[11px] text-muted-foreground', !color && 'ring-2 ring-foreground/70')}>
          ⌀
        </button>
      </div>
      <div className="mt-2.5 flex items-center justify-between text-[11.5px] text-muted-foreground">
        <span>{custom ? t('pcolor.custom').replace('…', '') : ''}</span>
        <button type="button" className={cn('inline-flex items-center gap-1 rounded px-0.5 font-medium hover:underline', custom ? 'text-foreground' : 'text-primary')} onClick={() => setCustom((v) => !v)} aria-expanded={custom} data-testid="project-style-custom">
          <SlidersHorizontal className="size-3.5" /> {t('pcolor.customShort')}
        </button>
      </div>
      {custom && (
        <div className="mt-2 grid gap-2.5" data-testid="pcolor-custom">
          <input type="range" min={0} max={359} value={h} aria-label={t('pcolor.hue')} onChange={(e) => slide(+e.target.value, c)} onPointerUp={commit} onKeyUp={commit} className="h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: HUE_TRACK }} />
          <input type="range" min={0} max={0.3} step={0.005} value={c} aria-label={t('pcolor.chroma')} onChange={(e) => slide(h, +e.target.value)} onPointerUp={commit} onKeyUp={commit} className="h-2 w-full cursor-pointer appearance-none rounded-full" style={{ background: `linear-gradient(90deg, oklch(0.65 0 ${h}), oklch(0.65 0.3 ${h}))` }} />
        </div>
      )}
      <div className={cn(label, 'mt-3')}>{t('pcolor.look')}</div>
      <LookPicker color={color} />
    </div>
  )
}

/** The three looks of the colored projects in the list (soft / band / edge), each drawn small with this project's
 *  color: one setting for every project (this browser), the same as Settings -> Appearance. */
function LookPicker({ color }: { color: string }) {
  const t = useT()
  const pc = usePc()
  const shown = color || PALETTE[0].color
  return (
    <div role="radiogroup" aria-label={t('pcolor.look')} className="grid grid-cols-3 gap-1.5" data-testid="project-style-look">
      {PC_STYLES.map((s) => {
        const on = pc.enabled && pc.style === s
        return (
          <button
            key={s}
            type="button"
            role="radio"
            aria-checked={on}
            title={t(`pcolor.s.${s}` as TKey)}
            onClick={() => pc.set({ style: s, enabled: true })}
            className={cn('grid gap-1 rounded-md border bg-sidebar p-1 text-[11px] outline-none focus-visible:ring-2 focus-visible:ring-ring', on ? 'border-primary ring-1 ring-primary' : 'hover:border-foreground/30')}
          >
            <span data-pc-group="" data-pcs={s} aria-expanded="true" aria-hidden style={pcVars(shown)} className="pointer-events-none !my-0 grid text-[10px] select-none">
              <span data-pc-lvl="p" className="relative flex h-5 items-center gap-0.5 px-1 font-semibold">
                <ChevronDown className="size-2.5 shrink-0" />
                <span className="h-1.5 w-8 rounded-full bg-current opacity-60" />
              </span>
              <span data-pc-lvl="t" className="flex h-5 items-center gap-0.5 pl-2">
                <Hash className="size-2.5 shrink-0 text-muted-foreground" />
                <span className="h-1.5 w-6 rounded-full bg-muted-foreground/50" />
              </span>
            </span>
            <span className={cn('truncate', on ? 'font-medium text-foreground' : 'text-muted-foreground')}>{t(`pcolor.sh.${s}` as TKey)}</span>
          </button>
        )
      })}
    </div>
  )
}
