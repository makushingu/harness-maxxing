// Folding / unfolding a project or a topic of the sessions tree (and the projects of the Agents page): the group
// keeps mounted while its height goes to 0 (or from 0 to its height) and it fades, 220 ms, ease-in-out. The end
// state is held (fill) until React drops the group, so no frame shows it back at full height (the flash); a click
// during the motion starts from the height reached. No motion on the first render nor with reduced motion.
import * as React from 'react'

const EASE = 'cubic-bezier(0.4, 0, 0.2, 1)'

export function useFold(open: boolean): [boolean, React.RefObject<HTMLDivElement | null>] {
  const [shown, setShown] = React.useState(open)
  const ref = React.useRef<HTMLDivElement | null>(null)
  const anim = React.useRef<Animation | null>(null)
  const first = React.useRef(true)
  React.useLayoutEffect(() => {
    const el = ref.current
    const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches
    if (first.current) {
      first.current = false
      if (!open) setShown(false)
      return
    }
    if (open) setShown(true)
    if (!el || !el.animate || reduced) {
      if (!open) setShown(false)
      return
    }
    // where the group stands now (mid-motion when the user clicks again)
    const from = el.getBoundingClientRect().height
    const fromOp = anim.current ? +getComputedStyle(el).opacity : open ? 0 : 1
    anim.current?.cancel()
    el.style.overflow = 'hidden'
    const full = open ? el.scrollHeight : 0
    const a = el.animate(
      [
        { height: `${open && !anim.current ? 0 : from}px`, opacity: fromOp },
        { height: `${full}px`, opacity: open ? 1 : 0 },
      ],
      { duration: 220, easing: EASE, fill: 'forwards' },
    )
    anim.current = a
    a.onfinish = () => {
      if (anim.current !== a) return
      anim.current = null
      if (open) {
        a.cancel()
        el.style.overflow = ''
      } else setShown(false) // the group unmounts: the held end state goes with it
    }
  }, [open])
  // Unfolding mounts the group in the same commit (shown follows open), so the effect above finds it in `ref`.
  React.useEffect(() => () => anim.current?.cancel(), [])
  return [open || shown, ref]
}
