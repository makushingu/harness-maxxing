// The human-like driving (browser.human, a profile's own `human`; server: browser/human.py): Claude's tools stay the
// same (click, hover, drag, fill, type_text), but the server does them the way a person's hand does - the pointer
// travels along a curve and lands somewhere in the element, a click is a press held a moment, an element out of sight
// is reached with the wheel, text is typed key by key. Slower, and nothing more for Claude to say or read.
// HumanChoice = the choice for every profile (Settings -> Browser); ProfileHuman = one profile's own choice.
import * as React from 'react'
import { useT } from '@/i18n'
import { useBrowserStatus, useSaveBrowserProfile, useSaveBrowserSettings } from '@/lib/queries'
import type { BrowserProfile } from '@/lib/types'
import { Label, Select } from '@/components/ui'

export function HumanChoice() {
  const t = useT()
  const { data: st } = useBrowserStatus()
  const save = useSaveBrowserSettings()
  if (!st || !st.settings.human) return null // a server without the human-like driving
  return (
    <div className="grid gap-1.5" data-testid="browser-human">
      <Label htmlFor="br-human" className="sr-only">{t('browser.human.label')}</Label>
      <Select
        id="br-human"
        value={st.settings.human}
        onValueChange={(x) => save.mutate({ human: x as 'on' | 'off' })}
        options={[
          { value: 'off', label: t('browser.human.off') },
          { value: 'on', label: t('browser.human.on') },
        ]}
      />
      <p className="text-[12px] text-muted-foreground">{t(st.settings.human === 'on' ? 'browser.human.onHint' : 'browser.human.offHint')}</p>
    </div>
  )
}

export function ProfileHuman({ profile }: { profile: BrowserProfile }) {
  const t = useT()
  const { data: st } = useBrowserStatus()
  const save = useSaveBrowserProfile()
  const [err, setErr] = React.useState<string | null>(null)
  if (!st?.settings.human) return null // a server without the human-like driving
  const general = t(st.settings.human === 'on' ? 'browser.human.onShort' : 'browser.human.offShort')
  return (
    <div className="grid gap-1.5" data-testid="browser-profile-human">
      <Label htmlFor="pr-human">{t('browser.human.label')}</Label>
      <Select
        id="pr-human"
        value={profile.human || 'inherit'}
        onValueChange={(x) =>
          save.mutate({ id: profile.id, human: x === 'inherit' ? '' : (x as 'on' | 'off') }, { onSuccess: () => setErr(null), onError: (e) => setErr(e instanceof Error ? e.message : String(e)) })
        }
        options={[
          { value: 'inherit', label: t('browser.human.inherit', { name: general }) },
          { value: 'off', label: t('browser.human.off') },
          { value: 'on', label: t('browser.human.on') },
        ]}
      />
      {err && <p className="text-[12px] text-destructive">{err}</p>}
    </div>
  )
}
