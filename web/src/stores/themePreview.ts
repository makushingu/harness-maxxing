// A community theme tried without installing it (Settings -> Community -> Try). Kept in memory only, apart from the
// persisted UI store: nothing is written, a reload ends the trial, and the theme in use (useUI.customTheme, kept
// up to date by useThemeSync) is never touched. bindUIToDocument paints it over the theme in use.
import { create } from 'zustand'
import type { ThemeLook } from '@/lib/themes'
import { useUI } from '@/stores/ui'

interface ThemePreviewState {
  /** The tried theme: its listing (slug, title) and its look, values only (no image, no advanced CSS). */
  trial: { slug: string; title: string; look: ThemeLook } | null
  /** A listing the owner chose to install from the bar: Community opens its check once, then clears it. */
  install: string | null
  start: (trial: NonNullable<ThemePreviewState['trial']>) => void
  stop: (install?: boolean) => void
  clearInstall: () => void
}

export const useThemePreview = create<ThemePreviewState>()((set) => ({
  trial: null,
  install: null,
  start: (trial) => set({ trial, install: null }),
  stop: (install = false) => set((s) => ({ trial: null, install: install && s.trial ? s.trial.slug : null })),
  clearInstall: () => set({ install: null }),
}))

/** The theme on screen: the one being tried, else the one in use (what bindUIToDocument paints). */
export function useShownTheme(): ThemeLook | null {
  const trial = useThemePreview((s) => s.trial?.look ?? null)
  const used = useUI((s) => s.customTheme)
  return trial ?? used
}
