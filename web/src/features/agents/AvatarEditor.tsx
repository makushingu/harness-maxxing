// Picks the parts of an agent's pixel character: the character large on the left (alive, with Random), the parts
// on the right in 6 tabs (hair, face, skin, outfit, accessory, special). Each choice shows the part alone (partPixels: the
// hair, the face area, the accessory on a faint head of its skin), colours as swatches. `project` = the agent's project:
// Random keeps its outfit colour, marked by a dot. Special: the built-in characters, those made on this server
// (<workspace>/avatars, removable) and + = a session draft asking Harness to make one (skill maxxing-avatar).
import * as React from 'react'
import { useNavigate } from 'react-router'
import { Dices, Glasses, Hand, Plus, Scissors, Shirt, Smile, Sparkles, X } from 'lucide-react'
import { tDyn, useT } from '@/i18n'
import { cn } from '@/lib/utils'
import type { AgentAvatar } from '@/lib/types'
import { Button, Tabs, TabsContent, TabsList, TabsTrigger, Textarea } from '@/components/ui'
import { confirm } from '@/components/ui/alert-dialog'
import { useDeleteSpecial } from '@/lib/queries'
import { useHarnessTopic } from '@/pages/settings/sections/harnessTopic'
import { draftUrl } from './EditWithClaude'
import { AVATAR_OPTIONS, AgentAvatarIcon, FANCY_SKINS, HAIR, OUTFIT, SKIN, customSpecials, partPixels, randomAvatar, useCustomSpecials, type AvatarPart } from './Avatar'
import { useProjectColorOf } from './layout'

type Tab = 'hair' | 'face' | 'skin' | 'color' | 'accessory' | 'special'
type Drawn = 'hair' | 'face' | 'accessory' | 'special'
/** Each tab: its icon, then its colour rows and its grid of parts (in that order). */
/** A row of swatches: a colour part, or a share of it with its own label (`only`). */
type Swatches = { part: AvatarPart; only?: (o: string) => boolean; label?: string }
const TABS: { id: Tab; icon: React.ComponentType<{ className?: string }>; swatches: Swatches[]; tiles?: Drawn }[] = [
  { id: 'hair', icon: Scissors, swatches: [{ part: 'hair_color' }], tiles: 'hair' },
  { id: 'face', icon: Smile, swatches: [], tiles: 'face' },
  { id: 'skin', icon: Hand, swatches: [
    { part: 'skin', only: (o) => !FANCY_SKINS.includes(o), label: 'agents.avatar.skin.human' },
    { part: 'skin', only: (o) => FANCY_SKINS.includes(o), label: 'agents.avatar.skin.fancy' },
  ] },
  { id: 'color', icon: Shirt, swatches: [{ part: 'color' }] },
  { id: 'accessory', icon: Glasses, swatches: [], tiles: 'accessory' },
  { id: 'special', icon: Sparkles, swatches: [], tiles: 'special' },
]
const SWATCHES: Partial<Record<AvatarPart, Record<string, string>>> = { color: OUTFIT, skin: SKIN, hair_color: HAIR }

/** `preview` false = the tabs only (the caller shows the character and Random). */
export function AvatarEditor({ value, onChange, project, className, preview = true }: { value: AgentAvatar; onChange: (a: AgentAvatar) => void; project?: string; className?: string; preview?: boolean }) {
  const t = useT()
  const colorOf = useProjectColorOf()
  const [tab, setTab] = React.useState<Tab>('hair')
  useCustomSpecials(true)
  return (
    <div className={cn('@container', className)} data-testid="avatar-editor">
      <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className={cn('grid gap-4', preview ? '@lg:grid-cols-[9.5rem_minmax(0,1fr)] @lg:gap-x-5 @2xl:grid-cols-[9.5rem_8.5rem_minmax(0,1fr)]' : '@2xl:grid-cols-[8.5rem_minmax(0,1fr)] @2xl:gap-x-5')}>
        <div className={cn('flex items-center gap-4 self-start rounded-xl border bg-fill-1 p-3 @lg:row-span-2 @lg:flex-col @lg:justify-center @lg:p-4 @2xl:row-span-1', !preview && 'hidden')}>
          <span className="grid place-items-center">
            <AgentAvatarIcon avatar={value} size={128} animate className="@max-lg:size-20" />
          </span>
          <Button type="button" variant="outline" size="sm" onClick={() => onChange(randomAvatar(project ? colorOf(project) : undefined))} data-testid="avatar-random">
            <Dices /> {t('agents.avatar.random')}
          </Button>
        </div>
        <TabsList className="w-full justify-start self-start @2xl:h-auto! @2xl:flex-col @2xl:items-stretch">
          {TABS.map(({ id, icon: Icon }) => (
            <TabsTrigger key={id} value={id} className="flex-1 gap-1 px-1.5 @2xl:h-9 @2xl:flex-none @2xl:justify-start @2xl:px-2.5" data-testid={`avatar-tab-${id}`}>
              <Icon /> <span className="@max-md:sr-only">{t(`agents.avatar.${id}` as 'agents.avatar.color')}</span>
            </TabsTrigger>
          ))}
        </TabsList>
        {TABS.map(({ id, swatches, tiles }) => (
          <TabsContent key={id} value={id} className="mt-0 grid min-h-[16rem] min-w-0 content-start gap-3 @lg:h-[17rem] @lg:overflow-y-auto @lg:pr-1 @2xl:h-[20rem]">
            {swatches.map((sw) => <SwatchRow key={sw.label || sw.part} {...sw} value={value} onChange={onChange} project={project} labelled={!!tiles || !!sw.label} />)}
            {tiles && <TileGrid part={tiles} value={value} onChange={onChange} />}
          </TabsContent>
        ))}
      </Tabs>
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
function TileGrid({ part, value, onChange }: { part: Drawn; value: AgentAvatar; onChange: (a: AgentAvatar) => void }) {
  const t = useT()
  const label = t(`agents.avatar.${part}` as 'agents.avatar.color')
  const [asking, setAsking] = React.useState(false)
  const del = useDeleteSpecial()
  const list = useCustomSpecials(part === 'special').data?.specials
  const mine = part === 'special' ? customSpecials() : []
  const specialName = (id: string) => list?.find((c) => c.id === id)?.name || id
  const opts: string[] = [...AVATAR_OPTIONS[part], ...mine]
  const nameOf = (opt: string) => (mine.includes(opt) ? specialName(opt) : tDyn(t, `agents.avatar.${part}.${opt}`, opt))
  return (
    <div className="grid gap-1.5">
      {part === 'hair' && <span className="text-xs font-medium text-muted-foreground">{t('agents.avatar.style')}</span>}
      {part === 'special' && <p className="text-xs text-muted-foreground">{t('agents.avatar.special.desc')}</p>}
      <div className="grid grid-cols-[repeat(auto-fill,minmax(3.25rem,1fr))] gap-1.5" role="radiogroup" aria-label={label}>
        {opts.map((opt) => {
          const selected = (value[part] || 'none') === opt
          const name = nameOf(opt)
          const tile = (
            <button key={opt} type="button" role="radio" aria-checked={selected} aria-label={name} title={name} onClick={() => onChange({ ...value, [part]: opt })}
              className={cn(
                'grid aspect-square w-full place-items-center rounded-lg border bg-fill-1 text-foreground transition-colors hover:border-foreground/25 hover:bg-accent focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none',
                selected && 'border-primary bg-primary/10 ring-1 ring-primary hover:border-primary hover:bg-primary/15',
              )}
              data-testid={`avatar-${part}-${opt}`}
            >
              <PartIcon part={part} opt={opt} avatar={value} />
            </button>
          )
          if (!mine.includes(opt)) return tile
          // made on this server: removable (agents wearing it get their own head back)
          return (
            <div key={opt} className="group/tile relative">
              {tile}
              <button type="button" aria-label={t('agents.avatar.special.remove', { name })} title={t('agents.avatar.special.remove', { name })}
                onClick={async () => { if (await confirm({ title: t('agents.avatar.special.removeConfirm', { name }), destructive: true, confirmText: t('common.remove') })) { del.mutate(opt); if (selected) onChange({ ...value, special: 'none' }) } }}
                className="absolute -top-1.5 -right-1.5 grid size-5 place-items-center rounded-full border bg-popover text-muted-foreground opacity-0 pointer-coarse:-top-3 pointer-coarse:-right-3 pointer-coarse:size-8 shadow-xs transition-opacity group-hover/tile:opacity-100 hover:text-destructive focus-visible:opacity-100 pointer-coarse:opacity-100"
                data-testid={`avatar-special-remove-${opt}`}
              >
                <X className="size-3" />
              </button>
            </div>
          )
        })}
        {part === 'special' && (
          <button type="button" onClick={() => setAsking((v) => !v)} aria-expanded={asking} aria-label={t('agents.avatar.special.new')} title={t('agents.avatar.special.new')}
            className={cn('grid aspect-square place-items-center rounded-lg border border-dashed text-muted-foreground transition-colors hover:border-foreground/40 hover:text-foreground focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none', asking && 'border-primary text-primary')}
            data-testid="avatar-special-new"
          >
            <Plus className="size-5" />
          </button>
        )}
      </div>
      {part === 'special' && asking && <AskSpecial />}
    </div>
  )
}

/** + : describe a character, then a session draft in the Harness topic asks Claude to draw it (skill maxxing-avatar). */
function AskSpecial() {
  const t = useT()
  const navigate = useNavigate()
  const topic = useHarnessTopic()
  const [text, setText] = React.useState('')
  const go = () => text.trim() && navigate(draftUrl(topic, t('agents.avatar.special.prompt', { text: text.trim() })))
  return (
    <div className="grid gap-2 rounded-lg border bg-fill-1 p-3" data-testid="avatar-special-ask">
      <span className="text-xs font-medium">{t('agents.avatar.special.askTitle')}</span>
      <Textarea value={text} onChange={(e) => setText(e.target.value)} rows={2} maxLength={400} placeholder={t('agents.avatar.special.askPlaceholder')}
        onKeyDown={(e) => e.key === 'Enter' && (e.metaKey || e.ctrlKey) && (e.preventDefault(), go())} data-testid="avatar-special-text" />
      <div className="flex items-center justify-between gap-2">
        <span className="text-xs text-muted-foreground">{t('agents.avatar.special.askHint')}</span>
        <Button type="button" size="sm" disabled={!text.trim()} onClick={go} data-testid="avatar-special-go">
          <Sparkles /> {t('agents.avatar.special.ask')}
        </Button>
      </div>
    </div>
  )
}

function PartIcon({ part, opt, avatar }: { part: Drawn; opt: string; avatar: AgentAvatar }) {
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
