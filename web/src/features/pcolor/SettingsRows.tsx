// Project colors: the rows of Settings -> Appearance -> Layout.
import { Switch, usePresentation } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { useT } from '@/i18n'
import { useWorkspace } from '@/lib/queries/workspace'
import { PALETTE } from './colors'
import { StylePicker } from './Preview'
import { usePc } from './store'

export function ProjectColorsRows() {
  const t = useT()
  const pc = usePc()
  const { data } = useWorkspace()
  const presentation = usePresentation()
  const found = data?.projects.find((p) => p.color)
  // presentation mode: an example name, never a real project's
  const sample = found ? { color: found.color, name: presentation ? 'acme' : found.name } : { name: 'acme', color: PALETTE[0].color }
  return (
    <>
      <SettingRow label={t('pcolor.card.title')} description={t('pcolor.card.desc')}>
        <Switch checked={pc.enabled} onCheckedChange={(enabled) => pc.set({ enabled })} aria-label={t('pcolor.card.title')} data-testid="pcolor-enabled" />
      </SettingRow>
      {pc.enabled && (
        <div className="grid gap-2 py-3">
          <div className="grid gap-0.5">
            <span className="text-sm font-medium">{t('pcolor.style')}</span>
            <p className="text-[13px] text-muted-foreground">{t('pcolor.styleDesc')}</p>
          </div>
          <div className="max-w-xl">
            <StylePicker color={sample.color} name={sample.name} />
          </div>
        </div>
      )}
      {pc.enabled && (
        <SettingRow label={t('pcolor.favs')} description={t('pcolor.favsDesc')}>
          <Switch checked={pc.favorites} onCheckedChange={(favorites) => pc.set({ favorites })} aria-label={t('pcolor.favs')} />
        </SettingRow>
      )}
    </>
  )
}
