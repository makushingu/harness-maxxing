// Preload on opening a file preview: the media starts downloading as soon as the preview
// opens (`preload="auto"` instead of "metadata"), and for a heavy video the lighter copy Auto falls back on is made at
// once, not after Play and a first stall.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import type { VideoInfo } from './videoQuality'

export function usePreloadCopy(path: string, info: VideoInfo | undefined, enabled: boolean) {
  const qc = useQueryClient()
  const asked = React.useRef<string | null>(null)
  React.useEffect(() => {
    if (!enabled || !info || info.auto == null || asked.current === path) return
    const st = info.qualities.find((q) => q.q === info.auto)?.state
    if (st !== 'none') return
    asked.current = path
    api
      .post<VideoInfo>('/api/files/video/prepare', { path, q: info.auto })
      .then((d) => qc.setQueryData(['files', 'video', path], d))
      .catch(() => undefined)
  }, [enabled, info, path, qc])
}
