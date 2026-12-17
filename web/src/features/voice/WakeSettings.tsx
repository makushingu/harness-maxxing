// Settings -> Voice -> Voice mode -> Wake word (server wake.py, off by default): a phrase of the owner's choice that
// starts the voice mode of the open session, heard by the local Whisper of this server only.
import * as React from 'react'
import { Link } from 'react-router'
import { useT } from '@/i18n'
import { Button, Input, Switch, toast } from '@/components/ui'
import { errorMessage } from '@/lib/api'
import { Callout, SettingRow } from '@/features/common'
import { useCallSettings, type CallStatus } from './call/api'
import { openMic } from './mic'

export function WakeSettings({ st }: { st: CallStatus }) {
  const t = useT()
  const save = useCallSettings()
  const s = st.settings
  const [phrase, setPhrase] = React.useState(s.wake_phrase)
  React.useEffect(() => setPhrase(s.wake_phrase), [s.wake_phrase])
  const ready = !!st.wake?.ready
  const changed = phrase.trim() !== s.wake_phrase
  const keep = () => {
    if (changed) save.mutate({ wake_phrase: phrase.trim(), ...(phrase.trim() ? {} : { wake: false }) })
  }
  const turn = async (on: boolean) => {
    if (on) {
      try {
        // asked now (a click): the page never asks for the microphone by itself later
        const m = await openMic()
        m.getTracks().forEach((tr) => tr.stop())
      } catch (e) {
        toast.error(t('vmode.wake.mic'), errorMessage(e))
        return
      }
    }
    // off: the switch alone (a phrase being typed, maybe invalid, must not make the server refuse it)
    save.mutate(on ? { wake: true, ...(changed ? { wake_phrase: phrase.trim() } : {}) } : { wake: false })
  }
  return (
    <div className="grid gap-3 border-t pt-4" data-testid="vmode-wake">
      <SettingRow label={t('vmode.wake.title')} description={t('vmode.wake.desc')} htmlFor="vmode-wake">
        <Switch id="vmode-wake" checked={s.wake} disabled={!ready || (!s.wake && !phrase.trim()) || save.isPending} onCheckedChange={(v) => void turn(v === true)} />
      </SettingRow>
      <SettingRow label={t('vmode.wake.phrase')} description={t('vmode.wake.phraseDesc')} htmlFor="vmode-wake-phrase">
        <div className="flex items-center gap-2">
          <Input
            id="vmode-wake-phrase"
            className="w-56"
            value={phrase}
            maxLength={40}
            placeholder={t('vmode.wake.placeholder')}
            onChange={(e) => setPhrase(e.target.value)}
            onBlur={keep}
            onKeyDown={(e) => {
              if (e.key === 'Enter') keep()
            }}
            data-testid="vmode-wake-phrase"
          />
          {changed && (
            <Button size="sm" variant="secondary" onClick={keep} loading={save.isPending}>
              {t('common.save')}
            </Button>
          )}
        </div>
      </SettingRow>
      {!ready && (
        <Callout tone="info" title={t('vmode.wake.needWhisper')}>
          {t('vmode.wake.needWhisperDesc')} <Link to="/settings/voice" className="underline">{t('vmode.wake.voiceLink')}</Link>
        </Callout>
      )}
      {save.isError && <p className="text-xs text-destructive">{errorMessage(save.error)}</p>}
    </div>
  )
}
