// Whether the app shows the desktop of windows (Settings -> Appearance -> Layout -> Windows): the layout is picked
// and the screen is not a touch / narrow one (those keep the touch layout).
import { useUI } from '@/stores/ui'
import { useCompact } from '@/stores/media'

export function useDesktopOn(): boolean {
  const windows = useUI((s) => s.layout === 'windows')
  const compact = useCompact()
  return windows && !compact
}
