import { AppWindow, ExternalLink, Maximize2 } from 'lucide-react'
import { useT } from '@/i18n'
import { cn } from '@/lib/utils'
import { Sensitive, useMask } from '@/components/ui/sensitive'
import { HtmlView } from '@/features/files/rich'
import { baseName } from './util'

/** An HTML page Claude wrote and named in its answer (an "artifact"), shown in the thread itself: the Files viewer's page,
 *  in its opaque-origin sandbox (no session, no cookie), at a fixed height so nothing moves when it loads. */
/** `link`: its claude.ai page, for a Claude artifact (Claude Code's `Artifact` tool) once published. */
export default function ArtifactEmbed({ path, onOpen, link }: { path: string; onOpen: () => void; link?: string | null }) {
  const t = useT()
  const mask = useMask()
  return (
    <div data-mx-file={path} data-testid="artifact-embed" className="flex h-[26rem] max-w-3xl flex-col overflow-hidden rounded-lg border bg-card">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs">
        <AppWindow className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium" title={mask(path)}>
          <Sensitive>{baseName(path)}</Sensitive>
        </span>
        {link && (
          <a href={link} target="_blank" rel="noopener noreferrer" className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
            <ExternalLink className="size-3.5" />
            {t('sessions.artifact.claude')}
          </a>
        )}
        <button
          type="button"
          onClick={onOpen}
          className={cn('inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted-foreground hover:bg-accent hover:text-foreground', !link && 'ml-auto')}
        >
          <Maximize2 className="size-3.5" />
          {t('sessions.open')}
        </button>
      </div>
      <HtmlView path={path} className="min-h-0" quote />
    </div>
  )
}
