// Whether this document shows the desktop of windows (Settings -> Appearance -> Layout -> Windows): the layout is
// picked, the screen is not a touch / narrow one (those keep the touch layout), and this document is not itself a
// window of a desktop.
import { useUI } from '@/stores/ui'
import { isCompact, useCompact } from '@/stores/media'
import { framed } from './frame'

export const desktopOn = () => useUI.getState().layout === 'windows' && !isCompact() && !framed()

export function useDesktopOn(): boolean {
  const windows = useUI((s) => s.layout === 'windows')
  const compact = useCompact()
  return windows && !compact && !framed()
}
