// What another app shared to the installed one (manifest share_target, kept by the service worker: web/sw/sw.js).
import { isStandalone } from './index'

const SHARE = 'mx-share'

/** The cache of share `id` (`shared=<id>` in the address the worker opens; `1` = a worker of an older version that
 *  kept a single share). */
const cacheName = (id: string) => (id === '1' ? SHARE : `${SHARE}-${id}`)

/** Drop shares never read (the app was closed before it opened them): older than an hour. */
async function dropStale() {
  const now = Date.now()
  for (const k of await caches.keys()) {
    const m = /^mx-share-(\d+)-/.exec(k)
    if (m && now - Number(m[1]) > 3600_000) await caches.delete(k)
  }
}

/** The text and the files of share `id`, once: null when nothing waits. */
export async function takeShare(id: string): Promise<{ text: string; files: File[] } | null> {
  if (!('caches' in window) || !/^[\w-]{1,40}$/.test(id)) return null
  try {
    // Only the installed app is a share target. In a browser tab the same request could come from a form of another
    // site: what it carries is dropped, never typed in a composer.
    if (!isStandalone()) {
      for (const k of await caches.keys()) if (k === SHARE || k.startsWith(`${SHARE}-`)) await caches.delete(k)
      return null
    }
    void dropStale().catch(() => {})
    const name = cacheName(id)
    if (!(await caches.has(name))) return null
    const cache = await caches.open(name)
    const meta = await cache.match('/__share/meta')
    if (!meta) return null
    const m = (await meta.json()) as { text: string; files: { name: string; type: string }[] }
    const files: File[] = []
    for (let i = 0; i < m.files.length; i++) {
      const r = await cache.match(`/__share/${i}`)
      if (r) files.push(new File([await r.blob()], m.files[i].name, { type: m.files[i].type }))
    }
    await caches.delete(name)
    return { text: m.text || '', files }
  } catch {
    return null
  }
}
