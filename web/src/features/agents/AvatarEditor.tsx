// Picks the parts of an agent's pixel character: the character large on the left (alive, with Random), the parts
// on the right in 5 tabs (hair, face, skin, outfit, accessory). Each choice shows the part alone (partPixels: the
// hair, the face area, the accessory on a faint head of its skin), colours as swatches. `project` = the agent's project:
// Random keeps its outfit colour, marked by a dot.
import * as React from 'react'
import { Dices, Glasses, Hand, Scissors, Shirt, Smile } from 'lucide-react'
import { tDyn, useT } from '@/i18n'
import { cn } from '@/lib/utils'
import type { AgentAvatar } from '@/lib/types'
import { Button, Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui'
import { AVATAR_OPTIONS, AgentAvatarIcon, FANCY_SKINS, HAIR, OUTFIT, SKIN, partPixels, randomAvatar, type AvatarPart } from './Avatar'
import { useProjectColorOf } from './layout'

type Tab = 'hair' | 'face' | 'skin' | 'color' | 'accessory'
/** Each tab: its icon, then its colour rows and its grid of parts (in that order). */
/** A row of swatches: a colour part, or a share of it with its own label (`only`). */
type Swatches = { part: AvatarPart; only?: (o: string) => boolean; label?: string }
const TABS: { id: Tab; icon: React.ComponentType<{ className?: string }>; swatches: Swatches[]; tiles?: 'hair' | 'face' | 'accessory' }[] = [
  { id: 'hair', icon: Scissors, swatches: [{ part: 'hair_color' }], tiles: 'hair' },
  { id: 'face', icon: Smile, swatches: [], tiles: 'face' },
  { id: 'skin', icon: Hand, swatches: [
    { part: 'skin', only: (o) => !FANCY_SKINS.includes(o), label: 'agents.avatar.skin.human' },
    { part: 'skin', only: (o) => FANCY_SKINS.includes(o), label: 'agents.avatar.skin.fancy' },
  ] },
  { id: 'color', icon: Shirt, swatches: [{ part: 'color' }] },
  { id: 'accessory', icon: Glasses, swatches: [], tiles: 'accessory' },
]
const SWATCHES: Partial<Record<AvatarPart, Record<string, string>>> = { color: OUTFIT, skin: SKIN, hair_color: HAIR }

/** `preview` false = the tabs only (the caller shows the character and Random). */
export function AvatarEditor({ value, onChange, project, className, preview = true }: { value: AgentAvatar; onChange: (a: AgentAvatar) => void; project?: string; className?: string; preview?: boolean }) {
  const t = useT()
  const colorOf = useProjectColorOf()
  const [tab, setTab] = React.useState<Tab>('hair')
  return (
    <div className={cn('@container', className)} data-testid="avatar-editor">
      <div className={cn('grid gap-4', preview && '@lg:grid-cols-[10.5rem_minmax(0,1fr)] @lg:gap-5')}>
        <div className={cn('flex items-center gap-4 rounded-xl border bg-muted/40 p-3 @lg:flex-col @lg:justify-center @lg:p-4', !preview && 'hidden')}>
          <span className="grid place-items-center">
            <AgentAvatarIcon avatar={value} size={128} animate className="@max-lg:size-20" />
          </span>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(randomAvatar(project ? colorOf(project) : undefined))} data-testid="avatar-random">
            <Dices /> {t('agents.avatar.random')}
          </Button>
        </div>
        <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="min-w-0">
          <TabsList className="w-full justify-start">
            {TABS.map(({ id, icon: Icon }) => (
              <TabsTrigger key={id} value={id} className="flex-1 px-2" data-testid={`avatar-tab-${id}`}>
                <Icon /> <span className="@max-md:sr-only">{t(`agents.avatar.${id}` as 'agents.avatar.color')}</span>
              </TabsTrigger>
            ))}
          </TabsList>
          {TABS.map(({ id, swatches, tiles }) => (
            <TabsContent key={id} value={id} className="mt-3 grid min-h-[16rem] content-start gap-3 @lg:h-[17rem] @lg:overflow-y-auto @lg:pr-1">
              {swatches.map((sw) => <SwatchRow key={sw.label || sw.part} {...sw} value={value} onChange={onChange} project={project} labelled={!!tiles || !!sw.label} />)}
              {tiles && <TileGrid part={tiles} value={value} onChange={onChange} />}
            </TabsContent>
          ))}
        </Tabs>
      </div>
    </div>
  )
}

/** A colour part: round swatches (the project's outfit colour marked by a dot). */
function SwatchRow({ part, only, label: own, value, onChange, project, labelled }: Swatches & { value: AgentAvatar; onChange: (a: AgentAvatar) => void; project?: string; labelled: boolean }) {
  const t = useT()
  const colorOf = useProjectColorOf()
  const label = t((own || `agents.avatar.${part}`) as 'agents.avatar.color')
  const mine = part === 'color' && project ? colorOf(project) : null
  const hex = SWATCHES[part]!
  return (
    <div className="grid gap-1.5">
      {labelled && <span className="text-xs font-medium text-muted-foreground">{label}</span>}
      <div className="flex flex-wrap gap-1" role="radiogroup" aria-label={label}>
        {AVATAR_OPTIONS[part].filter((o) => !only || only(o)).map((opt) => {
          const selected = value[part] === opt
          const base = tDyn(t, `agents.avatar.${part}.${opt}`, opt)
          const name = opt === mine ? `${base} (${t('agents.avatar.projectColor')})` : base
          return (
            <button key={opt} type="button" role="radio" aria-checked={selected} aria-label={name} title={name} onClick={() => onChange({ ...value, [part]: opt })}
              className="relative grid size-9 place-items-center rounded-full transition-transform hover:scale-110 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none max-md:size-10"
              data-testid={`avatar-${part}-${opt}`}
            >
              <span className={cn('size-6 rounded-full border border-black/15 transition-shadow', selected && 'shadow-[0_0_0_2px_var(--background),0_0_0_4px_var(--primary)]')} style={{ background: hex[opt] }} />
              {opt === mine && <span className="absolute top-0.5 right-0.5 size-1.5 rounded-full bg-foreground" aria-hidden />}
            </button>
          )
        })}
      </div>
    </div>
  )
}

/** A drawn part: one tile per choice, the part alone (hair, face area, accessory) on a faint head of its skin. */
function TileGrid({ part, value, onChange }: { part: 'hair' | 'face' | 'accessory'; value: AgentAvatar; onChange: (a: AgentAvatar) => void }) {
  const t = useT()
  const label = t(`agents.avatar.${part}` as 'agents.avatar.color')
  return (
    <div className="grid gap-1.5">
      {part === 'hair' && <span className="text-xs font-medium text-muted-foreground">{t('agents.avatar.style')}</span>}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(3.25rem,1fr))] gap-1.5" role="radiogroup" aria-label={label}>
        {AVATAR_OPTIONS[part].map((opt) => {
          const selected = value[part] === opt
          const name = tDyn(t, `agents.avatar.${part}.${opt}`, opt)
          return (
            <button key={opt} type="button" role="radio" aria-checked={selected} aria-label={name} title={name} onClick={() => onChange({ ...value, [part]: opt })}
              className={cn(
                'grid aspect-square place-items-center rounded-lg border bg-muted/30 text-foreground transition-colors hover:border-foreground/25 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                selected && 'border-primary bg-primary/10 ring-1 ring-primary hover:border-primary hover:bg-primary/15',
              )}
              data-testid={`avatar-${part}-${opt}`}
            >
              <PartIcon part={part} opt={opt} avatar={value} />
            </button>
          )
        })}
      </div>
    </div>
  )
}

function PartIcon({ part, opt, avatar }: { part: 'hair' | 'face' | 'accessory'; opt: string; avatar: AgentAvatar }) {
  const px = partPixels(part, opt, avatar)
  const [x, y, s] = px.box
  return (
    <svg viewBox={`${x} ${y} ${s} ${s}`} className="size-10" shapeRendering="crispEdges" aria-hidden>
      <g fill={SKIN[avatar.skin]} fillOpacity={0.5}>
        {px.ghost.map((r) => <rect key={`${r.x}.${r.y}`} x={r.x} y={r.y} width={r.w} height={1} />)}
      </g>
      {px.runs.map((r) => <rect key={`${r.x}.${r.y}`} x={r.x} y={r.y} width={r.w} height={1} fill={r.fill} />)}
    </svg>
  )
}
