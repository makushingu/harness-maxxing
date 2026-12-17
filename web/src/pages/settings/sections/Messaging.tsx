// Settings -> Messaging: the messaging apps besides Telegram (which keeps its own section). One card per app,
// folded; open: its setup, link code and options (features/messaging/AppSetup.tsx, shared with the onboarding).
import { Link, useSearchParams } from 'react-router'
import { ChevronDown } from 'lucide-react'
import { useMessaging } from '@/lib/queries'
import { tDyn, useT } from '@/i18n'
import { cn } from '@/lib/utils'
import { Skeleton } from '@/components/ui'
import { Callout } from '@/features/common'
import { AppSetup, AppStatusBadge } from '@/features/messaging/AppSetup'
import type { MessagingApp } from '@/lib/types'
import { SectionStack } from './ui'

function AppCard({ app, open, onToggle }: { app: MessagingApp; open: boolean; onToggle: () => void }) {
  const t = useT()
  const panel = `msg-app-${app.id}`
  return (
    <div className="rounded-xl border bg-card">
      <button
        type="button"
        className="flex w-full items-center gap-3 rounded-xl px-[var(--pad-card)] py-3.5 text-left hover:bg-accent pointer-coarse:min-h-12"
        aria-expanded={open}
        aria-controls={panel}
        onClick={onToggle}
      >
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] font-semibold tracking-tight">{app.name}</span>
          <span className="block truncate text-[13px] text-muted-foreground">{tDyn(t, `msg.about.${app.id}`, '')}</span>
        </span>
        <AppStatusBadge app={app} />
        <ChevronDown className={cn('size-4 shrink-0 text-muted-foreground transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div id={panel} className="border-t p-[var(--pad-card)] mx-unfold">
          <AppSetup app={app} full />
        </div>
      )}
    </div>
  )
}

export function MessagingSection() {
  const t = useT()
  const { data, error } = useMessaging()
  const [params, setParams] = useSearchParams()
  const open = params.get('app')
  const toggle = (id: string) =>
    setParams(
      (p) => {
        const n = new URLSearchParams(p)
        if (open === id) n.delete('app')
        else n.set('app', id)
        return n
      },
      { replace: true },
    )
  return (
    <SectionStack>
      <p className="text-sm text-muted-foreground">
        {t('msg.intro')}{' '}
        <Link to="/settings/telegram" className="font-medium text-primary hover:underline">
          {t('msg.telegramLink')}
        </Link>
      </p>
      {/* a failed refresh keeps the cards (and what is being typed in them): the error shows above them */}
      {error && <Callout tone="error">{error.message}</Callout>}
      {!data ? (
        !error && <Skeleton className="h-96 rounded-xl" />
      ) : (
        <div className="grid grid-cols-[minmax(0,1fr)] gap-3">
          {data.apps.map((a) => (
            <AppCard key={a.id} app={a} open={open === a.id} onToggle={() => toggle(a.id)} />
          ))}
        </div>
      )}
    </SectionStack>
  )
}
