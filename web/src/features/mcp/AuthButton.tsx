import * as React from 'react'
import { LogIn } from 'lucide-react'
import { useMcp } from '@/lib/queries'
import { useT } from '@/i18n'
import { Button } from '@/components/ui'
import { ConnectDialog } from './ConnectDialog'
import { serversFor } from './visible'

// a server's name as tool names carry it: every character outside [A-Za-z0-9_-] turned into "_"
const norm = (s: string) => s.replace(/[^A-Za-z0-9_-]/g, '_')

/** In the chat: the agent asked to sign in to an MCP server -> one button opens the connection steps right here. */
/** `folder`: the session's (workspace-relative); two servers of one name in two topics: this folder's is the one. */
export function McpAuthButton({ server, folder }: { server: string; folder?: string }) {
  const t = useT()
  const { data } = useMcp()
  const [open, setOpen] = React.useState(false)
  const all = data?.servers || []
  const named = (list: typeof all) => list.filter((s) => (s.type === 'http' || s.type === 'sse') && norm(s.name) === norm(server))
  // the session's folder unknown, or none of its servers has that name: any server of the name, as before
  const mine = folder ? named(serversFor(all, folder)) : []
  const found = mine.length ? mine : named(all)
  const target = found.find((s) => s.state === 'needs_auth') || found[0]
  if (!target) return null
  return (
    <div className="flex flex-wrap items-center gap-2 border-t bg-sunken px-2.5 py-2">
      {/* the button stays when the last check said "connected": the agent asks because its sign-in expired since */}
      {/* a long server name is cut at the card's edge (the card hides what goes past it) */}
      <Button size="sm" variant={target.state === 'connected' ? 'outline' : undefined} className="min-w-0 max-w-full"
              title={t('mcp.connectTitle', { name: target.name })} onClick={() => setOpen(true)}>
        <LogIn /> <span className="truncate">{t('mcp.connectTitle', { name: target.name })}</span>
      </Button>
      <span className="text-xs text-muted-foreground">
        {target.state === 'connected' ? t('mcp.chatConnected', { name: target.name }) : t('mcp.chatHint')}
      </span>
      <ConnectDialog server={open ? target : null} onClose={() => setOpen(false)} />
    </div>
  )
}
