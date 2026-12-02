import { useT } from '@/i18n'
import { ClaudeAuthForm, ClaudeConnect } from '@/features/claude/ClaudeConnect'
import { ClaudeDefaults } from '@/features/claude/ClaudeDefaults'
import { SettingsCard } from '@/pages/settings/sections/ui'

export function ClaudeAccount() {
  const t = useT()
  return (
    <SettingsCard title={t('claude.connection')} description={t('claude.connectionDesc')}>
      <ClaudeConnect />
    </SettingsCard>
  )
}

export function ClaudeSettings() {
  const t = useT()
  return (
    <SettingsCard title={t('engines.claude.settings')} description={t('engines.claude.settingsDesc')}>
      <ClaudeDefaults part="claude" />
    </SettingsCard>
  )
}

/** "Add an account": the token of another subscription (never an API key: it is no account). */
export function ClaudeAddAccount({ onDone }: { onDone: () => void }) {
  return <ClaudeAuthForm subscriptionOnly onDone={onDone} />
}
