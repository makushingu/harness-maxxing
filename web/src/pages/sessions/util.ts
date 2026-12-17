import { fileThumbUrl } from '@/lib/queries/files'
import { FILE_HREF, fileHrefPath } from '@/features/files/viewerStore'
import {
  Bot,
  FileCode2,
  FilePen,
  FilePlus2,
  FileText,
  FolderSearch,
  Globe,
  ListChecks,
  ListTodo,
  MessageCircleQuestion,
  type LucideIcon,
  Plug,
  Search,
  Sparkles,
  SquareTerminal,
  Wrench,
} from 'lucide-react'
import type { Agent, Session, ToolKind, Topic, WorkspaceTree } from '@/lib/types'
import { legacyKind } from '@/engines'
import { AGENT_PATH_RE, agentRunRoute } from '@/lib/queries/agents'

/** Fallback context window when the server does not know it yet (no turn reported it). */
const CONTEXT_MAX = 200_000
/**
 * The window to measure against, from the most to the least specific:
 * 1. the model chosen for the NEXT turn, when it differs from the last one (its window as Claude Code
 *    reported it on this server - switching to a smaller model shows the risk before sending);
 * 2. the window reported by the last turn of this session;
 * 3. the window known for the last turn's model;
 * 4. a fallback: 200k, or 1M once the tokens already exceed 200k.
 */
export function windowOf(
  tokens: number,
  reported: number | null | undefined,
  opts: { chosen?: string | null; real?: string | null; windows?: Record<string, number | null | undefined> } = {},
): number {
  const { chosen, real, windows = {} } = opts
  const known = (id: string) => (Object.hasOwn(windows, id) ? windows[id] : undefined)   // not `constructor`, `toString`…
  if (chosen && chosen !== real && known(chosen)) return known(chosen)!
  if (reported && reported > 0) return reported
  if (real && known(real)) return known(real)!
  return tokens > CONTEXT_MAX ? 1_000_000 : CONTEXT_MAX
}

/** "claude-sonnet-5-5" → "Sonnet 5.5" (falls back to the known label, then the raw id). */
export function modelLabel(id: string | null | undefined, models?: { id: string; label?: string }[]): string {
  if (!id) return ''
  const known = models?.find((m) => m.id === id)
  if (known?.label) return known.label
  const m = /^claude-([a-z]+)-(\d+)(?:-(\d+))?/.exec(id)
  if (m) return `${m[1][0].toUpperCase()}${m[1].slice(1)} ${m[2]}${m[3] && m[3].length <= 2 ? `.${m[3]}` : ''}`
  return id
}

/** The kind of a tool call, 'other' when the event has none. */
export const kindOf = (use: { kind?: ToolKind }): ToolKind => use.kind ?? 'other'

/** The icon of a tool: by its kind (the name only tells a search from a listing, or says more for an unknown tool). */
export function toolIcon(name: string, kind: ToolKind = legacyKind(name)): LucideIcon {
  switch (kind) {
    case 'shell': return SquareTerminal
    case 'read': return FileText
    case 'edit': return FilePen
    case 'write': return FilePlus2
    case 'search': return /^(glob|ls|list|find)$/i.test(name) ? FolderSearch : Search
    case 'fetch':
    case 'web_search': return Globe
    case 'subagent': return Bot
    case 'todo': return ListTodo
    case 'skill': return Sparkles
    case 'mcp': return Plug
    case 'plan': return ListChecks
    case 'ask_user': return MessageCircleQuestion
    case 'other': return /code|notebook/i.test(name) ? FileCode2 : Wrench
  }
  return Wrench
}

/** The tool part of an MCP tool's name: `mcp__acme__list`, `acme__list`, `acme_list` or `acme.list` -> `list`. */
export function mcpToolName(name: string, server?: string): string {
  if (server) for (const p of [`mcp__${server}__`, `${server}__`, `${server}_`, `${server}.`]) if (name.startsWith(p) && name.length > p.length) return name.slice(p.length)
  return name.startsWith('mcp__') ? name.split('__').slice(2).join('__') || name : name
}

/** The label of a tool: the engine's own name, an MCP tool without its server. */
export const toolName = (name: string, kind: ToolKind, server?: string): string => (kind === 'mcp' ? mcpToolName(name, server) : name)

/** An agent path (projects/<p>/topics/<t>/agents/<a>) -> [project, topic, agent], else null. */
export function parseAgentPath(path: string | null | undefined): [string, string, string] | null {
  const m = path ? AGENT_PATH_RE.exec(path) : null
  return m ? [m[1], m[2], m[3]] : null
}
/** The topic path of a topic or agent path ("projects/acme/topics/blog/agents/writer" -> "projects/acme/topics/blog"). */
export const topicPathOf = (path: string) => path.replace(/\/agents\/[^/]+$/, '')

/** Display name of a topic path: "acme / blog" ("" = workspace root); an agent path: "acme / blog · Writer"
 *  (the agent's display name when `ws` knows it, else its folder name). */
export function topicLabel(path: string, rootLabel: string, sep = ' / ', ws?: WorkspaceTree): string {
  if (!path) return rootLabel
  const a = parseAgentPath(path)
  if (a) return `${a[0]}${sep}${a[1]} · ${findAgent(ws, path)?.display_name || a[2]}`
  const m = /^projects\/([^/]+)(?:\/topics\/([^/]+))?$/.exec(path)
  if (m) return m[2] ? `${m[1]}${sep}${m[2]}` : m[1]
  return path
}

/** The topic of a path; for an agent path, the topic the agent lives in. */
function findTopic(ws: WorkspaceTree | undefined, path: string): Topic | undefined {
  const tp = topicPathOf(path)
  for (const p of ws?.projects || []) for (const t of p.topics) if (t.path === tp) return t
  return undefined
}

/** The agent of an agent path, from the workspace tree (Settings -> Features -> agents_page). */
export function findAgent(ws: WorkspaceTree | undefined, path: string): Agent | undefined {
  if (!parseAgentPath(path)) return undefined
  return findTopic(ws, path)?.agents?.find((a) => a.path === path)
}

/** Every topic (and, `agents` on, every agent under its topic) as picker options: "acme / blog", "acme / blog · Writer". */
export function placeOptions(ws: WorkspaceTree | undefined, agents: boolean, fmt: (label: string) => string = (x) => x): { value: string; label: string }[] {
  const out: { value: string; label: string }[] = []
  for (const p of ws?.projects || [])
    for (const tp of p.topics) {
      const base = `${p.emoji ? p.emoji + ' ' : ''}${p.name} / ${tp.name}`
      out.push({ value: tp.path, label: fmt(base) })
      if (agents) for (const a of tp.agents || []) out.push({ value: a.path, label: fmt(`${base} · ${a.display_name}`) })
    }
  return out
}

export function absTopicDir(ws: WorkspaceTree | undefined, path: string): string | null {
  if (!ws?.root) return null
  return path ? `${ws.root.replace(/\/$/, '')}/${path}` : ws.root
}

/** Base folders paths are shown relative to in tool cards (topic folder first, then the workspace). */
export type PathBases = { topicDir: string | null; wsRoot: string | null }

const reEscape = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** The bases without their trailing slash, with the prefix each one is shown as. */
const basesOf = ({ topicDir, wsRoot }: PathBases) =>
  [
    [topicDir?.replace(/\/+$/, ''), ''],
    [wsRoot?.replace(/\/+$/, ''), '~/'],
  ] as const

/** An absolute path relative to the topic folder ("src/app.py", "." for the folder itself), else to the
 *  workspace ("~/projects/acme/…"), else unchanged. */
export function relPath(p: string, bases: PathBases): string {
  for (const [b, pre] of basesOf(bases)) {
    if (!b) continue
    if (p === b) return pre ? '~' : '.'
    if (p.startsWith(b + '/')) return pre + p.slice(b.length + 1)
  }
  return p
}

/** Same as relPath for every absolute path inside a one-line text (tool summaries, commands). */
export function relPaths(text: string, bases: PathBases): string {
  let out = text
  for (const [b, pre] of basesOf(bases)) {
    if (!b || b === '/') continue
    out = out.replace(new RegExp(`${reEscape(b)}(/|(?![\\w.-]))`, 'g'), (_m, slash: string) => (slash ? pre : pre ? '~' : '.'))
  }
  return out
}

/** Where a session opens: the Sessions page, or the Agents page for a run of an agent. */
export const sessionsUrl = (s: Pick<Session, 'id' | 'path'>) =>
  AGENT_PATH_RE.test(s.path) ? agentRunRoute(s.path, s.id) : `/sessions?path=${encodeURIComponent(s.path)}&session=${s.id}`

/* ---------------------------------------------------------------- File kinds */
const IMG = /\.(png|jpe?g|gif|webp|avif|bmp|svg|ico|heic|heif|tiff?)$/i
const VID = /\.(mp4|webm|mov|m4v|mkv|ogv|avi)$/i
const AUD = /\.(mp3|wav|ogg|oga|m4a|aac|flac|opus)$/i
export const isImage = (p: string) => IMG.test(p)
export const isVideo = (p: string) => VID.test(p)
export const isAudio = (p: string) => AUD.test(p)
export const baseName = (p: string) => p.replace(/\/+$/, '').split('/').pop() || p
// Same URL builder as the viewer, so the viewer's instant placeholder is the thumbnail already in the cache.
export const thumbUrl = (p: string, w = 320, h?: number) => fileThumbUrl(p, w, null, false, 0, null, h)
export const filesUrl = (p: string) => `/files?path=${encodeURIComponent(p)}`

/* ---------------------------------------------------------------- Path linkification */
export { FILE_HREF, fileHrefPath }
const PATH_CHARS = "[^\\s`'\"()<>\\[\\]{}|,;*?]"
const TRAIL = new Set('.,:;!?)]')

/** Where file paths are looked for: the files root (a session), or a list of folders (a scope: what an agent's answers
 *  may show, see ItemCtx.scope) - then a path must sit in one of them and hold no `.` / `..` part. */
type PathRoots = string | readonly string[] | null | undefined

/** The folder of `roots` (a scope) that holds `p`, or null: outside, or a `.` / `..` part, or an empty part. */
export function scopeOf(p: string, roots: readonly string[]): string | null {
  if (!p.startsWith('/') || p.split('/').some((x, i, all) => (i > 0 && i < all.length - 1 && x === '') || x === '.' || x === '..')) return null
  for (const r0 of roots) {
    const r = r0.replace(/\/+$/, '')
    if (r && (p === r || p.startsWith(r + '/'))) return r0
  }
  return null
}

/** Absolute paths inside `root` (or one folder of a scope) found in plain text → [start, end, path]. */
export function findPaths(text: string, root: PathRoots): [number, number, string][] {
  if (!root || (typeof root !== 'string' && !root.length)) return []
  const scope = typeof root === 'string' ? null : root
  const r = typeof root === 'string' ? root.replace(/\/+$/, '') || '/' : ''
  const re = new RegExp(`(?<![\\w\\]\\)/.~-])(/${PATH_CHARS}+)`, 'g')
  const out: [number, number, string][] = []
  for (const m of text.matchAll(re)) {
    let end = m[1].length
    while (end > 0 && TRAIL.has(m[1][end - 1])) end-- // a loop, not /[.,]+$/: that regex is quadratic on long runs
    const p = m[1].slice(0, end)
    if (p.length < 2) continue
    if (scope) {
      if (!scopeOf(p, scope)) continue
    } else {
      if (r !== '/' && p !== r && !p.startsWith(r + '/')) continue
      if (r === '/' && p.split('/').length < 3) continue
    }
    out.push([m.index!, m.index! + p.length, p])
  }
  return out
}

/** Markdown with absolute file paths turned into preview links (`#mx-file=…`), code blocks untouched. */
export function linkifyMarkdown(md: string, root: PathRoots): string {
  if (!root || !md.includes('/')) return md
  const parts = md.split(/(```[\s\S]*?(?:```|$)|`[^`\n]+`)/g)
  return parts
    .map((part, i) => {
      if (i % 2 === 1) {
        if (part.startsWith('```')) return part
        const inner = part.slice(1, -1)
        const hits = findPaths(inner, root)
        if (hits.length === 1 && hits[0][0] === 0 && hits[0][1] === inner.length) return `[${part}](${FILE_HREF}${encodeURIComponent(inner)})`
        return part
      }
      const hits = findPaths(part, root)
      if (!hits.length) return part
      let out = ''
      let last = 0
      for (const [s, e, p] of hits) {
        // Skip paths that are already a markdown link target or text.
        if (part[s - 1] === '(' && part[s - 2] === ']') continue
        out += part.slice(last, s) + `[\`${p}\`](${FILE_HREF}${encodeURIComponent(p)})`
        last = e
      }
      return out + part.slice(last)
    })
    .join('')
}

/** Media paths mentioned in a text: images and videos (inline thumbnails), audio (inline players). */
export function mediaPaths(text: string, root: PathRoots, max = 6): string[] {
  return pathsOf(text, root, (p) => isImage(p) || isVideo(p), max)
}
/** HTML pages a text names (Claude's "artifacts"): shown live in the thread, see ArtifactEmbed. */
const HTML = /\.html?$/i
export const isHtml = (p: string) => HTML.test(p)
export function artifactPaths(text: string, root: PathRoots, max = 2): string[] {
  return pathsOf(text, root, isHtml, max)
}
export function audioPaths(text: string, root: PathRoots, max = 4): string[] {
  return pathsOf(text, root, isAudio, max)
}
/** A Claude artifact (Claude Code's `Artifact` tool, published on claude.ai): the page it publishes from the disk,
 *  made absolute from the topic folder with its `.` / `..` parts resolved, or null for any other call (read, list,
 *  comments...) and for a page outside the files root `root` (`~/…` is the shell's: refused). */
export function claudeArtifactFile(name: string, input: Record<string, unknown>, topicDir: string | null, root: string | null): string | null {
  if (name !== 'Artifact' || (input.action !== undefined && input.action !== 'publish')) return null
  const f = typeof input.file_path === 'string' ? input.file_path.trim() : ''
  if (!f || !isHtml(f) || f.startsWith('~') || !root) return null
  if (!f.startsWith('/') && !topicDir) return null
  const parts: string[] = []
  for (const x of (f.startsWith('/') ? f : `${topicDir}/${f}`).split('/')) {
    if (x === '..') {
      if (!parts.length) return null
      parts.pop()
    } else if (x && x !== '.') parts.push(x)
  }
  const p = '/' + parts.join('/')
  const r = root.replace(/\/+$/, '')
  return !r || p.startsWith(r + '/') ? p : null
}
/** The claude.ai link of a published artifact, in the tool's answer. */
export function claudeArtifactLink(text: string | undefined | null): string | null {
  const m = /https:\/\/(?:preview\.)?claude\.ai\/(?:code\/)?artifacts?\/[A-Za-z0-9_-]+/.exec(text ?? '')
  return m ? m[0] : null
}
function pathsOf(text: string, root: PathRoots, keep: (p: string) => boolean, max: number): string[] {
  const seen = new Set<string>()
  for (const [, , p] of findPaths(text, root)) if (keep(p)) seen.add(p)
  return [...seen].slice(0, max)
}

/* ---------------------------------------------------------------- Quotes */
/** A quoted file (right click -> Quote): one line `📎 /abs/path` - the path, never the file's content. */
const FILE_QUOTE = '📎 '
export const fileQuote = (path: string) => FILE_QUOTE + path
/** Bar on the left of a quote, the same everywhere (composer, sent message, Send dialog, document viewer). */
export const QUOTE_BAR = 'border-l-2 border-primary/60'
/** The path of a quoted-file line, or null for a text quote. */
export const quotedFile = (q: string): string | null => (q.startsWith(FILE_QUOTE) && !q.includes('\n') && q.slice(FILE_QUOTE.length).startsWith('/') ? q.slice(FILE_QUOTE.length).trim() : null)

/** Quotes → Markdown blockquotes (`> ` on every line, blank lines kept as `>`), one block per quote. */
/** Quote notes: what the user wrote about one quote, sent on its own paragraph right under it, after NOTE_MARK. */
export type QuoteNotes = Record<string, string>
export const NOTE_MARK = '↳ '
/** The note of a quote, '' when none: own keys only (a quote "constructor" must not read Object.prototype). */
export const noteOf = (notes: QuoteNotes, q: string): string => (Object.hasOwn(notes, q) && typeof notes[q] === 'string' ? notes[q] : '')

export function quotesMarkdown(quotes: string[], notes: QuoteNotes = {}): string {
  return quotes
    .map((q) => {
      const block = q.split('\n').map((l) => (l.trim() ? `> ${l}` : '>')).join('\n')
      const note = noteOf(notes, q).trim()
      // each line of the note after the mark (an empty line would end it)
      const lines = note.split('\n').map((l) => l.trim()).filter(Boolean)
      return note ? `${block}\n\n${lines.map((l) => NOTE_MARK + l).join('\n')}` : block
    })
    .join('\n\n')
}

/** The user's own text after quotes, as sent: one that starts with the note mark would be read back as the note of the
 *  last quote (splitQuotes), and one that starts with '>' as one more quote, so it starts with an invisible zero-width
 *  space instead. */
export const ownText = (body: string): string => (body.startsWith(NOTE_MARK.trim()) || body.startsWith('>') ? `\u200b${body}` : body)

/** Leading blockquotes of a user message (as sent by the composer) → quote texts, the note under each one (a paragraph
 *  starting with NOTE_MARK right after it) + the rest of the message. */
export function splitQuotes(text: string): { quotes: string[]; notes: QuoteNotes; rest: string } {
  const notes: QuoteNotes = Object.create(null) // a quote "__proto__" is a key like any other, not the prototype
  if (!text.startsWith('>')) return { quotes: [], notes, rest: text }
  const lines = text.split('\n')
  const quotes: string[] = []
  let cur: string[] | null = null
  let i = 0
  let inNote = false // the line before was a line of the note of the last quote
  for (; i < lines.length; i++) {
    const l = lines[i]
    const last = quotes[quotes.length - 1]
    const isNote: boolean = !cur && quotes.length > 0 && l.startsWith(NOTE_MARK.trim()) && (inNote || !Object.hasOwn(notes, last))
    inNote = isNote
    if (l.startsWith('>')) (cur ??= []).push(l.replace(/^> ?/, ''))
    else if (isNote) {
      const n = l.slice(NOTE_MARK.trim().length).trim()
      notes[last] = Object.hasOwn(notes, last) ? `${notes[last]}\n${n}` : n
    } else if (l.trim()) break
    else if (cur) {
      quotes.push(cur.join('\n').trim())
      cur = null
    }
  }
  if (cur) quotes.push(cur.join('\n').trim())
  return { quotes: quotes.filter(Boolean), notes, rest: lines.slice(i).join('\n').trim() }
}

/* ---------------------------------------------------------------- Line diff (LCS) */
export type DiffLine = { t: ' ' | '-' | '+'; s: string }
export function lineDiff(a: string, b: string): DiffLine[] {
  const A = a.split('\n')
  const B = b.split('\n')
  // Trim the common prefix/suffix first: cheap and keeps the LCS table small.
  let pre = 0
  while (pre < A.length && pre < B.length && A[pre] === B[pre]) pre++
  let suf = 0
  while (suf < A.length - pre && suf < B.length - pre && A[A.length - 1 - suf] === B[B.length - 1 - suf]) suf++
  const a2 = A.slice(pre, A.length - suf)
  const b2 = B.slice(pre, B.length - suf)
  const head: DiffLine[] = A.slice(0, pre).map((s) => ({ t: ' ', s }))
  const tail: DiffLine[] = A.slice(A.length - suf).map((s) => ({ t: ' ', s }))
  let mid: DiffLine[]
  if (a2.length * b2.length > 250_000) {
    mid = [...a2.map((s) => ({ t: '-' as const, s })), ...b2.map((s) => ({ t: '+' as const, s }))]
  } else {
    const n = a2.length
    const m = b2.length
    const dp: Uint32Array[] = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1))
    for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) dp[i][j] = a2[i] === b2[j] ? dp[i + 1][j + 1] + 1 : Math.max(dp[i + 1][j], dp[i][j + 1])
    mid = []
    let i = 0
    let j = 0
    while (i < n && j < m) {
      if (a2[i] === b2[j]) {
        mid.push({ t: ' ', s: a2[i] })
        i++
        j++
      } else if (dp[i + 1][j] >= dp[i][j + 1]) mid.push({ t: '-', s: a2[i++] })
      else mid.push({ t: '+', s: b2[j++] })
    }
    while (i < n) mid.push({ t: '-', s: a2[i++] })
    while (j < m) mid.push({ t: '+', s: b2[j++] })
  }
  // Collapse long unchanged context to 3 lines around changes.
  const all = [...head, ...mid, ...tail]
  const keep = new Array(all.length).fill(false)
  all.forEach((l, k) => {
    if (l.t !== ' ') for (let d = -3; d <= 3; d++) if (all[k + d]) keep[k + d] = true
  })
  const out: DiffLine[] = []
  let skipped = 0
  all.forEach((l, k) => {
    if (keep[k] || all.length <= 12) {
      if (skipped) out.push({ t: ' ', s: `⋯ ${skipped}` })
      skipped = 0
      out.push(l)
    } else skipped++
  })
  if (skipped) out.push({ t: ' ', s: `⋯ ${skipped}` })
  return out
}

export function diffStats(lines: DiffLine[]) {
  let add = 0
  let del = 0
  for (const l of lines) {
    if (l.t === '+') add++
    else if (l.t === '-') del++
  }
  return { add, del }
}

export function fmtTokens(n: number): string {
  if (n >= 999_500) return `${(n / 1_000_000).toFixed(1)}M`
  if (n >= 10_000) return `${Math.round(n / 1000)}k`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

export function fmtCost(usd: number): string {
  if (!usd) return '$0'
  if (usd < 0.01) return `$${usd.toFixed(4)}`
  if (usd < 10) return `$${usd.toFixed(2)}`
  return `$${usd.toFixed(1)}`
}

export function fmtMs(ms: number): string {
  if (ms < 1000) return `${ms} ms`
  const s = ms / 1000
  if (s < 59.5) return `${s.toFixed(s < 10 ? 1 : 0)} s`
  const total = Math.round(s)                                  // round first: 119.6 s is 2 min 0 s, not 1 min 60 s
  return `${Math.floor(total / 60)} min ${total % 60} s`
}

export function fmtElapsed(sec: number): string {
  const s = Math.max(0, Math.floor(sec))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}:${String(s % 60).padStart(2, '0')}`
  return `${Math.floor(m / 60)}h${String(m % 60).padStart(2, '0')}`
}

/** Touch layout (live) - see stores/media.ts. */
export { useCompact as useIsMobile } from '@/stores/media'
