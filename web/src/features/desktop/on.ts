// Whether the app shows the desktop of windows (Settings -> Appearance -> Layout -> Windows): the layout is picked
// and the screen is not a touch / narrow one (those keep the touch layout).
import * as React from 'react'
import { useUI } from '@/stores/ui'
import { useCompact } from '@/stores/media'

export function useDesktopOn(): boolean {
  const windows = useUI((s) => s.layout === 'windows')
  const compact = useCompact()
  return windows && !compact
}

/** Whether the page is the one in front: always, except in a window of the desktop that is not the front one. A
 *  page reads it before writing its state to the address: the address bar belongs to the front window. */
export const InFront = React.createContext(true)
export const useInFront = () => React.useContext(InFront)
