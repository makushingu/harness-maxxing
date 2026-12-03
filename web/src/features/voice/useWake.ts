// The wake word of a message box (call/wake.ts): listens while `on`, the tab is visible and the microphone was
// already allowed (never a permission prompt out of the blue), after the first click or key of the page (a browser
// starts no audio before). A server refusal (wake word turned off, local Whisper missing) stops it with one message.
import * as React from 'react'
import { WakeListener, type WakeHit } from './call/wake'

async function micAllowed(): Promise<boolean> {
  try {
    const p = await navigator.permissions.query({ name: 'microphone' as PermissionName })
    return p.state === 'granted'
  } catch {
    return false // a browser that cannot tell: the owner starts the voice mode by hand once
  }
}

export function useWakeWord(on: boolean, language: string | undefined, onWake: (hit: WakeHit) => void, onError: (message: string) => void) {
  const cb = React.useRef({ onWake, onError })
  cb.current = { onWake, onError }
  const [visible, setVisible] = React.useState(() => typeof document === 'undefined' || document.visibilityState === 'visible')
  const [active, setActive] = React.useState(() => !!navigator.userActivation?.hasBeenActive)
  const [failed, setFailed] = React.useState(false)
  React.useEffect(() => {
    const v = () => setVisible(document.visibilityState === 'visible')
    document.addEventListener('visibilitychange', v)
    return () => document.removeEventListener('visibilitychange', v)
  }, [])
  React.useEffect(() => {
    if (active) return
    const go = () => setActive(true)
    window.addEventListener('pointerdown', go, { once: true })
    window.addEventListener('keydown', go, { once: true })
    return () => {
      window.removeEventListener('pointerdown', go)
      window.removeEventListener('keydown', go)
    }
  }, [active])
  React.useEffect(() => {
    if (!on) setFailed(false) // turned off and on again: it may listen again
  }, [on])
  React.useEffect(() => {
    if (!on || !visible || !active || failed) return
    let l: WakeListener | null = null
    let gone = false
    void (async () => {
      if (!(await micAllowed()) || gone) return
      l = new WakeListener(
        language,
        (hit) => cb.current.onWake(hit),
        (message) => {
          setFailed(true)
          cb.current.onError(message)
        },
      )
      await l.start().catch(() => setFailed(true))
      if (gone) l.stop()
    })()
    return () => {
      gone = true
      l?.stop()
    }
  }, [on, visible, active, failed, language])
}
