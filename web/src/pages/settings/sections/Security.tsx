import * as React from 'react'
import { Link } from 'react-router'
import { LogOut } from 'lucide-react'
import { useChangePassword, useLogout, useMessaging, useSaveSettings, useSettings, useTelegram } from '@/lib/queries'
import { errorMessage, isApiError } from '@/lib/api'
import { useT } from '@/i18n'
import { Button, FormField, SecretInput, Switch, toast } from '@/components/ui'
import { NewPasswordFields, validatePasswords } from '@/pages/auth/PasswordFields'
import { SettingRow } from '@/features/common'
import { TwoFactorRow } from '@/features/auth/TwoFactorRow'
import { TotpRow } from '@/features/auth/TotpRow'
import { SignedInBrowsers } from '@/features/auth/SignedInBrowsers'
import { SecurityStatus } from '@/features/auth/SecurityStatus'
import { SettingsCard, SectionStack } from './ui'
import { ClaudeDefaults } from '@/features/claude/ClaudeDefaults'
import { useActiveEngine } from '@/lib/queries'

export function SecuritySection() {
  const t = useT()
  const change = useChangePassword()
  const logout = useLogout()
  const { data: tg } = useTelegram()
  // another messaging app linked with its two-step requests on can answer them too (Settings -> Messaging)
  const { data: msg } = useMessaging()
  const otherApp = !!msg?.apps.some((a) => a.enabled && a.linked && a.two_factor)
  const { data: s } = useSettings()
  const save = useSaveSettings()
  const [current, setCurrent] = React.useState('')
  const [pw, setPw] = React.useState('')
  const [confirmPw, setConfirmPw] = React.useState('')
  const [errors, setErrors] = React.useState<{ current?: string; password?: string; confirm?: string }>({})
  return (
    <SectionStack>
      <SettingsCard title={t('security.status')} description={t('security.statusDesc')}>
        <SecurityStatus />
      </SettingsCard>
      <SettingsCard title={t('security.change')} description={t('security.changeDesc')}>
        <form
          className="grid max-w-md gap-5"
          noValidate
          onSubmit={(e) => {
            e.preventDefault()
            const v: typeof errors = validatePasswords(t, pw, confirmPw)
            if (!current) v.current = t('security.currentRequired')
            setErrors(v)
            if (Object.keys(v).length) return
            change.mutate(
              { current, new: pw },
              {
                onSuccess: () => {
                  setCurrent('')
                  setPw('')
                  setConfirmPw('')
                  toast.success(t('security.changed'), t('security.changedDesc'))
                },
                onError: (err) =>
                  setErrors(isApiError(err, 'bad_password') ? { current: t('security.currentWrong') } : { password: errorMessage(err) }),
              },
            )
          }}
        >
          <FormField label={t('security.current')} error={errors.current}>
            <SecretInput value={current} onChange={(e) => setCurrent(e.target.value)} autoComplete="current-password" />
          </FormField>
          <NewPasswordFields password={pw} confirm={confirmPw} onPassword={setPw} onConfirm={setConfirmPw} errors={errors} />
          <div>
            <Button type="submit" loading={change.isPending}>
              {t('security.update')}
            </Button>
          </div>
        </form>
      </SettingsCard>
      <SettingsCard title={t('twofa.setting')}>
        {tg?.chat || otherApp ? (
          <TwoFactorRow on={!!tg?.settings.two_factor} id="sec-2fa" />
        ) : (
          <p className="text-sm text-muted-foreground">
            {t('twofa.needTelegram')}{' '}
            <Link to="/settings/telegram" className="font-medium text-primary hover:underline">
              {t('twofa.linkTelegram')}
            </Link>
            {' · '}
            <Link to="/settings/messaging" className="font-medium text-primary hover:underline">
              {t('twofa.linkMessaging')}
            </Link>
          </p>
        )}
        <div className="mt-4 divide-y border-t pt-4">
          <TotpRow />
        </div>
      </SettingsCard>
      {/* the presentation mode masks your data while you share your screen; was in General before 2.0.0a132 */}
      <SettingsCard title={t('security.privacy')} description={t('security.privacyDesc')}>
        <SettingRow label={t('settings.presentationDefault')} description={t('settings.presentationDefaultDesc')} htmlFor="sec-pres">
          <Switch id="sec-pres" checked={!!s?.presentation_default} disabled={!s} onCheckedChange={(v) => save.mutate({ presentation_default: v })} />
        </SettingRow>
      </SettingsCard>
      <SettingsCard title={t('security.sessions')} description={t('security.sessionsDesc')}>
        <div className="grid gap-4">
          <SignedInBrowsers />
          <div>
            <Button variant="outline" onClick={() => logout.mutate()} loading={logout.isPending}>
              <LogOut /> {t('auth.signOut')}
            </Button>
          </div>
        </div>
      </SettingsCard>
      <RunsCard />
    </SectionStack>
  )
}

/** What every turn may do, whatever the engine: protected secrets, the permission mode (and its sandbox). The modes the
 * active engine cannot do say so: their turns are refused, never moved to another engine. */
function RunsCard() {
  const t = useT()
  const { caps } = useActiveEngine()
  const missing = caps
    ? ['bypass', 'sandbox', 'acceptEdits', 'ask', 'default'].filter((m) => (m === 'ask' ? !caps.approvals : m === 'sandbox' ? caps.sandbox === 'none' : !caps.modes.includes(m)))
    : []
  return (
    <SettingsCard title={t('security.runs.title')} description={t('security.runs.desc')}>
      <ClaudeDefaults part="security" unsupported={caps && missing.length ? { label: caps.label, modes: missing } : undefined} />
    </SettingsCard>
  )
}
