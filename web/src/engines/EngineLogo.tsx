import { LogoMark } from '@/components/shell/Logo'
import { cn } from '@/lib/utils'
import { ENGINE_LOGOS } from './logoMarks'

/** The logo of the company behind an engine (Anthropic for Claude Code, OpenAI for Codex...); Maxxing Code is ours,
 *  so it wears the Harness logo. An engine without a known mark gets the initial of its name. */
export function EngineLogo({ id, label, className }: { id: string; label?: string; className?: string }) {
  if (id === 'maxxing-code') return <LogoMark className={cn('size-5', className)} />
  const mark = ENGINE_LOGOS[id]
  if (!mark) {
    return (
      <span aria-hidden className={cn('grid size-5 shrink-0 place-items-center rounded bg-muted text-[10px] font-semibold uppercase text-muted-foreground', className)}>
        {(label || id).slice(0, 1)}
      </span>
    )
  }
  return (
    <svg
      viewBox={mark.viewBox}
      fill="currentColor"
      fillRule={mark.evenodd ? 'evenodd' : undefined}
      aria-hidden
      className={cn('size-5 shrink-0', className)}
      dangerouslySetInnerHTML={{ __html: mark.svg }}
    />
  )
}
