// Detail panel of a Docker app (Infra -> Docker): the buttons of an app installed by `maxxing infra app add`
// (start / stop / restart, logs, a page of Harness that shows it). Other containers are read-only.
import * as React from 'react'
import { useNavigate } from 'react-router'
import { AppWindow, FileText, Play, RotateCw, Square, Trash2 } from 'lucide-react'
import { useInfraApp, useInfraAppAction, useInfraAppLogs } from '@/lib/queries'
import type { InfraResource } from '@/lib/types'
import { errorMessage } from '@/lib/api'
import { useT } from '@/i18n'
import { Badge, Button, Dialog, DialogContent, DialogTitle } from '@/components/ui'

function Logs({ name, open, onOpenChange }: { name: string; open: boolean; onOpenChange: (v: boolean) => void }) {
  const t = useT()
  const { data, error, isLoading } = useInfraAppLogs(name, open)
  const pre = React.useRef<HTMLPreElement>(null)
  React.useEffect(() => {
    if (pre.current) pre.current.scrollTop = pre.current.scrollHeight
  }, [data?.logs])
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-4xl">
        <DialogTitle>{t('infra.app.logsTitle', { name })}</DialogTitle>
        {error ? (
          <p className="text-sm text-destructive">{errorMessage(error)}</p>
        ) : (
          <pre ref={pre} className="max-h-[65vh] overflow-auto rounded-lg bg-muted p-3 font-mono text-[11px] leading-relaxed whitespace-pre-wrap break-all" data-testid="infra-app-logs">
            {isLoading ? '…' : data?.logs || t('infra.app.noLogs')}
          </pre>
        )}
      </DialogContent>
    </Dialog>
  )
}

export function AppPanel({ r }: { r: InfraResource }) {
  const t = useT()
  const navigate = useNavigate()
  const managed = r.location === 'local' && r.details.recipe?.type === 'docker-app'
  const name = managed ? r.id.split(':').slice(2).join(':') : null
  const { data: app, error } = useInfraApp(name)
  const act = useInfraAppAction()
  const [logs, setLogs] = React.useState(false)
  const [notes, setNotes] = React.useState<string[]>([])
  if (!managed || !name) {
    return <p className="rounded-lg border border-dashed p-2.5 text-[13px] text-muted-foreground">{t('infra.app.unmanaged')}</p>
  }
  const running = (app?.containers || []).some((c) => c.state === 'running')
  const page = app ? app.page : r.details.recipe?.page
  const url = app ? app.url : r.details.recipe?.url
  const run = (verb: 'start' | 'stop' | 'restart' | 'page' | 'unpage') =>
    act.mutate(
      { name, verb },
      {
        onSuccess: (res) => {
          setNotes(res?.notes || [])
          if (verb === 'page' && res?.route) navigate(res.route)
        },
      },
    )
  const busy = (verb: string) => act.isPending && act.variables?.verb === verb
  return (
    <div className="grid gap-2.5 rounded-xl border bg-card p-3" data-testid="infra-app-panel">
      <div className="flex items-center gap-2">
        <Badge variant="muted">{t('infra.app.managed')}</Badge>
        {app && (
          <span className="text-xs text-muted-foreground">
            {t('infra.app.running', { n: app.containers.filter((c) => c.state === 'running').length, count: app.containers.length })}
          </span>
        )}
      </div>
      <div className="flex flex-wrap gap-2">
        {running ? (
          <>
            <Button size="sm" variant="outline" loading={busy('stop')} onClick={() => run('stop')}>
              <Square /> {t('infra.app.stop')}
            </Button>
            <Button size="sm" variant="outline" loading={busy('restart')} onClick={() => run('restart')}>
              <RotateCw /> {t('infra.app.restart')}
            </Button>
          </>
        ) : (
          <Button size="sm" loading={busy('start')} onClick={() => run('start')}>
            <Play /> {t('infra.app.start')}
          </Button>
        )}
        <Button size="sm" variant="outline" onClick={() => setLogs(true)}>
          <FileText /> {t('infra.app.logs')}
        </Button>
      </div>
      <div className="grid gap-1.5 border-t pt-2.5">
        <div className="flex flex-wrap gap-2">
          {page ? (
            <>
              <Button size="sm" onClick={() => navigate(`/x/${page}`)} data-testid="infra-app-open-page">
                <AppWindow /> {t('infra.app.openPage')}
              </Button>
              <Button size="sm" variant="ghost" loading={busy('unpage')} onClick={() => run('unpage')}>
                <Trash2 /> {t('infra.app.unpage')}
              </Button>
            </>
          ) : (
            <Button size="sm" variant="outline" disabled={!url} loading={busy('page')} onClick={() => run('page')} data-testid="infra-app-page">
              <AppWindow /> {t('infra.app.page')}
            </Button>
          )}
        </div>
        <p className="text-xs text-muted-foreground">{url ? t('infra.app.pageHint') : t('infra.app.pageNoUrl')}</p>
      </div>
      {notes.map((n) => (
        <p key={n} className="rounded-lg bg-warning/10 p-2 text-xs text-warning">
          {n}
        </p>
      ))}
      {(act.error || error) && <p className="text-xs text-destructive">{errorMessage(act.error || error)}</p>}
      <Logs name={name} open={logs} onOpenChange={setLogs} />
    </div>
  )
}
