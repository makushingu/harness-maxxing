import * as React from 'react'
import { Code2, Download, FileCode2, FileImage, Maximize2, Workflow } from 'lucide-react'
import { cn } from '@/lib/utils'
import { useT } from '@/i18n'
import { openFileViewer, threadFiles, useFileViewer } from '@/features/files/viewerStore'
import { CodeBlock, CopyButton } from './code-block'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from './dropdown-menu'
import { toast } from './toast'

// ```mermaid blocks drawn as diagrams (flowcharts, sequences, states, timelines…). Mermaid is only downloaded
// the first time a diagram shows up; until it renders - or while a streamed block is still incomplete - the
// code is shown. The last good drawing stays on screen while a block is being streamed.
// A click opens the diagram in the file viewer like an image (zoom, fullscreen, ← / → with the thread's files):
// its "path" there is `mx-diagram:<hash>`, the code being kept here.

type Mermaid = typeof import('mermaid').default
let loader: Promise<Mermaid> | null = null
let configured: boolean | null = null
const load = () =>
  (loader ??= import('mermaid')
    .then((m) => m.default)
    .catch((e) => {
      loader = null // a failed download is tried again by the next diagram, not remembered until a reload
      throw e
    }))

export const DIAGRAM_PREFIX = 'mx-diagram:'
const codes = new Map<string, string>()
/** The viewer "path" of a diagram (same code, same path: a re-rendered message keeps its place in ← / →). */
function diagramId(code: string) {
  // cyrb53 (53 bits) and the length: a 32-bit hash gave two diagrams the same id ("Ab" / "BA"), the viewer opened the wrong one
  let h1 = 0xdeadbeef
  let h2 = 0x41c6ce57
  for (let i = 0; i < code.length; i++) {
    const c = code.charCodeAt(i)
    h1 = Math.imul(h1 ^ c, 2654435761)
    h2 = Math.imul(h2 ^ c, 1597334677)
  }
  h1 = Math.imul(h1 ^ (h1 >>> 16), 2246822507) ^ Math.imul(h2 ^ (h2 >>> 13), 3266489909)
  h2 = Math.imul(h2 ^ (h2 >>> 16), 2246822507) ^ Math.imul(h1 ^ (h1 >>> 13), 3266489909)
  return DIAGRAM_PREFIX + (4294967296 * (2097151 & h2) + (h1 >>> 0)).toString(36) + code.length.toString(36)
}
/** Keeps the code of a drawn diagram for the viewer (not every partial version of a streamed one); the last 200. */
function remember(id: string, code: string) {
  codes.delete(id)
  codes.set(id, code)
  if (codes.size > 200) codes.delete(codes.keys().next().value!)
}
export const diagramCode = (id: string) => codes.get(id) ?? null
/** Open a diagram (its code) in the file viewer, alone. */
export function showDiagram(code: string) {
  const id = diagramId(code)
  remember(id, code)
  openFileViewer(id)
}

function useDark() {
  const get = () => document.documentElement.classList.contains('dark')
  const [dark, setDark] = React.useState(get)
  React.useEffect(() => {
    const mo = new MutationObserver(() => setDark(get()))
    mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] })
    return () => mo.disconnect()
  }, [])
  return dark
}

let seq = 0
// Mermaid renders through one shared hidden container: one diagram at a time.
let queue: Promise<unknown> = Promise.resolve()
/** Last drawings (the viewer opens on the one already drawn in the message, no second render). */
const drawn = new Map<string, string>()

const LOADS = 'img,image,feImage,video,audio,source,track,picture,input,object,embed,iframe,link,script'
const REMOTE_CSS = /@import[^;]*;?|url\(\s*(?!['"]?(?:#|data:))[^)]*\)|(?:-webkit-)?image-set\((?:[^()]|\([^)]*\))*\)/gi
/** CSS with its escapes read (`\75rl(` is `url(`): what the browser will see. */
const unescapeCss = (css: string) =>
  css.replace(/\\(?:([0-9a-f]{1,6})\s?|([^\n0-9a-f]))/gi, (_, hex: string | undefined, ch: string | undefined) =>
    hex ? String.fromCodePoint(Math.min(parseInt(hex, 16), 0x10ffff) || 0xfffd) : ch ?? '')
/** The CSS without what would load from elsewhere (null: nothing to change). */
function cssNoRemote(css: string): string | null {
  const read = css.includes('\\') ? unescapeCss(css) : css
  const safe = read.replace(REMOTE_CSS, 'none')
  return safe === read ? null : safe
}
// Mermaid measures a label in the page: a tag or a style that loads something (`<img src>`, `background:url()`) would
// send its request while the diagram is drawn. `secure`: a diagram cannot change these with its own directives.
const LABELS = {
  dompurifyConfig: { FORBID_TAGS: ['style', ...LOADS.split(',')], FORBID_ATTR: ['style', 'src', 'srcset', 'background', 'poster'] },
  // themeCSS: raw CSS put in the page with the drawing
  secure: ['secure', 'securityLevel', 'startOnLoad', 'maxTextSize', 'suppressErrorRendering', 'maxEdges', 'dompurifyConfig', 'themeCSS'],
}

/** An image shape (`@{ img: … }`) is downloaded by mermaid to be measured: such a diagram is not drawn (its code shows). */
async function refuseImages(mermaid: Mermaid, code: string) {
  const diagram = await mermaid.mermaidAPI.getDiagramFromText(code)
  const nodes = (diagram.db as { getData?: () => { nodes?: { img?: unknown }[] } }).getData?.().nodes
  if (Array.isArray(nodes) && nodes.some((n) => n?.img)) throw new Error('image shape')
}

/** Second net, on what mermaid drew: nothing in it loads from elsewhere (a request would carry what its URL says
 *  the moment the message shows). */
export function noRemote(svg: string, xml = false): string {
  const doc = xml ? new DOMParser().parseFromString(svg, 'image/svg+xml') : new DOMParser().parseFromString(svg, 'text/html')
  const top = xml ? doc.documentElement : doc.body
  const urls = (el: Element) => ['src', 'href', 'xlink:href'].map((a) => el.getAttribute(a)).filter((v): v is string => v !== null)
  if (xml && top.querySelector('parsererror')) throw new Error('svg')
  for (const el of top.querySelectorAll(LOADS)) {
    const src = urls(el)
    if (!/^(image|feImage|img)$/i.test(el.tagName) || !src.length || !src.every((u) => /^\s*data:image\//i.test(u)) || el.hasAttribute('srcset')) el.remove()
  }
  // <use> of another file (not `#id` of this drawing)
  for (const el of top.querySelectorAll('use')) if (urls(el).some((u) => !u.trim().startsWith('#'))) el.remove()
  for (const el of top.querySelectorAll('[style]')) {
    const css = cssNoRemote(el.getAttribute('style') || '')
    if (css !== null) el.setAttribute('style', css)
  }
  for (const el of top.querySelectorAll('style')) {
    const css = cssNoRemote(el.textContent || '')
    if (css !== null) el.textContent = css
  }
  return xml ? new XMLSerializer().serializeToString(top) : doc.body.innerHTML
}

async function render(code: string, dark: boolean): Promise<string> {
  const key = `${dark ? 1 : 0}${code}`
  const hit = drawn.get(key)
  if (hit) return hit
  const mermaid = await load()
  if (configured !== dark) {
    // strict: no click handlers or scripts in labels (what could load from elsewhere is removed by noRemote).
    mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: dark ? 'dark' : 'neutral', fontFamily: 'inherit', ...LABELS })
    configured = dark
  }
  await mermaid.parse(code)
  await refuseImages(mermaid, code)
  const svg = noRemote((await mermaid.render(`mx-diagram-${++seq}`, code)).svg)
  if (drawn.size > 50) drawn.delete(drawn.keys().next().value!)
  drawn.set(key, svg)
  return svg
}

/** The SVG of a diagram (null until drawn), redrawn with the theme; `failed` while the code does not parse. */
export function useDiagramSvg(code: string, debounce = 250) {
  const dark = useDark()
  const [svg, setSvg] = React.useState<string | null>(() => drawn.get(`${dark ? 1 : 0}${code}`) ?? null)
  const [failed, setFailed] = React.useState(false)
  React.useEffect(() => {
    let alive = true
    // Debounced: a streamed block changes many times a second.
    const id = setTimeout(() => {
      queue = queue
        .then(() => render(code, dark))
        .then(
          (out) => alive && (setSvg(out), setFailed(false)),
          () => alive && setFailed(true),
        )
    }, debounce)
    return () => {
      alive = false
      clearTimeout(id)
    }
  }, [code, dark, debounce])
  return { svg, failed }
}

/* ------------------------------------------------------------------ export */
// A diagram saved as a file: a PNG image, an SVG, or its code (.mmd, opened again as a diagram by the file viewer
// and drawn again from a ```mermaid block). The export is drawn again without HTML labels (plain SVG text, which an
// image and other apps read), in the page's font embedded in the file, on the page's background.

/** The page's font, as `@font-face` rules with the font files inside (an SVG shown as an image loads nothing). */
async function embeddedFont(family: string): Promise<string> {
  const first = family.split(',')[0].trim().replace(/^["']|["']$/g, '')
  const out: string[] = []
  for (const sheet of Array.from(document.styleSheets)) {
    let rules: CSSRuleList
    try {
      rules = sheet.cssRules
    } catch {
      continue // another origin's sheet
    }
    for (const r of Array.from(rules)) {
      if (!(r instanceof CSSFontFaceRule)) continue
      const fam = r.style.getPropertyValue('font-family').trim().replace(/^["']|["']$/g, '')
      const range = r.style.getPropertyValue('unicode-range')
      if (fam !== first || (range && !/U\+0(000)?-/i.test(range) && !/latin-ext/.test(r.cssText))) continue
      const url = /url\(["']?([^"')]+)["']?\)/.exec(r.style.getPropertyValue('src'))?.[1]
      if (!url) continue
      try {
        const blob = await (await fetch(new URL(url, sheet.href || location.href))).blob()
        const data = await new Promise<string>((ok, ko) => {
          const fr = new FileReader()
          fr.onload = () => ok(String(fr.result))
          fr.onerror = () => ko(fr.error)
          fr.readAsDataURL(blob)
        })
        out.push(r.cssText.replace(/src:[^;]+;/, `src: url("${data}");`))
      } catch {
        /* the drawing keeps a system font */
      }
    }
  }
  return out.join('\n')
}

/** The diagram as a standalone SVG file: its size in pixels, the page's font and background. */
async function exportSvg(code: string, dark: boolean): Promise<{ svg: string; w: number; h: number }> {
  const run = queue.then(async () => {
    const mermaid = await load()
    const family = getComputedStyle(document.body).fontFamily || 'sans-serif'
    mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: dark ? 'dark' : 'neutral', fontFamily: family, htmlLabels: false, flowchart: { htmlLabels: false }, ...LABELS })
    configured = null // the next drawing on screen sets the page's settings again
    try {
      await mermaid.parse(code)
      await refuseImages(mermaid, code)
      return { raw: (await mermaid.render(`mx-diagram-export-${++seq}`, code)).svg, family }
    } finally {
      mermaid.initialize({ startOnLoad: false, securityLevel: 'strict', theme: dark ? 'dark' : 'neutral', fontFamily: 'inherit', htmlLabels: true, flowchart: { htmlLabels: true }, ...LABELS })
      configured = dark
    }
  })
  queue = run.catch(() => undefined)
  const { raw, family } = await run
  const doc = new DOMParser().parseFromString(noRemote(raw, true), 'image/svg+xml')
  const root = doc.documentElement
  const vb = (root.getAttribute('viewBox') || '').split(/[\s,]+/).map(Number)
  const w = Math.ceil(vb[2] || 800)
  const h = Math.ceil(vb[3] || 600)
  root.setAttribute('width', String(w))
  root.setAttribute('height', String(h))
  const bg = getComputedStyle(document.body).backgroundColor || (dark ? '#111' : '#fff')
  root.setAttribute('style', `background-color: ${bg}`)
  const style = doc.createElementNS('http://www.w3.org/2000/svg', 'style')
  style.textContent = `${await embeddedFont(family)}\nsvg, text, tspan { font-family: ${family}; }`
  root.insertBefore(style, root.firstChild)
  const rect = doc.createElementNS('http://www.w3.org/2000/svg', 'rect')
  for (const [k, v] of [['x', vb[0] || 0], ['y', vb[1] || 0], ['width', w], ['height', h], ['fill', bg]] as const) rect.setAttribute(k, String(v))
  root.insertBefore(rect, style.nextSibling)
  return { svg: new XMLSerializer().serializeToString(root).replace(/font-family:\s*inherit/g, `font-family:${family}`), w, h }
}

/** The SVG drawn into a PNG, twice its size (sharp on a high-density screen), at most 8000 px a side. */
async function toPng(svg: string, w: number, h: number): Promise<Blob> {
  const scale = Math.max(1, Math.min(2, 8000 / Math.max(w, h)))
  const url = URL.createObjectURL(new Blob([svg], { type: 'image/svg+xml' }))
  try {
    const img = new Image()
    img.decoding = 'sync'
    await new Promise<void>((ok, ko) => {
      img.onload = () => ok()
      img.onerror = () => ko(new Error('image'))
      img.src = url
    })
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(w * scale)
    canvas.height = Math.round(h * scale)
    const g = canvas.getContext('2d')!
    g.drawImage(img, 0, 0, canvas.width, canvas.height)
    return await new Promise<Blob>((ok, ko) => canvas.toBlob((b) => (b ? ok(b) : ko(new Error('png'))), 'image/png'))
  } finally {
    URL.revokeObjectURL(url)
  }
}

function save(blob: Blob, name: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  document.body.appendChild(a)
  a.click()
  a.remove()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

export type DiagramFormat = 'png' | 'svg' | 'mmd'
/** Save a diagram as an image (PNG, SVG) or as its code (.mmd). */
export async function saveDiagram(code: string, format: DiagramFormat, dark: boolean) {
  const name = diagramId(code).slice(DIAGRAM_PREFIX.length)
  if (format === 'mmd') return save(new Blob([code.endsWith('\n') ? code : code + '\n'], { type: 'text/plain' }), `diagram-${name}.mmd`)
  const { svg, w, h } = await exportSvg(code, dark)
  if (format === 'svg') return save(new Blob([svg], { type: 'image/svg+xml' }), `diagram-${name}.svg`)
  save(await toPng(svg, w, h), `diagram-${name}.png`)
}

/** The "Download" menu of a diagram: PNG, SVG, code. */
export function DiagramSave({ code, className }: { code: string; className?: string }) {
  const t = useT()
  const dark = useDark()
  const run = (f: DiagramFormat) => saveDiagram(code, f, dark).catch(() => toast.error(t('diagram.saveFailed')))
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <button type="button" aria-label={t('diagram.save')} title={t('diagram.save')} data-testid="diagram-save" className={cn('inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground', className)}>
          <Download className="size-3.5" />
        </button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => void run('png')} data-testid="diagram-save-png">
          <FileImage /> {t('diagram.savePng')}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void run('svg')} data-testid="diagram-save-svg">
          <FileImage /> {t('diagram.saveSvg')}
        </DropdownMenuItem>
        <DropdownMenuItem onSelect={() => void run('mmd')} data-testid="diagram-save-mmd">
          <FileCode2 /> {t('diagram.saveCode')}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}

/** Open in the viewer: with the files of the conversation around it, or next to the file being viewed. */
function openDiagram(id: string, from: Element) {
  const thread = from.closest('[data-thread]')
  if (thread) return openFileViewer(id, threadFiles(thread))
  const v = useFileViewer.getState()
  if (!v.open) return openFileViewer(id)
  const list = v.list.filter((p) => p !== id)
  const at = Math.min(v.index + 1, list.length)
  v.setList([...list.slice(0, at), id, ...list.slice(at)], at)
}

export function Diagram({ code, className }: { code: string; className?: string }) {
  const t = useT()
  const { svg, failed } = useDiagramSvg(code)
  const [showCode, setShowCode] = React.useState(false)
  const id = React.useMemo(() => diagramId(code), [code])
  React.useEffect(() => {
    if (svg && !failed) remember(id, code)
  }, [svg, failed, id, code])
  // While a block streams, the last drawing stays (faded) over a code that does not parse yet; a code that still does
  // not parse a moment later is final: its code and the error show, not a drawing of an older version.
  const [stale, setStale] = React.useState(false)
  React.useEffect(() => {
    setStale(false)
    if (!failed) return
    const timer = setTimeout(() => setStale(true), 2000)
    return () => clearTimeout(timer)
  }, [failed, code])

  if (!svg || showCode || stale)
    return (
      <div className={cn('relative', className)}>
        <CodeBlock code={code} language="mermaid" />
        {svg && !stale && (
          <button type="button" onClick={() => setShowCode(false)} className="absolute top-1 right-10 inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground">
            <Workflow className="size-3.5" /> {t('diagram.show')}
          </button>
        )}
        {!svg && !failed && <span className="absolute top-1.5 right-10 text-[11px] text-muted-foreground">{t('diagram.drawing')}</span>}
        {stale && <span className="absolute top-1.5 right-10 text-[11px] text-destructive">{t('diagram.error')}</span>}
      </div>
    )

  return (
    <figure className={cn('group relative min-w-0 overflow-hidden rounded-lg border bg-card', failed && 'opacity-70', className)} data-testid="diagram" data-mx-file={failed ? undefined : id}>
      <button
        type="button"
        onClick={(e) => openDiagram(id, e.currentTarget)}
        aria-label={t('diagram.enlarge')}
        className="mx-diagram flex w-full cursor-zoom-in justify-center overflow-x-auto p-3 outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-inset [&_svg]:h-auto [&_svg]:max-w-full"
        dangerouslySetInnerHTML={{ __html: svg }}
      />
      <div className="absolute top-1.5 right-1.5 flex items-center gap-0.5 rounded-md bg-popover/90 opacity-0 transition-opacity group-hover:opacity-100 focus-within:opacity-100 max-md:opacity-100 pointer-coarse:opacity-100">
        <button type="button" onClick={(e) => openDiagram(id, e.currentTarget)} aria-label={t('diagram.enlarge')} title={t('diagram.enlarge')} className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground">
          <Maximize2 className="size-3.5" />
        </button>
        <button type="button" onClick={() => setShowCode(true)} aria-label={t('diagram.code')} title={t('diagram.code')} className="inline-flex size-7 items-center justify-center rounded-md text-muted-foreground hover:bg-accent hover:text-foreground">
          <Code2 className="size-3.5" />
        </button>
        <DiagramSave code={code} />
        <CopyButton text={code} />
      </div>
    </figure>
  )
}
