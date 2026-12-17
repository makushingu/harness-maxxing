// How the browsers are shown (browser.display, a profile's own display): "stream" = Chromium without a window, watched
// with the Harness live view; "vnc" = Chromium with a real window on a virtual screen of the server, watched with noVNC
// (browser/vnc.py). Same profiles, sign-ins, connections, tools and limits (memory, sleep, profiles at once) either
// way. DisplayChoice = the choice for every profile (Settings -> Browser), with what this server lacks for noVNC and
// its install; ProfileDisplay = one profile's own choice (bottom of its page).
import * as React from 'react'
import { useT } from '@/i18n'
import { useBrowserSetup, useBrowserStatus, useSaveBrowserProfile, useSaveBrowserSettings } from '@/lib/queries'
import type { BrowserDisplay, BrowserProfile } from '@/lib/types'
import { Button, Label, Select } from '@/components/ui'

function Missing() {
  const t = useT()
  const { data: st } = useBrowserStatus(true, 3000)
  const setup = useBrowserSetup()
  if (!st || !st.vnc || st.vnc.ok) return null
  return (
    <div className="flex flex-wrap items-center gap-2 text-[12px] text-muted-foreground" data-testid="browser-vnc-missing">
      <span className="min-w-0 flex-1">{st.setup.running ? t('browser.display.installing') : t('browser.display.missing', { list: st.vnc.missing.join(', ') })}</span>
      <Button size="sm" variant="outline" loading={st.setup.running || setup.isPending} onClick={() => setup.mutate({ vnc: true })} data-testid="browser-vnc-install">
        {t('browser.display.install')}
      </Button>
      {st.setup.error && <span className="w-full text-destructive">{st.setup.error}</span>}
    </div>
  )
}

export function DisplayChoice() {
  const t = useT()
  const { data: st } = useBrowserStatus()
  const save = useSaveBrowserSettings()
  if (!st || !st.settings.display) return null // a server without the noVNC display
  const cur = st.settings.display
  return (
    <div className="grid gap-1.5" data-testid="browser-display">
      <Label htmlFor="br-display" className="sr-only">{t('browser.display.label')}</Label>
      <Select
        id="br-display"
        value={cur}
        onValueChange={(x) => save.mutate({ display: x as BrowserDisplay })}
        options={[
          { value: 'stream', label: t('browser.display.stream') },
          { value: 'vnc', label: t('browser.display.vnc') },
        ]}
      />
      <p className="text-[12px] text-muted-foreground">{t(cur === 'vnc' ? 'browser.display.vncHint' : 'browser.display.streamHint')}</p>
      <p className="text-[12px] text-muted-foreground">{t('browser.display.same')}</p>
      {(cur === 'vnc' || st.profiles.some((p) => p.display === 'vnc')) && <Missing />}
    </div>
  )
}

export function ProfileDisplay({ profile }: { profile: BrowserProfile }) {
  const t = useT()
  const { data: st } = useBrowserStatus()
  const save = useSaveBrowserProfile()
  const [err, setErr] = React.useState<string | null>(null)
  const general = st?.settings.display === 'vnc' ? t('browser.vnc.badge') : t('browser.display.standard')
  const shown = profile.display || st?.settings.display || 'stream'
  if (!st?.settings.display) return null // a server without the noVNC display
  return (
    <div className="grid gap-1.5" data-testid="browser-profile-display">
      <Label htmlFor="pr-display">{t('browser.display.label')}</Label>
      <Select
        id="pr-display"
        value={profile.display || 'inherit'}
        onValueChange={(x) =>
          save.mutate({ id: profile.id, display: x === 'inherit' ? '' : (x as BrowserDisplay) }, { onSuccess: () => setErr(null), onError: (e) => setErr(e instanceof Error ? e.message : String(e)) })
        }
        options={[
          { value: 'inherit', label: t('browser.display.inherit', { name: general }) },
          { value: 'stream', label: t('browser.display.stream') },
          { value: 'vnc', label: t('browser.display.vnc') },
        ]}
      />
      <p className="text-[12px] text-muted-foreground">{t(shown === 'vnc' ? 'browser.display.vncHint' : 'browser.display.streamHint')} {t('browser.display.restart')}</p>
      {err && <p className="text-[12px] text-destructive">{err}</p>}
      {shown === 'vnc' && <Missing />}
    </div>
  )
}
