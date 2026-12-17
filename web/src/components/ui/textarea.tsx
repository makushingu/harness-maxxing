import * as React from 'react'
import { cn } from '@/lib/utils'
import { inputBase } from './input'

type Props = React.ComponentProps<'textarea'> & {
  /** Grow with content between minRows and maxRows (default true). */
  autosize?: boolean
  minRows?: number
  maxRows?: number
}

export function Textarea({ className, autosize = true, minRows = 3, maxRows = 16, onChange, style, ref, ...props }: Props) {
  const inner = React.useRef<HTMLTextAreaElement | null>(null)
  const setRef = (el: HTMLTextAreaElement | null) => {
    inner.current = el
    if (typeof ref === 'function') ref(el)
    else if (ref) (ref as React.RefObject<HTMLTextAreaElement | null>).current = el
  }
  const resize = React.useCallback(() => {
    const el = inner.current
    if (!el || !autosize) return
    const cs = getComputedStyle(el)
    const line = parseFloat(cs.lineHeight) || 20
    const pad = parseFloat(cs.paddingTop) + parseFloat(cs.paddingBottom) + parseFloat(cs.borderTopWidth) + parseFloat(cs.borderBottomWidth)
    // Empty: its height is known without measuring. Measuring (height auto, then scrollHeight) forces a layout of
    // the whole page, and a layout change of the sessions strip runs this for every open composer at once.
    if (!el.value) {
      el.style.height = `${minRows * line + pad}px`
      el.style.overflowY = 'hidden'
      return
    }
    // Measuring collapses the box for an instant: its parent keeps its height meanwhile, or everything around moves
    // (a conversation above it is clamped up and lets go of the bottom: the last message slips under a full box).
    const box = el.parentElement
    if (box) box.style.minHeight = `${box.offsetHeight}px`
    el.style.height = 'auto'
    const h = Math.min(Math.max(el.scrollHeight, minRows * line + pad), maxRows * line + pad)
    el.style.height = `${h}px`
    if (box) box.style.minHeight = ''
    el.style.overflowY = el.scrollHeight > h ? 'auto' : 'hidden'
  }, [autosize, minRows, maxRows])
  React.useLayoutEffect(resize, [resize, props.value])
  // Narrower (a column shrinks, the window resizes): the same text takes more lines - measured again on a width change
  // only (its own height changes come from resize itself)
  React.useEffect(() => {
    const el = inner.current
    if (!el || !autosize || typeof ResizeObserver === 'undefined') return
    let width = el.clientWidth
    const ro = new ResizeObserver(() => {
      if (el.clientWidth === width) return
      width = el.clientWidth
      if (el.value) resize()
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [autosize, resize])
  return (
    <textarea
      ref={setRef}
      rows={minRows}
      className={cn(inputBase, 'block resize-none py-2 leading-relaxed', className)}
      style={style}
      onChange={(e) => {
        onChange?.(e)
        // controlled: the layout effect on `value` resizes once - not here a second time (5 layouts per key)
        if (props.value === undefined) resize()
      }}
      {...props}
    />
  )
}
