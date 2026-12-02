// Project colors: one color per project in the sessions sidebar (idea and first version: g0shtj0sh, PR #192).
import * as React from 'react'
import { useQuery } from '@tanstack/react-query'
import { workspaceQuery } from '@/lib/queries/workspace'
import { pcVars } from './store'

export { ColorPickerHost, openColorPicker } from './ColorPicker'
export { ProjectStyleSub } from './StyleMenu'
export { nearestAccent } from './colors'
export { ProjectColorsRows } from './SettingsRows'
export { pcGroup, pcVars, usePc } from './store'

/** CSS variables of the color of the project a session path belongs to ("" path = none). */
export function useProjectColorOf(path: string): React.CSSProperties | undefined {
  const name = /^projects\/([^/]+)/.exec(path)?.[1] ?? ''
  const { data } = useQuery({ ...workspaceQuery(), enabled: !!name, select: (d) => d.projects.find((p) => p.name === name)?.color || '' })
  return React.useMemo(() => (name ? pcVars(data) : undefined), [name, data])
}
