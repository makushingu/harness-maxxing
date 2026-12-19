// Preload on opening a file preview: the media starts downloading as soon as the preview
// opens (`preload="auto"` instead of "metadata"), and for a heavy video the lighter copy Auto falls back on is asked
// for once the preview stayed open a few seconds, not after Play and a first stall. Not at once: flicking through a
// folder of heavy videos would queue one encode per video (never cancelled) and fill the server's queue.
import * as React from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { api } from '@/lib/api'
import { videoInfoKey, type VideoInfo } from './videoQuality'

const PRELOAD_DELAY_MS = 5000

export function usePreloadCopy(path: string, info: VideoInfo | undefined, enabled: boolean, version?: number | null) {
  const qc = useQueryClient()
  const asked = React.useRef<string | null>(null)
  const auto = info?.auto
  const need = enabled && auto != null && info?.qualities.find((q) => q.q === auto)?.state === 'none' ? auto : null
  React.useEffect(() => {
    // per version: a file replaced at the same path (same player) needs a copy of its own
    const key = `${path}|${version ?? ''}`
    if (need == null || asked.current === key) return
    const timer = setTimeout(() => {
      asked.current = key
      api
        .post<VideoInfo>('/api/files/video/prepare', { path, q: need })
        .then((d) => qc.setQueryData(videoInfoKey(path, version), d))
        .catch(() => undefined)
    }, PRELOAD_DELAY_MS)
    return () => clearTimeout(timer)
  }, [need, path, qc, version])
}
