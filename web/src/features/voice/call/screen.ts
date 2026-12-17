// Live mode of a call (docs/dev/API.md#live-mode): the voice sees a device's screen and acts on it. The pictures come
// from the server (POST /api/devices/live/<sid>/look, answered "same" when the screen did not change) about once a
// second; the voice's command lines go to POST .../act, through the same checks as Claude's device tools.
import { useQuery } from '@tanstack/react-query'
import { api, errorMessage } from '@/lib/api'

export type LiveDevice = { id: string; name: string; os: string; online: boolean; mode: string; screen: boolean }
type Look = { jpeg?: string; w: number; h: number; hash: string; same?: boolean }

const LOOK_EVERY_MS = 1000
const BACKOFF_MS = 5000

const base = (sid: string) => `/api/devices/live/${encodeURIComponent(sid)}`

/** The devices a call of this session may see and act on: online, Screen on, in Control mode. */
export function useLiveDevices(sid: string | null) {
  return useQuery({
    queryKey: ['devices', 'live', sid],
    queryFn: () => api.get<{ devices: LiveDevice[] }>(base(sid!)),
    enabled: !!sid,
    staleTime: 15_000,
    select: (d) => d.devices.filter((x) => x.online && x.screen && x.mode === 'control'),
  })
}

export const liveAct = (sid: string, device: string, commands: string, grid = 0) =>
  api.post<{ ok: boolean; done: number; said: string }>(`${base(sid)}/act`, { device, commands, grid })

/** Sends the screen to the voice until the returned function is called; `failed` once when it stops working. */
export function feedScreen(sid: string, device: string, frame: (jpeg: string, w: number, h: number) => void, failed: (m: string) => void) {
  let stopped = false
  let last = ''
  let timer = 0
  let errors = 0
  const tick = async () => {
    if (stopped) return
    const t0 = Date.now()
    let wait = LOOK_EVERY_MS
    try {
      const r = await api.post<Look>(`${base(sid)}/look`, { device, last })
      errors = 0
      if (!stopped && r.jpeg) {
        last = r.hash
        frame(r.jpeg, r.w, r.h)
      }
    } catch (e) {
      if (++errors === 3) failed(errorMessage(e)) // said once, it keeps trying (the device may come back)
      wait = BACKOFF_MS
    }
    if (!stopped) timer = window.setTimeout(() => void tick(), Math.max(100, wait - (Date.now() - t0)))
  }
  void tick()
  return () => {
    stopped = true
    window.clearTimeout(timer)
  }
}
