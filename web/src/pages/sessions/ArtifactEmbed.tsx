import * as React from 'react'
import { AppWindow, Maximize2 } from 'lucide-react'
import { useT } from '@/i18n'
import { HtmlView } from '@/features/files/rich'
import { baseName } from './util'

/** An HTML page Claude wrote and named in its answer (an "artifact"), shown in the thread itself: the Files viewer's page,
 *  in its opaque-origin sandbox (no session, no cookie), at a fixed height so nothing moves when it loads. */
export default function ArtifactEmbed({ path, onOpen }: { path: string; onOpen: () => void }) {
  const t = useT()
  return (
    <div data-mx-file={path} data-testid="artifact-embed" className="flex h-[26rem] max-w-3xl flex-col overflow-hidden rounded-lg border bg-card">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-1.5 text-xs">
        <AppWindow className="size-3.5 shrink-0 text-muted-foreground" />
        <span className="truncate font-medium" title={path}>
          {baseName(path)}
        </span>
        <button type="button" onClick={onOpen} className="ml-auto inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-muted-foreground hover:bg-accent hover:text-foreground">
          <Maximize2 className="size-3.5" />
          {t('sessions.open')}
        </button>
      </div>
      <HtmlView path={path} className="min-h-0" />
    </div>
  )
}
