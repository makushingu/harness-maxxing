import * as React from 'react'
import { useNavigate } from 'react-router'
import { Download, Paintbrush, X } from 'lucide-react'
import { useT } from '@/i18n'
import { Button } from '@/components/ui'
import { useThemePreview } from '@/stores/themePreview'

/**
 * Pill under the header of every page while a community theme is tried (Settings -> Community -> Try): the theme is
 * painted over the interface, nothing is installed. Stop puts the theme in use back; Install opens its check.
 */
export function ThemeTrialBar() {
  const t = useT()
  const nav = useNavigate()
  const trial = useThemePreview((s) => s.trial)
  React.useEffect(() => {
    if (!trial) return
    const onKey = (e: KeyboardEvent) => {
      // an Escape that closed a dialog, a menu or the command palette (prevented) or that was typed in a field is theirs
      const field = e.target instanceof HTMLElement && (e.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName))
      if (e.key === 'Escape' && !e.defaultPrevented && !field) useThemePreview.getState().stop()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [trial])
  if (!trial) return null
  return (
    <div role="region" aria-label={t('trial.region')} data-testid="theme-trial-bar" className="pointer-events-none fixed inset-x-0 top-[calc(var(--safe-top,0px)+var(--header-h,56px)+8px)] z-40 flex justify-center px-3">
      <div className="pointer-events-auto flex max-w-full items-center gap-2 rounded-full border bg-popover py-1.5 pr-1.5 pl-3.5 text-[13px] text-popover-foreground shadow-pop">
        <Paintbrush className="size-3.5 shrink-0 text-primary" />
        <span role="status" aria-live="polite" className="min-w-0 truncate font-medium">{t('trial.trying', { name: trial.title })}</span>
        <Button size="sm" variant="ghost" className="rounded-full pointer-coarse:min-h-10" onClick={() => useThemePreview.getState().stop()}>
          <X /> <span className="max-sm:sr-only">{t('trial.stop')}</span>
        </Button>
        <Button size="sm" className="rounded-full pointer-coarse:min-h-10" onClick={() => { useThemePreview.getState().stop(true); nav('/settings/community') }}>
          <Download /> {t('trial.install')}
        </Button>
      </div>
    </div>
  )
}
