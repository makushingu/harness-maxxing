/* Harness Maxxing service worker — hand-written, no dependency.
 * Built by the `maxxing-sw` Vite plugin (vite.config.ts): the VERSION and PRECACHE placeholders are replaced at
 * build time, so every build gets its own cache names and the browser sees a new sw.js (update flow).
 *
 * Strategies
 *   navigations (HTML)      network-first, never cached (index.html is no-store) → offline.html on failure
 *   /assets/* (hashed)      cache-first (immutable), filled at install (app shell) and on demand (lazy chunks)
 *   other static files      stale-while-revalidate (icons, fonts, manifest, favicon)
 *   /api/*, /ext/*, non-GET, cross-origin   never touched (straight to the network)
 *
 * Web Push ("Harness has finished", server/maxxing/webpush.py): the server sends an EMPTY push; the worker then asks
 * POST /api/push/pending (same origin, the app's cookie) what to show, one notification per session or per event of
 * the Notifications feed (with its Allow / Deny buttons when it waits for an answer); a tap opens it.
 */
const VERSION = "40abf6cdbbe3"
const PRECACHE = ["/assets/index-DbZNljQ0.js","/assets/rolldown-runtime-BLXQ4ufn.js","/assets/vendor-react-3TXWmzc3.js","/assets/ui-CUeov2Pa.js","/assets/react-DBQTeDaK.js","/assets/middleware-CpWMw2yu.js","/assets/preload-helper-DdBB-4Xk.js","/assets/vendor-query-D-w3okkr.js","/assets/media-BgTEhH-V.js","/assets/pwa-CzX7J1kQ.js","/assets/queries-Do77N96H.js","/assets/files-DMaT8kx1.js","/assets/toast-DfmaRtxp.js","/assets/vendor-ui-cVQchWX6.js","/assets/agents-qm_4EIAy.js","/assets/prefetchIdle-DgxFko0Y.js","/assets/refresh-cw-W692-kXB.js","/assets/createLucideIcon-WHtlxGXT.js","/assets/sparkles-DJPb-Hf4.js","/assets/triangle-exclamation-point-DbjW_WpZ.js","/assets/utils-Bpmu6cSd.js","/assets/vendor-router-CUqnEfO5.js","/assets/button-b9x-30Lm.js","/assets/spinner-B1TDiLHx.js","/assets/tooltip-Yxvvyj-Z.js","/assets/circle-check-BAHho56X.js","/assets/chevron-right-DEGj1RXb.js","/assets/HealthIndicator-CccVWYCc.js","/assets/icon-heVgmVck.js","/assets/archive-BWYg7snp.js","/assets/chart-column-DC-MEjQB.js","/assets/bell-DnRkNbCB.js","/assets/bot-CSOvSiDe.js","/assets/brain-CoZaD_bu.js","/assets/calendar-clock-CsfWkvuE.js","/assets/calendar-days-3QIZ_A5a.js","/assets/clock-DJtEijoP.js","/assets/cloud--lYcWzeV.js","/assets/code-xml-DwfE5tJ7.js","/assets/cpu-NwFxV6zo.js","/assets/network-Das3YGQm.js","/assets/download-DMQGcBCR.js","/assets/eye-v8msH7BZ.js","/assets/file-DWLXVAlv.js","/assets/file-text-CfE9ulFo.js","/assets/flag-D8mVRq2-.js","/assets/folder-Xf5H3Agy.js","/assets/gauge-DPz118Up.js","/assets/git-branch-0QpLwzJ8.js","/assets/globe-C7LeRSjz.js","/assets/hammer-DbrhBe2R.js","/assets/house-CJ9n6A7z.js","/assets/inbox-DiDVFHWB.js","/assets/star-GyNyMkuC.js","/assets/layout-grid-DK1psduA.js","/assets/list-DKKv-nyE.js","/assets/list-checks-DBkgogi3.js","/assets/lock-gkZJsnJZ.js","/assets/mail-Viqwmbp4.js","/assets/message-square-1dLEPyRl.js","/assets/messages-square-TiOw3kd-.js","/assets/mic-DVZdXU2u.js","/assets/monitor-Btl51vna.js","/assets/moon-C0LvNUoK.js","/assets/sun-Cmgz41eI.js","/assets/rss-BszqaGRj.js","/assets/search-DJ2OQ69L.js","/assets/send-D1XJuaR9.js","/assets/server-DNFsD-_t.js","/assets/shopping-bag-BjDtUGZl.js","/assets/tag-ChDnvQZB.js","/assets/terminal-BOqjYeEU.js","/assets/timer-Dw5XLmMt.js","/assets/upload-CcfL_yuD.js","/assets/user-BVmyotrp.js","/assets/users-DKsotc7A.js","/assets/wrench-CjQ6d_bW.js","/assets/zap-DZkERaB_.js","/assets/notebook-pen-DYUhtnO1.js","/assets/book-open-BONi9HLF.js","/assets/bug-CtrBDPEZ.js","/assets/image-648UNeq9.js","/assets/clapperboard-B0FKHdM3.js","/assets/graduation-cap-Dec_2364.js","/assets/folder-plus-D4Um5xoU.js","/assets/credit-card-DMeLumfw.js","/assets/app-window-C5bhbjWd.js","/assets/arrow-right-C9OG0GUf.js","/assets/external-link-B2ZmnWzX.js","/assets/info-V_j-qEdI.js","/assets/plus-DRBoDsgB.js","/assets/check-D7eh_JGz.js","/assets/x-BC9-FzpM.js","/assets/pencil-CVLXbXm3.js","/assets/trash-D4uQ8IP5.js","/assets/funnel-DDA2eaFh.js","/assets/message-circle-Bwzt0zhZ.js","/assets/lightbulb-CUgTNhjY.js","/assets/file-plus-DAFiYp2y.js","/assets/rotate-ccw-clock-CxbfPDNV.js","/assets/play-Gvp5XxTI.js","/assets/plug-NVIICFvT.js","/assets/folder-open-DXqDrUe-.js","/assets/users-round-swZgwvm0.js","/assets/boxes-CbFjJIq2.js","/assets/circle-exclamation-point-BPYtmqsX.js","/assets/eye-off-MVtGIXfd.js","/assets/undo-2-CMo0ZRd4.js","/assets/badge-B2wWciYV.js","/assets/dialog-CL8zqW1-.js","/assets/sheet-drag-SBXNzSs5.js","/assets/popover-DQNvGYoV.js","/assets/skeleton-BwYt5nE4.js","/assets/presence-DadRiBDm.js","/assets/progress-CsIk8ueC.js","/assets/sensitive-BUp2m1zX.js","/assets/nav-BwxXGw_b.js","/assets/JarvisIcon-Bl_V0lv5.js","/assets/format-BQgQerYt.js","/assets/index-BQ_TuRsx.css","/assets/inter-latin-wght-normal-Dx4kXJAl.woff2"]
const SHELL = `mx-shell-${VERSION}`
const ASSETS = `mx-assets-${VERSION}`
const OFFLINE = '/offline.html'

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const shell = await caches.open(SHELL)
      await shell.addAll([OFFLINE, '/manifest.webmanifest', '/favicon.svg', '/icons/icon-192.png'])
      const assets = await caches.open(ASSETS)
      await assets.addAll(PRECACHE)
      // First install: take over immediately. Updates wait for the page to ask (SKIP_WAITING).
      if (!self.registration.active) await self.skipWaiting()
    })(),
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const keep = new Set([SHELL, ASSETS])
      for (const k of await caches.keys()) if (k.startsWith('mx-') && !keep.has(k)) await caches.delete(k)
      if (self.registration.navigationPreload) await self.registration.navigationPreload.enable().catch(() => {})
      await self.clients.claim()
    })(),
  )
})

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting()
  if (event.data && event.data.type === 'VERSION') event.ports[0] && event.ports[0].postMessage(VERSION)
})

const bypass = (url) => url.pathname.startsWith('/api/') || url.pathname === '/api' || url.pathname.startsWith('/ext/') || url.pathname === '/sw.js'

// Shared to the installed app from another one (manifest share_target: a photo, a file, a link, a text): kept in a
// cache of this browser, then the app opens a new session with it (web/src/pwa/share.ts). Nothing is sent before the
// user sends the message.
const SHARE = 'mx-share'
const keepShare = async (req) => {
  try {
    const form = await req.formData()
    const files = form.getAll('files').filter((f) => f && typeof f === 'object' && 'name' in f).slice(0, 10)
    const words = ['title', 'text', 'url'].map((k) => String(form.get(k) || '').trim()).filter((v, i, a) => v && a.indexOf(v) === i)
    await caches.delete(SHARE)
    const cache = await caches.open(SHARE)
    for (let i = 0; i < files.length; i++) await cache.put(`/__share/${i}`, new Response(files[i]))
    await cache.put('/__share/meta', new Response(JSON.stringify({ text: words.join('\n'), files: files.map((f) => ({ name: f.name || 'file', type: f.type || '' })) })))
  } catch (e) {
    /* nothing kept: the app opens anyway */
  }
  return Response.redirect('/sessions?shared=1', 303)
}

self.addEventListener('fetch', (event) => {
  const req = event.request
  if (req.method === 'POST' && new URL(req.url).origin === self.location.origin && new URL(req.url).pathname === '/share') {
    event.respondWith(keepShare(req))
    return
  }
  if (req.method !== 'GET') return
  const url = new URL(req.url)
  if (url.origin !== self.location.origin || bypass(url)) return

  if (req.mode === 'navigate') {
    event.respondWith(
      (async () => {
        try {
          const preload = await event.preloadResponse
          if (preload) return preload
          return await fetch(req)
        } catch (e) {
          return (await caches.match(OFFLINE)) || new Response('You are offline - the server could not be reached.', { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } })
        }
      })(),
    )
    return
  }

  if (url.pathname.startsWith('/assets/')) {
    event.respondWith(
      (async () => {
        const cache = await caches.open(ASSETS)
        const hit = await cache.match(req)
        if (hit) return hit
        const res = await fetch(req)
        if (res.ok && !(res.headers.get('content-type') || '').startsWith('text/html'))
          cache.put(req, res.clone()).catch(() => {})
        return res
      })(),
    )
    return
  }

  // Other same-origin static files (icons, fonts, manifest…): stale-while-revalidate.
  // Anything without a file extension or ending in .html is left to the network (SPA routes, documents).
  if (!/\.[a-z0-9]+$/i.test(url.pathname) || url.pathname.endsWith('.html')) return
  event.respondWith(
    (async () => {
      const cache = await caches.open(SHELL)
      const hit = await cache.match(req)
      const net = fetch(req)
        .then((res) => {
          if (res.ok && res.type === 'basic') cache.put(req, res.clone()).catch(() => {})
          return res
        })
        .catch(() => hit || Response.error())
      if (hit) {
        event.waitUntil(net.catch(() => {}))
        return hit
      }
      return net
    })(),
  )
})

// ---- Web Push --------------------------------------------------------------------------------------------
const deviceId = async (endpoint) => {
  const h = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(endpoint))
  return Array.from(new Uint8Array(h)).map((b) => b.toString(16).padStart(2, '0')).join('').slice(0, 16)
}

self.addEventListener('push', (event) => {
  event.waitUntil(
    (async () => {
      let items = null // null = the server could not be asked: a generic notification (every push must show one)
      try {
        const sub = await self.registration.pushManager.getSubscription()
        if (sub) {
          const r = await fetch('/api/push/pending', {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'Content-Type': 'application/json', 'X-Maxxing': '1' },
            body: JSON.stringify({ device: await deviceId(sub.endpoint) }),
          })
          if (r.ok) items = (await r.json()).items || []
        }
      } catch (e) {
        items = null
      }
      if (items && !items.length) return // already shown by a push that came before this one
      // The page being looked at rings by itself (toast), except on iOS where every push must show a notification.
      const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      if (items && !/iPad|iPhone|iPod/.test(self.navigator.userAgent) && wins.some((c) => c.visibilityState === 'visible' && c.focused)) return
      for (const m of items || [{ title: 'Harness', body: '', url: '/', tag: 'mx-push' }]) {
        await self.registration.showNotification(m.title, {
          body: m.body,
          tag: m.tag || undefined,
          icon: '/icons/icon-192.png',
          badge: '/icons/icon-192.png',
          data: { url: m.url || '/', event: m.event || 0 },
          // the buttons of a request waiting for an answer (Android and computers; an iPhone shows none: a tap opens it)
          ...(m.event && m.actions && m.actions.length ? { actions: m.actions.map((a) => ({ action: a.id, title: a.label })), requireInteraction: true } : {}),
        })
      }
    })(),
  )
})

self.addEventListener('notificationclick', (event) => {
  event.notification.close()
  const data = event.notification.data || {}
  const url = new URL(data.url || '/', self.location.origin)
  if (url.origin !== self.location.origin) return
  event.waitUntil(
    (async () => {
      // A button (Allow, Deny...): answer the event of the feed from here. Not signed in any more, or it failed:
      // open the app on it instead, the answer is given there.
      if (event.action && data.event) {
        try {
          const r = await fetch(`/api/feed/${data.event}/act/${encodeURIComponent(event.action)}`, {
            method: 'POST',
            credentials: 'same-origin',
            headers: { 'X-Maxxing': '1' },
          })
          if (r.ok) return
        } catch (e) {
          /* opened below */
        }
      }
      const wins = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
      const open = wins.find((c) => new URL(c.url).origin === url.origin)
      if (open) {
        await open.focus().catch(() => {})
        if ('navigate' in open) await open.navigate(url.href).catch(() => {})
      } else await self.clients.openWindow(url.href)
    })(),
  )
})
