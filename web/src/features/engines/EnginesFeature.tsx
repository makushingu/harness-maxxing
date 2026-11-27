// The Engines switch (off by default: every session runs Claude Code): at the top of Settings -> Engine and in
// Settings -> Features (with a link to Settings -> Engine).
import { Link } from 'react-router'
import { Cpu } from 'lucide-react'
import { useT } from '@/i18n'
import { useSaveSettings, useSettings } from '@/lib/queries'
import { Button, Switch } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { SettingsCard } from '@/pages/settings/sections/ui'

export function EnginesFeature({ link }: { link?: boolean }) {
  const t = useT()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const on = !!s?.engines_feature
  return (
    <SettingsCard title={t('engines.feature.title')} description={t('engines.feature.desc')}>
      <div className="divide-y" data-testid="engines-feature">
        <SettingRow label={t('engines.feature.enable')} description={t('engines.feature.enableDesc')} htmlFor="ft-engines">
          <Switch id="ft-engines" checked={on} onCheckedChange={(v) => save.mutate({ engines_feature: v })} />
        </SettingRow>
        {on && link && (
          <div className="flex flex-wrap items-center gap-2 py-3">
            <Button size="sm" variant="outline" asChild>
              <Link to="/settings/engine" data-testid="engines-open-page">
                <Cpu /> {t('engines.openPage')}
              </Link>
            </Button>
          </div>
        )}
      </div>
    </SettingsCard>
  )
}
