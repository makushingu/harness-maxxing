// Settings -> About (2.0.0a132, was License + Support): the version and the useful links (docs, GitHub, license, community), then the donation link and the switch that hides the other donation mentions (`donation_hidden`).
import { Link } from 'react-router'
import { BookOpen, ExternalLink, GitBranch, HandHeart, Scale, Users } from 'lucide-react'
import { useSaveSettings, useSettings, useVersion } from '@/lib/queries'
import { useLang, useT } from '@/i18n'
import { Button, Skeleton, Switch } from '@/components/ui'
import { SettingRow } from '@/features/common'
import { donationUrl } from '@/features/donation/Donation'
import { SettingsCard, SectionStack } from './ui'

const REPO_URL = 'https://github.com/makushingu/harness-maxxing'
const LICENSE_URL = `${REPO_URL}/blob/main/LICENSE`
export const COMMUNITY_URL = 'https://harness-maxxing.com/community'

export function AboutSection() {
  const t = useT()
  const lang = useLang()
  const { data: v } = useVersion()
  const { data: s } = useSettings()
  const save = useSaveSettings()
  return (
    <SectionStack>
      <SettingsCard title="Harness Maxxing" description={t('about.desc')}>
        <div className="grid gap-4">
          <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
            {v ? <span className="text-sm font-medium tabular-nums">{t('about.version', { version: v.version })}</span> : <Skeleton className="h-5 w-32" />}
            <Link to="/settings/updates" className="text-sm text-primary hover:underline pointer-coarse:inline-flex pointer-coarse:min-h-10 pointer-coarse:items-center">{t('about.checkUpdates')}</Link>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" size="sm" asChild>
              <Link to="/docs"><BookOpen /> {t('nav.docs')}</Link>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href={REPO_URL} target="_blank" rel="noreferrer"><GitBranch /> GitHub <ExternalLink /></a>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href={LICENSE_URL} target="_blank" rel="noreferrer"><Scale /> {t('license.read')} <ExternalLink /></a>
            </Button>
            <Button variant="outline" size="sm" asChild>
              <a href={COMMUNITY_URL} target="_blank" rel="noreferrer"><Users /> {t('about.community')} <ExternalLink /></a>
            </Button>
          </div>
        </div>
      </SettingsCard>

      <SettingsCard title={t('donation.title')} description={t('donation.desc')}>
        <div className="grid gap-4">
          <p className="max-w-2xl text-sm text-muted-foreground">{t('donation.body')}</p>
          <div>
            <Button size="sm" asChild>
              <a href={donationUrl(lang)} target="_blank" rel="noopener">
                <HandHeart /> {t('donation.donate')} <ExternalLink />
              </a>
            </Button>
          </div>
          {s && (
            <div className="border-t">
              <SettingRow label={t('donation.hide')} description={t('donation.hideDesc')} htmlFor="donation-hidden">
                <Switch id="donation-hidden" checked={!!s.donation_hidden} onCheckedChange={(on) => save.mutate({ donation_hidden: on })} />
              </SettingRow>
            </div>
          )}
        </div>
      </SettingsCard>
    </SectionStack>
  )
}
