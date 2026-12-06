// Topic picker of a new session: the projects as in the sessions sidebar (their emoji, and their color card when
// project colors are on), their topics below, searchable.
import * as React from 'react'
import { Command as Cmdk } from 'cmdk'
import { Check, ChevronsUpDown, Hash } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { pcVars } from '@/features/pcolor'
import type { WorkspaceTree } from '@/lib/types'

export function TopicPicker({ id, ws, value, onChange, fmt = (x) => x }: { id?: string; ws: WorkspaceTree | undefined; value: string; onChange: (path: string) => void; fmt?: (label: string) => string }) {
  const t = useT()
  const [open, setOpen] = React.useState(false)
  const projects = (ws?.projects || []).filter((p) => p.topics.length)
  const project = projects.find((p) => p.topics.some((tp) => tp.path === value))
  const topic = project?.topics.find((tp) => tp.path === value)
  const style = pcVars(project?.color)
  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <button
          id={id}
          type="button"
          role="combobox"
          aria-expanded={open}
          className={cn(
            'flex h-9 w-full min-w-0 items-center gap-2 rounded-md border border-input bg-transparent px-3 text-left text-sm shadow-xs outline-none focus-visible:border-ring focus-visible:ring-[3px] focus-visible:ring-ring/25 max-md:h-11 max-md:text-base dark:bg-input/30',
            !topic && 'text-muted-foreground',
          )}
        >
          {project && topic ? (
            <span className="flex min-w-0 flex-1 items-center gap-1.5" style={style}>
              {style && <span className="pc-dot size-2.5 shrink-0 rounded-full [html:not([data-pc])_&]:hidden" />}
              <span className="truncate font-medium">{fmt(`${project.emoji ? project.emoji + ' ' : ''}${project.name}`)}</span>
              <span className="text-muted-foreground">/</span>
              <Hash className="size-3.5 shrink-0 text-muted-foreground" />
              <span className="truncate">{fmt(topic.name)}</span>
            </span>
          ) : (
            <span className="flex-1 truncate">{t('sessions.new.pickTopic')}</span>
          )}
          <ChevronsUpDown className="size-4 shrink-0 opacity-50" />
        </button>
      </PopoverTrigger>
      <PopoverContent sheet className="w-[var(--radix-popover-trigger-width)] min-w-72 p-0" align="start">
        <Cmdk loop>
          <Cmdk.Input placeholder={t('common.search')} className="h-10 w-full border-b bg-transparent px-3 text-sm outline-none placeholder:text-muted-foreground max-md:h-12 max-md:text-base" />
          <Cmdk.List className="max-h-80 overflow-y-auto p-1.5">
            <Cmdk.Empty className="py-6 text-center text-sm text-muted-foreground">{t('common.noResults')}</Cmdk.Empty>
            {projects.map((p) => {
              const pc = pcVars(p.color)
              return (
                <Cmdk.Group
                  key={p.name}
                  {...(pc ? { 'data-pc-group': '', style: pc } : {})}
                  aria-expanded="true"
                  className="mb-1 [&_[cmdk-group-heading]]:select-none"
                  heading={
                    <div data-pc-lvl="p" className="mx-cap flex h-7 items-center gap-1.5 px-2 text-[13px] font-semibold">
                      {fmt(`${p.emoji ? p.emoji + ' ' : ''}${p.name}`)}
                    </div>
                  }
                >
                  {p.topics.map((tp) => (
                    <Cmdk.Item
                      key={tp.path}
                      value={`${p.name} ${tp.name} ${tp.path}`}
                      onSelect={() => {
                        onChange(tp.path)
                        setOpen(false)
                      }}
                      data-pc-lvl="t"
                      className="mx-1 flex h-8 cursor-default items-center gap-1.5 rounded-md px-2 text-sm outline-none data-[selected=true]:bg-accent max-md:h-11"
                    >
                      <Hash className="size-3.5 shrink-0 text-muted-foreground" />
                      <span className="mx-cap flex-1 truncate">{fmt(tp.name)}</span>
                      {tp.path === value && <Check className="size-4 shrink-0" />}
                    </Cmdk.Item>
                  ))}
                </Cmdk.Group>
              )
            })}
          </Cmdk.List>
        </Cmdk>
      </PopoverContent>
    </Popover>
  )
}
