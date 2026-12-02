// Project colors: a small copy of the sessions list (a project, a topic, two sessions) drawn in a given style and
// color, and the choice of the style among three such previews (the Color dialog, Settings -> Appearance).
import { ChevronDown, ChevronRight, Hash } from 'lucide-react'
import { useT, type TKey } from '@/i18n'
import { cn } from '@/lib/utils'
import { PC_STYLES, pcVars, usePc, type PcStyle } from './store'

export function PcPreview({ color, style, name }: { color: string; style: PcStyle; name: string }) {
  const t = useT()
  return (
    <div data-pc-group="" data-pcs={style} aria-expanded="true" aria-hidden style={pcVars(color)} className="pointer-events-none !my-0 text-[12px] select-none">
      <div data-pc-lvl="p" className="relative flex h-7 items-center gap-1 px-1.5 font-medium">
        <ChevronDown className="size-3 shrink-0" />
        <span className="mx-cap truncate">{name}</span>
      </div>
      <div data-pc-lvl="t" className="flex h-7 items-center gap-1 pl-3">
        <ChevronDown className="size-3 shrink-0 text-muted-foreground" />
        <Hash className="size-3 shrink-0 text-muted-foreground" />
        <span className="mx-cap truncate">{t('pcolor.pv.topic')}</span>
      </div>
      <div data-pc-lvl="s" className="mx-1 grid rounded-md bg-muted py-1 pl-7 leading-tight">
        <span className="truncate">{t('pcolor.pv.s1')}</span>
        <span className="truncate text-[10.5px] text-muted-foreground">{t('pcolor.pv.meta1')}</span>
      </div>
      <div data-pc-lvl="s" className="grid py-1 pl-8 leading-tight">
        <span className="truncate">{t('pcolor.pv.s2')}</span>
        <span className="truncate text-[10.5px] text-muted-foreground">{t('pcolor.pv.meta2')}</span>
      </div>
      <div data-pc-lvl="t" className="flex h-7 items-center gap-1 pl-3">
        <ChevronRight className="size-3 shrink-0 text-muted-foreground" />
        <Hash className="size-3 shrink-0 text-muted-foreground" />
        <span className="mx-cap truncate">{t('pcolor.pv.topic2')}</span>
      </div>
    </div>
  )
}

/** The three styles, each drawn with `color`: a click picks it for every project (this browser). */
export function StylePicker({ color, name }: { color: string; name: string }) {
  const t = useT()
  const pc = usePc()
  return (
    <div role="radiogroup" aria-label={t('pcolor.style')} className="grid grid-cols-3 gap-2" data-testid="pcolor-styles">
      {PC_STYLES.map((s) => (
        <button
          key={s}
          type="button"
          role="radio"
          aria-checked={pc.style === s}
          onClick={() => pc.set({ style: s, enabled: true })}
          className={cn(
            'grid min-w-0 gap-1.5 rounded-lg border bg-sidebar p-1.5 text-left text-[12px] outline-none transition focus-visible:ring-2 focus-visible:ring-ring',
            pc.style === s ? 'border-primary ring-1 ring-primary' : 'hover:border-foreground/30',
          )}
        >
          <PcPreview color={color} style={s} name={name} />
          <span className={cn('px-0.5', pc.style === s ? 'font-medium text-foreground' : 'text-muted-foreground')}>{t(`pcolor.s.${s}` as TKey)}</span>
        </button>
      ))}
    </div>
  )
}
