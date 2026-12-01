// The Local models switch (off by default): at the top of Settings -> Local models and in Settings -> Features (with a
// link to Settings -> Local models).
import { Link } from 'react-router'
import { Boxes } from 'lucide-react'
import { useT } from '@/i18n'
import { useSaveSettings, useSettings } from '@/lib/queries'
import { Button, Switch } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { SettingsCard } from '@/pages/settings/sections/ui'

const PAGE = '/settings/local-models'

export function LocalModelsFeature({ link }: { link?: boolean }) {
  const t = useT()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const on = !!s?.local_models_feature
  return (
    <SettingsCard title={t('local.feature.title')} description={t('local.feature.desc')}>
      <div className="divide-y" data-testid="local-models-feature">
        <SettingRow label={t('local.feature.enable')} description={t('local.feature.enableDesc')} htmlFor="ft-local-models">
          <Switch id="ft-local-models" checked={on} onCheckedChange={(v) => save.mutate({ local_models_feature: v })} />
        </SettingRow>
        {on && link && (
          <div className="flex flex-wrap items-center gap-2 py-3">
            <Button size="sm" variant="outline" asChild>
              <Link to={PAGE} data-testid="local-models-open-page"><Boxes /> {t('local.openPage')}</Link>
            </Button>
          </div>
        )}
      </div>
    </SettingsCard>
  )
}

