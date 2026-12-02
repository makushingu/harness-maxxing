// One widget of the dashboard as a card: its title line (icon, title, state, age, refresh) over its content (native
// blocks, or an extension's HTML frame). Drawn by the home page's grid and by the desktop of the Windows layout
// (features/desktop: the same card, in a box of its own).
import * as React from 'react'
import { ExternalLink, RefreshCw, TriangleAlert } from 'lucide-react'
import { useRefreshWidget } from '@/lib/queries'
import { fmtRelative } from '@/lib/format'
import type { Widget } from '@/lib/types'
import { cn } from '@/lib/utils'
import { useLang, useT } from '@/i18n'
import { Button, Card, NamedIcon, SkeletonText, Spinner, StatusDot, Tooltip } from '@/components/ui'
import { ErrorBoundary } from '@/components/ui/error-boundary'
import { reducedMotion } from '@/lib/presence'
import { BlockView, InView, SmartLink } from './blocks'
import { HtmlWidget } from './HtmlWidget'

// Memoised: a feed or layout refetch only re-renders the cards whose data changed (patched widgets keep identity).
/** True until the element has been on screen once: a card below the fold keeps its entrance (and its charts',
 *  timeline's, numbers') for the moment it scrolls into view, instead of playing it unseen at load. */
function useWaitForView(ref: React.RefObject<HTMLElement | null>): boolean {
  const [wait, setWait] = React.useState(true)
  React.useLayoutEffect(() => {
    const el = ref.current
    if (!el || typeof IntersectionObserver === 'undefined' || reducedMotion()) return setWait(false)
    const r = el.getBoundingClientRect()
    if (r.top < window.innerHeight && r.bottom > 0) return setWait(false) // on screen at once: no pause at all
    const io = new IntersectionObserver((es) => es.some((e) => e.isIntersecting) && (setWait(false), io.disconnect()), { rootMargin: '0px 0px -8% 0px' })
    io.observe(el)
    return () => io.disconnect()
  }, [ref])
  return wait
}

export type WidgetCardProps = {
  w: Widget
  index: number
  className?: string
  /** the title line is a handle (the home page: move the widget; the desktop: move its box) */
  onHeadPointerDown?: (e: React.PointerEvent<HTMLDivElement>) => void
  /** more buttons at the end of the title line (edit mode, the desktop's "take away") */
  tools?: React.ReactNode
  /** the card fills the box it is given and its content scrolls in it (the desktop) */
  fill?: boolean
}

export const WidgetCard = React.memo(function WidgetCard({ w, index, className, onHeadPointerDown, tools, fill }: WidgetCardProps) {
  const t = useT()
  const lang = useLang()
  const refresh = useRefreshWidget()
  const card = w.card
  const cardRef = React.useRef<HTMLDivElement>(null)
  const wait = useWaitForView(cardRef)
  return (
    <InView.Provider value={!wait}>
    {/* Widgets arrive one after the other (32 ms apart, capped so a long dashboard is complete in ~0.5 s). */}
    <Card ref={cardRef} className={cn('mx-card-in min-w-0 gap-0 overflow-hidden', wait && 'mx-wait', fill && 'h-full', className)} style={{ '--i': Math.min(index, 6) } as React.CSSProperties}>
      <div className={cn('flex h-12 shrink-0 items-center gap-2.5 px-[var(--pad-card)] pt-1', onHeadPointerDown && 'select-none pointer-fine:cursor-grab pointer-fine:active:cursor-grabbing')} onPointerDown={onHeadPointerDown} data-widget-head>
        <NamedIcon name={w.icon} className="size-4 text-muted-foreground" />
        <h2 className="min-w-0 flex-1 truncate text-sm font-medium">{card?.title || w.title}</h2>
        {card?.status && card.status !== 'ok' && <StatusDot tone={card.status} label={card.status} />}
        {card?.updated && (
          // keyed by the update: the time fades in again each time the card gets fresh data
          <span key={card.updated} className="mx-fade text-[11px] text-muted-foreground tabular-nums max-sm:hidden" title={new Date(card.updated * 1000).toLocaleString(lang)}>
            {fmtRelative(card.updated, lang)}
          </span>
        )}
        {tools}
        <Tooltip content={t('dash.refresh')}>
          <Button variant="ghost" size="icon-sm" className="-mr-2 size-7 text-muted-foreground" onClick={() => refresh.mutate(w.id)} disabled={refresh.isPending} aria-label={`${t('dash.refresh')} ${w.title}`}>
            {refresh.isPending ? <Spinner className="size-3.5" /> : <RefreshCw className="size-3.5" />}
          </Button>
        </Tooltip>
      </div>
      <div className={cn('flex-1 px-[var(--pad-card)] pt-2 pb-[var(--pad-card)] transition-opacity', fill && 'min-h-0 overflow-y-auto', refresh.isPending && 'opacity-60')}>
        {w.pending && !card ? (
          <SkeletonText lines={3} className="py-1" />
        ) : w.error && !card ? (
          <div className="flex min-h-24 flex-col items-center justify-center gap-2 text-center">
            <TriangleAlert className="size-5 text-destructive" />
            <p className="text-[13px] text-muted-foreground">{w.error}</p>
            <Button variant="outline" size="sm" onClick={() => refresh.mutate(w.id)} loading={refresh.isPending}>
              {t('common.retry')}
            </Button>
          </div>
        ) : card?.html ? (
          <HtmlWidget key={card.updated} id={w.id} src={card.html} height={card.height || 260} title={w.title} />
        ) : card ? (
          <div className="mx-fade grid gap-5">
            {(Array.isArray(card.blocks) ? card.blocks : []).map((b, i) => (
              // a malformed block (an extension's card()) shows a line instead of breaking the dashboard
              <ErrorBoundary key={i} resetKey={card.updated}>
                <BlockView block={b} />
              </ErrorBoundary>
            ))}
          </div>
        ) : (
          <p className="text-sm text-muted-foreground">{t('dash.noData')}</p>
        )}
      </div>
      {card?.link && (
        <SmartLink href={card.link} className="flex h-10 items-center gap-1.5 border-t px-[var(--pad-card)] text-[13px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground">
          {t('dash.open')} <ExternalLink className="size-3" />
        </SmartLink>
      )}
    </Card>
    </InView.Provider>
  )
})
