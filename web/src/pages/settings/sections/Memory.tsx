import { useNavigate } from 'react-router'
import { Brain, Sparkles } from 'lucide-react'
import { useCompactMemory, useMemory, useSaveSettings, useSettings } from '@/lib/queries'
import { fmtBytes } from '@/lib/format'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { Button, EmptyState, Select, Sensitive, Skeleton, toast, useMask } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { SettingsCard, SectionStack } from './ui'
import { ClaudeDefaults } from '@/features/claude/ClaudeDefaults'

const LIMITS = [0, 100, 150, 200, 300, 500, 1000]

export function MemorySection() {
  const t = useT()
  const mask = useMask()
  const navigate = useNavigate()
  const { data: settings } = useSettings()
  const save = useSaveSettings()
  const mem = useMemory()
  const compact = useCompactMemory()
  const limit = settings?.memory_max_lines ?? mem.data?.max_lines ?? 100
  const files = mem.data?.files || []
  const size = fmtBytes((limit * 1024) / 10) // the weight that goes with the line limit (memory.py)
  const over = files.filter((f) => f.over)
  const options = (LIMITS.includes(limit) ? LIMITS : [...LIMITS, limit].sort((a, b) => a - b)).map((n) => ({
    value: String(n),
    label: n ? t('memory.lines', { count: n }) : t('memory.noLimit'),
  }))

  const run = () =>
    compact.mutate(undefined, {
      onSuccess: ({ session }) => {
        toast.action(t('memory.started'), t('memory.startedDesc'), {
          label: t('notify.open'),
          onClick: () => navigate(`/sessions?path=${encodeURIComponent(session.path)}&session=${session.id}`),
        })
      },
    })

  return (
    <SectionStack>
      <SettingsCard
        title={t('memory.title')}
        description={t('memory.desc')}
        actions={
          <Button size="sm" onClick={run} loading={compact.isPending}>
            <Sparkles /> {t('memory.cleanNow')}
          </Button>
        }
      >
        <div className="divide-y">
          <SettingRow label={t('memory.limit')} description={t('memory.limitDesc')}>
            <Select
              value={String(limit)}
              onValueChange={(v) => save.mutate({ memory_max_lines: Number(v) })}
              options={options}
              aria-label={t('memory.limit')}
              className="w-40"
              disabled={!settings}
            />
          </SettingRow>
          <SettingRow label={t('memory.daily')} description={t('memory.dailyDesc')}>
            <Button variant="outline" size="sm" onClick={() => navigate('/settings/crons')}>
              {t('memory.openCrons')}
            </Button>
          </SettingRow>
        </div>
      </SettingsCard>

      <SettingsCard
        title={t('memory.files')}
        description={limit ? (over.length ? t('memory.overCount', { count: over.length, limit, size }) : t('memory.allUnder', { limit, size })) : t('memory.filesDesc')}
      >
        {mem.isPending ? (
          <div className="grid gap-2">
            {[0, 1, 2].map((i) => (
              <Skeleton key={i} className="h-8" />
            ))}
          </div>
        ) : files.length === 0 ? (
          <EmptyState compact icon={Brain} title={t('memory.none')} />
        ) : (
          <div className="-mx-2 overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-muted-foreground">
                  <th className="px-2 py-1.5 font-medium">{t('memory.file')}</th>
                  <th className="px-2 py-1.5 text-right font-medium">{t('memory.lineCount')}</th>
                  <th className="px-2 py-1.5 text-right font-medium">{t('memory.size')}</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {[...files]
                  .sort((a, b) => Number(b.over) - Number(a.over) || b.bytes - a.bytes)
                  .map((f) => (
                    <tr key={f.path}>
                      <td className="w-full max-w-0 truncate px-2 py-1.5 font-mono text-[12.5px] max-md:whitespace-normal max-md:[overflow-wrap:anywhere]" title={mask(f.path, 12)}>
                        <Sensitive length={12}>{f.path}</Sensitive>
                      </td>
                      <td className={cn('w-px px-2 py-1.5 text-right whitespace-nowrap tabular-nums', !!limit && f.lines > limit && 'font-semibold text-destructive')}>{f.lines}</td>
                      <td className={cn('w-px px-2 py-1.5 text-right whitespace-nowrap tabular-nums', f.heavy ? 'font-semibold text-destructive' : 'text-muted-foreground')}>{fmtBytes(f.bytes)}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        )}
      </SettingsCard>
      <SettingsCard title={t('memory.context.title')} description={t('memory.context.desc')}>
        <ClaudeDefaults part="compaction" />
      </SettingsCard>
    </SectionStack>
  )
}
