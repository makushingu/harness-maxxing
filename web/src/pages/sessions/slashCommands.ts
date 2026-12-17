// The commands of the composer's "/" menu (SlashMenu.tsx): the session's own, then the skills of its topic.
import * as React from 'react'
import { useT } from '@/i18n'
import { toast } from '@/components/ui'
import { useChatModels, useSessionEngine, useTopicSkills, type Skill } from '@/lib/queries'
import { EFFORTS, type Effort } from '@/lib/types'
import type { SlashCommand } from './SlashMenu'
import { modelLabel } from './util'

type SlashActions = {
  model: string
  onModel: (model: string) => void
  effort: Effort | ''
  onEffort: (effort: Effort | '') => void
  plan?: boolean
  onPlan?: () => void
  /** Why plan mode is not offered (the active engine has none): /plan stays listed with it, and says it when run. */
  planOff?: string
  onCompact?: () => void
  onHandoff?: () => void
  onNew?: () => void
  /** `/new` starts a new conversation of an agent (not a session of the topic) */
  newChat?: boolean
  /** What "Default" runs when it is not the server's default model (an agent's conversation: the agent's model). */
  defaultModel?: string
  /** The session's own engine ("" = Harness's): /model and /effort offer what it runs. */
  engine?: string
  onRename?: (title: string) => void
  /** A new session only: a separate copy of the topic's repository (git worktree) on or off. */
  copy?: boolean
  onCopy?: () => void
  /** The terminal drawer (Settings -> Features -> Sessions -> Code mode on, not an agent). */
  onTerminal?: () => void
}

export function useSlashCommands(path: string, a: SlashActions): SlashCommand[] {
  const t = useT()
  const eng = useSessionEngine(a.engine)
  const { data: chat } = useChatModels(eng.id)
  const { data: skills } = useTopicSkills(path)
  const live = React.useRef(a)
  live.current = a
  const models = React.useMemo(() => (chat?.models || []).filter((m) => !m.missing), [chat]) // the model picker's list
  const def = a.defaultModel || chat?.default || ''
  const levels = React.useMemo(() => EFFORTS.filter((e) => (eng.caps?.effort || []).includes(e)), [eng.caps])
  return React.useMemo(() => {
    const out: SlashCommand[] = [
      {
        name: 'model',
        kind: 'action',
        description: t('slash.model'),
        args: [
          { value: '', label: t('sessions.model.default'), hint: def ? modelLabel(def, models) : '', current: !a.model },
          ...models.map((m) => ({ value: m.id, label: m.label || modelLabel(m.id), hint: m.id, current: a.model === m.id })),
        ],
        // "/model opus" works too: an alias, an id or the beginning of a label
        run: (arg) => {
          const q = arg.trim().toLowerCase()
          const hit = !q ? '' : models.find((m) => m.id === q || (m.label || '').toLowerCase().startsWith(q))?.id ?? q
          live.current.onModel(hit === t('sessions.model.default').toLowerCase() ? '' : hit)
        },
      },
    ]
    if (levels.length)
      out.push({
        name: 'effort',
        kind: 'action',
        description: t('slash.effort'),
        args: (['', ...levels] as const).map((e) => ({
          value: e || 'auto',
          label: t(`effort.long.${e || 'auto'}`),
          hint: t(`effort.hint.${e || 'auto'}`),
          current: a.effort === e,
        })),
        run: (arg) => {
          const v = arg.trim().toLowerCase()
          const level = (levels as readonly string[]).includes(v) ? (v as Effort) : ''
          live.current.onEffort(level)
        },
      })
    if (a.onPlan)
      out.push({ name: 'plan', kind: 'action', description: t(a.plan ? 'slash.planOff' : 'slash.planOn'), run: () => live.current.onPlan?.() })
    else if (a.planOff) out.push({ name: 'plan', kind: 'action', description: `${t('slash.planOn')} · ${a.planOff}`, run: () => toast.info(live.current.planOff || '') })
    if (a.onCopy) out.push({ name: 'worktree', kind: 'action', description: t(a.copy ? 'slash.copyOff' : 'slash.copyOn'), run: () => live.current.onCopy?.() })
    if (a.onCompact) out.push({ name: 'compact', kind: 'action', description: t('slash.compact'), run: () => live.current.onCompact?.() })
    if (a.onHandoff) out.push({ name: 'handoff', kind: 'action', description: t('slash.handoff'), run: () => live.current.onHandoff?.() })
    if (a.onNew) out.push({ name: 'new', kind: 'action', description: t(a.newChat ? 'slash.newChat' : 'slash.new'), run: () => live.current.onNew?.() })
    if (a.onTerminal) out.push({ name: 'terminal', kind: 'action', description: t('slash.terminal'), run: () => live.current.onTerminal?.() })
    if (a.onRename)
      out.push({ name: 'rename', kind: 'action', freeArg: true, description: t('slash.rename'), run: (arg) => arg && live.current.onRename?.(arg) })
    // Skills: this topic's and project's first, then the others - the product's last (Claude picks them by itself
    // when the message is about crons, agents, the server...)
    const taken = new Set(out.map((c) => c.name))
    const rank = (x: Skill) => (x.origin === 'topic' ? 0 : x.origin === 'project' ? 1 : x.name.startsWith('maxxing-') ? 3 : 2)
    for (const s of [...(skills?.skills || [])].sort((x, y) => rank(x) - rank(y))) {
      if (taken.has(s.name)) continue
      taken.add(s.name)
      out.push({ name: s.name, kind: 'skill', group: rank(s) < 2 ? 'here' : 'other', description: s.description })
    }
    return out
  }, [t, models, def, levels, skills, a.model, a.effort, a.plan, !!a.onPlan, a.planOff, a.copy, !!a.onCopy, !!a.onCompact, !!a.onHandoff, !!a.onNew, !!a.newChat, !!a.onRename, !!a.onTerminal, a.defaultModel]) // eslint-disable-line react-hooks/exhaustive-deps
}
