// The screen of the Harness Browser (browser.display(), no setting): Chromium with a real window on a virtual screen of
// the server, watched and taken over with noVNC. `maxxing browser setup` installs it with the browser; a server that
// lacks it (an install of before, a failed package) runs the browser headless with the live view, and this card offers
// to install it. Nothing is shown once it is there.
import { MonitorPlay } from 'lucide-react'
import { useT } from '@/i18n'
import { useBrowserSetup, useBrowserStatus } from '@/lib/queries'
import { Button } from '@/components/ui'

export function ScreenSetup() {
  const t = useT()
  const { data: st } = useBrowserStatus(true, 3000)
  const setup = useBrowserSetup()
  if (!st || !st.available.ok || !st.vnc || st.vnc.ok) return null
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-warning/35 bg-warning/8 p-3 text-[13px]" data-testid="browser-vnc-missing">
      <MonitorPlay className="size-4 shrink-0 text-warning" />
      <span className="grid min-w-0 flex-1 gap-0.5">
        <span className="font-medium">{t('browser.screen.title')}</span>
        <span className="text-muted-foreground">{st.setup.running ? t('browser.screen.installing') : t('browser.screen.desc', { list: st.vnc.missing.join(', ') })}</span>
        {(st.setup.error || st.setup.screen_error) && <span className="text-destructive">{st.setup.error || st.setup.screen_error}</span>}
      </span>
      <Button size="sm" loading={st.setup.running || setup.isPending} onClick={() => setup.mutate({})} data-testid="browser-vnc-install">
        {t('browser.screen.install')}
      </Button>
    </div>
  )
}
