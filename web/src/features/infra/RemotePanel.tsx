// A topic's ⋯ menu -> "Run on a server": its sessions run on a server of Infra, over SSH, in a folder of that server
// (server maxxing/remote_run.py). Off by default; Claude Code only; Full access or Accept edits only (the sandbox and
// the approvals live on the Harness server).
import * as React from 'react'
import { Link } from 'react-router'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useT } from '@/i18n'
import { api, errorMessage } from '@/lib/api'
import { Badge, Button, Checkbox, Input, Select, Skeleton } from '@/components/ui'
import { Callout } from '@/features/common'

type Remote = { server: string; dir: string; credentials: boolean }
type RemoteView = { remote: Partial<Remote>; servers: { name: string; label: string; host: string }[] }
type Check = { ok: boolean; version?: string; error?: string }

const NONE = '__here'

export function RemotePanel({ path, onDone }: { path: string; onDone?: () => void }) {
  const t = useT()
  const qc = useQueryClient()
  const key = ['infra', 'remote', path]
  const { data } = useQuery({ queryKey: key, queryFn: () => api.get<RemoteView>(`/api/infra/remote?path=${encodeURIComponent(path)}`) })
  const [server, setServer] = React.useState('')
  const [dir, setDir] = React.useState('')
  const [creds, setCreds] = React.useState(false)
  const [busy, setBusy] = React.useState<'' | 'check' | 'save'>('')
  const [check, setCheck] = React.useState<Check | null>(null)
  const [error, setError] = React.useState('')
  React.useEffect(() => {
    if (!data) return
    setServer(data.remote.server || '')
    setDir(data.remote.dir || '')
    setCreds(!!data.remote.credentials)
  }, [data])
  if (!data) return <Skeleton className="h-24" />
  const body = { path, server, dir: dir.trim(), credentials: creds }
  const test = async () => {
    setBusy('check')
    setError('')
    try {
      setCheck(await api.post<Check>('/api/infra/remote/check', body))
    } catch (e) {
      setCheck({ ok: false, error: errorMessage(e) })
    } finally {
      setBusy('')
    }
  }
  const save = async () => {
    setBusy('save')
    setError('')
    try {
      await api.put('/api/infra/remote', server ? body : { path, server: '' })
      await qc.invalidateQueries({ queryKey: key })
      onDone?.()
    } catch (e) {
      setError(errorMessage(e))
    } finally {
      setBusy('')
    }
  }
  if (data.servers.length === 0)
    return (
      <Callout tone="info" title={t('remote.noServer')}>
        {t('remote.noServerDesc')}{' '}
        <Link to="/infra" className="underline">
          Infra
        </Link>
      </Callout>
    )
  return (
    <div className="grid gap-4" data-testid="topic-remote">
      <div className="grid gap-1.5">
        <label className="text-sm font-medium" htmlFor="remote-server">
          {t('remote.server')}
        </label>
        <Select
          id="remote-server"
          value={server || NONE}
          onValueChange={(v) => {
            setServer(v === NONE ? '' : v)
            setCheck(null)
          }}
          options={[{ value: NONE, label: t('remote.here') }, ...data.servers.map((s) => ({ value: s.name, label: `${s.label} (${s.host})` }))]}
        />
      </div>
      {server && (
        <>
          <div className="grid gap-1.5">
            <label className="text-sm font-medium" htmlFor="remote-dir">
              {t('remote.dir')}
            </label>
            <Input id="remote-dir" value={dir} onChange={(e) => (setDir(e.target.value), setCheck(null))} placeholder="/root/work/project" className="font-mono text-[13px]" spellCheck={false} />
          </div>
          <label className="flex cursor-pointer items-start gap-3 text-sm">
            <Checkbox className="mt-0.5" checked={creds} onCheckedChange={(v) => (setCreds(v === true), setCheck(null))} />
            <span className="grid gap-0.5">
              <span className="font-medium">{t('remote.creds')}</span>
              <span className="text-xs text-muted-foreground">{t('remote.credsDesc')}</span>
            </span>
          </label>
          <p className="text-xs text-muted-foreground">{t('remote.limits')}</p>
          {check && (check.ok ? <Badge variant="success">{t('remote.ok', { version: check.version || '' })}</Badge> : <Callout tone="warning" title={t('remote.notReady')}>{check.error}</Callout>)}
        </>
      )}
      {error && <p className="text-sm text-destructive">{error}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        {server && (
          <Button variant="secondary" onClick={() => void test()} loading={busy === 'check'} disabled={!dir.trim() || !!busy}>
            {t('remote.check')}
          </Button>
        )}
        <Button onClick={() => void save()} loading={busy === 'save'} disabled={(!!server && !dir.trim()) || !!busy} data-testid="topic-remote-save">
          {t('common.save')}
        </Button>
      </div>
    </div>
  )
}
