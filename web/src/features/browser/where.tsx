// Where a browser window is: its profile (a project's emoji and colour, its name) and who uses it (a session, an
// agent). Shown around the window (a frame of the project's colour) and in its bar, so the person always sees which
// profile, so which sign-ins, they are in.
import * as React from 'react'
import { useT } from '@/i18n'
import { useBrowserStatus, useWorkspace } from '@/lib/queries'
import { parse } from '@/features/pcolor/colors'
import { cn } from '@/lib/utils'
import { Sensitive } from '@/components/ui'
import { profileName } from './profiles'

export type ProfileLook = { name: string; emoji: string; /** a CSS colour, "" = the theme's */ color: string }

/** The look of a profile: its project's emoji and colour (General and the others: the theme's colour). */
export function useProfileLook(pid: string | undefined): ProfileLook | null {
  const { data: st } = useBrowserStatus(!!pid)
  const { data: ws } = useWorkspace()
  const t = useT()
  return React.useMemo(() => {
    const p = st?.profiles.find((x) => x.id === pid)
    if (!p) return null
    const proj = p.project ? ws?.projects.find((x) => `projects/${x.name}` === p.project || x.path === p.project) : undefined
    const c = parse(proj?.color || '')
    return { name: profileName(p, t), emoji: proj?.emoji || '', color: c ? `oklch(0.68 ${c.c} ${c.h})` : '' }
  }, [st?.profiles, ws?.projects, pid, t])
}

/** The frame of a window, in its profile's colour (drawn over the window's edge, never taking room). */
export function ProfileFrame({ look }: { look: ProfileLook | null }) {
  if (!look) return null
  return (
    <div
      aria-hidden
      className="pointer-events-none absolute inset-0 z-30 rounded-[inherit]"
      style={{ boxShadow: `inset 0 0 0 2px ${look.color || 'var(--color-primary)'}` }}
      data-testid="browser-frame"
    />
  )
}

/** "🛍 Shop · Writing the post": the profile, then who uses this browser (both masked in presentation mode). */
export function ProfileTag({ look, who, fallback, className }: { look: ProfileLook | null; who?: string; fallback: string; className?: string }) {
  return (
    <span className={cn('flex min-w-0 items-center gap-1.5 text-[13px]', className)} data-testid="browser-where">
      {look ? (
        <span className="inline-flex shrink-0 items-center gap-1.5 rounded-full px-2 py-0.5 font-medium" style={{ background: `color-mix(in oklab, ${look.color || 'var(--color-primary)'} 18%, transparent)` }}>
          {look.emoji ? <span className="leading-none">{look.emoji}</span> : <span className="size-2 rounded-full" style={{ background: look.color || 'var(--color-primary)' }} />}
          <span className="max-w-40 truncate">
            <Sensitive length={8}>{look.name}</Sensitive>
          </span>
        </span>
      ) : (
        <span className="truncate font-medium">
          {who ? <Sensitive length={10}>{fallback}</Sensitive> : fallback}
        </span>
      )}
      {who && look && (
        <span className="min-w-0 truncate text-muted-foreground">
          <Sensitive length={10}>{who}</Sensitive>
        </span>
      )}
    </span>
  )
}
