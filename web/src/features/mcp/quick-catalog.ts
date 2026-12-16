// Catalogue of the services of the quick connection (Settings -> MCP). Data only: no network call here.
// The description of a service is the text `mcp.quick.svc.<id>` of the i18n files.
// A secret is never written here: `key.name` is the default name of a key of Settings -> Keys; it goes in the header as ${NAME}.

export type QuickAuth = 'none' | 'oauth' | 'key'
export type QuickCategory = 'dev' | 'work' | 'data' | 'docs' | 'local'

export type QuickService = {
  /** also the server name in Claude Code: letters, digits, - _ . */
  id: string
  label: string
  category: QuickCategory
  auth: QuickAuth
  /** remote servers (http) */
  url?: string
  /** auth 'key': the default vault key, the header it goes in, and what comes before it in the header value */
  key?: { name: string; header: string; prefix: string }
  /** local programs (stdio); `{folder}` is replaced by the folder the user gives */
  command?: string
  folder?: boolean
}

export const SERVICES: QuickService[] = [
  { id: 'github', label: 'GitHub', category: 'dev', auth: 'key', url: 'https://api.githubcopilot.com/mcp/', key: { name: 'GITHUB_TOKEN', header: 'Authorization', prefix: 'Bearer ' } },
  { id: 'context7', label: 'Context7', category: 'dev', auth: 'none', url: 'https://mcp.context7.com/mcp' },
  { id: 'sentry', label: 'Sentry', category: 'dev', auth: 'oauth', url: 'https://mcp.sentry.dev/mcp' },
  { id: 'linear', label: 'Linear', category: 'work', auth: 'oauth', url: 'https://mcp.linear.app/mcp' },
  { id: 'notion', label: 'Notion', category: 'work', auth: 'oauth', url: 'https://mcp.notion.com/mcp' },
  { id: 'figma', label: 'Figma', category: 'docs', auth: 'oauth', url: 'https://mcp.figma.com/mcp' },
  { id: 'cloudflare-docs', label: 'Cloudflare docs', category: 'docs', auth: 'none', url: 'https://docs.mcp.cloudflare.com/mcp' },
  { id: 'supabase', label: 'Supabase', category: 'data', auth: 'oauth', url: 'https://mcp.supabase.com/mcp' },
  { id: 'stripe', label: 'Stripe', category: 'data', auth: 'oauth', url: 'https://mcp.stripe.com' },
  { id: 'huggingface', label: 'Hugging Face', category: 'data', auth: 'none', url: 'https://huggingface.co/mcp' },
  { id: 'filesystem', label: 'Filesystem', category: 'local', auth: 'none', command: 'npx -y @modelcontextprotocol/server-filesystem {folder}', folder: true },
  { id: 'fetch', label: 'Fetch', category: 'local', auth: 'none', command: 'uvx mcp-server-fetch' },
  { id: 'memory', label: 'Memory', category: 'local', auth: 'none', command: 'npx -y @modelcontextprotocol/server-memory' },
]
