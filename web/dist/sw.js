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
const VERSION = "7db5c324f001"
const PRECACHE = ["/assets/index-Ch5a-8td.js","/assets/rolldown-runtime-BLXQ4ufn.js","/assets/vendor-react-3TXWmzc3.js","/assets/ui-BgmyE-5f.js","/assets/react-DBQTeDaK.js","/assets/middleware-CpWMw2yu.js","/assets/preload-helper-DdBB-4Xk.js","/assets/vendor-query-CbR4jNTq.js","/assets/media-Brnkc4gU.js","/assets/pwa-D4sR67Nh.js","/assets/queries-DeFgDPhZ.js","/assets/files-BV6xjr1Z.js","/assets/toast-PDHFTask.js","/assets/vendor-ui-BPUi5vFr.js","/assets/agents-DVj_2R_f.js","/assets/prefetchIdle-CHEft6QK.js","/assets/refresh-cw-D7PXudD4.js","/assets/createLucideIcon-Bu283v16.js","/assets/sparkles-BzFvW0YV.js","/assets/triangle-exclamation-point-ChrJ8Z4w.js","/assets/utils-tHTM5aMw.js","/assets/vendor-router-CUqnEfO5.js","/assets/button-DcSu10pY.js","/assets/spinner-DkczRg4A.js","/assets/tooltip-Cw6ANGJr.js","/assets/circle-check-C_pfZ9gM.js","/assets/store-D1nM8e9x.js","/assets/chevron-right-CnBsHlq_.js","/assets/HealthIndicator-NloFlgB8.js","/assets/check-B58vpMO2.js","/assets/circle-exclamation-point-7MmcibsR.js","/assets/cpu-CvdFkBNE.js","/assets/eye-off-CVQHazdf.js","/assets/eye-C1dNJelI.js","/assets/memory-stick-C-ownrWM.js","/assets/info-BnSBrEJB.js","/assets/moon-CjDNH8OM.js","/assets/sun-DQEmtxvq.js","/assets/undo-2-HahIqpt1.js","/assets/badge-D4d8CwRZ.js","/assets/dialog-BC4OQ512.js","/assets/x-Dkb-lCPv.js","/assets/sheet-drag-B47-zCFX.js","/assets/popover-BizN4dYU.js","/assets/skeleton-CQIlRivk.js","/assets/presence-AJ1bhvsu.js","/assets/progress-C-wV-kbc.js","/assets/sensitive-BjqNnr93.js","/assets/nav-BbOx287u.js","/assets/building-complex-BjAc7jgj.js","/assets/bot-BpoWW4gw.js","/assets/boxes-DIXpxXtQ.js","/assets/folder-open-CQ4A-W1Q.js","/assets/git-branch-CK2BM0Wi.js","/assets/icon-XUPzj599.js","/assets/archive-D9e4CIve.js","/assets/chart-column-9IjmaBZg.js","/assets/bell-BgKgJ32O.js","/assets/brain-CehB2_Nm.js","/assets/calendar-clock-CwvhqUzC.js","/assets/calendar-days-7WiW_SZ5.js","/assets/clock-B1-fOZ85.js","/assets/cloud-G79bo2q9.js","/assets/code-xml-DHgwlGOj.js","/assets/network-CuabWHkM.js","/assets/download-ConorB_Z.js","/assets/file-B-FbNdi0.js","/assets/file-text-DE9j4WFs.js","/assets/flag-CMLeuPQs.js","/assets/folder-BTanC4r7.js","/assets/gauge-BCwtrxvg.js","/assets/globe-BD9Wzsmo.js","/assets/hammer-BVbUEWV-.js","/assets/house-wrmWN4ey.js","/assets/inbox-qMpxIgJG.js","/assets/star-D3mCZLaI.js","/assets/layout-grid-BlW1ARSp.js","/assets/list-Bcn0Zusp.js","/assets/list-checks-BaIs9ykY.js","/assets/lock-NJuzImr_.js","/assets/mail-om6kJE4R.js","/assets/message-square-IGEYk-L2.js","/assets/messages-square-CTYheU-u.js","/assets/mic-Bevch0E9.js","/assets/monitor-BOPXQ8eH.js","/assets/rss-Cap33HLr.js","/assets/search-G5ZFAslm.js","/assets/send-C4xIWaL2.js","/assets/server-DCWZ7hNj.js","/assets/shopping-bag-C_EMPaZU.js","/assets/tag-KudwXrm8.js","/assets/terminal-hrImFpxC.js","/assets/timer-Dwo4ScrG.js","/assets/upload-DKrwHZqZ.js","/assets/user-C3t8KT54.js","/assets/users-nrVabsEm.js","/assets/wrench-DQ9wpV18.js","/assets/zap-_7In3nF1.js","/assets/notebook-pen-BK2nHUOX.js","/assets/book-open-Bura_Y4H.js","/assets/bug-WYWlWP74.js","/assets/image-DExfw4Z1.js","/assets/clapperboard-bEvb85yk.js","/assets/graduation-cap-1-y9W_iQ.js","/assets/folder-plus-D4PdU2ZC.js","/assets/credit-card-wiInL-Xk.js","/assets/app-window-BNj6m9HQ.js","/assets/arrow-right-BNk4unu-.js","/assets/external-link-C0pL88vj.js","/assets/plus-CRzYGw8F.js","/assets/pencil-CgywVYa8.js","/assets/trash-B3B0XYH3.js","/assets/funnel-tqO6lTTP.js","/assets/message-circle-B_b0tZf5.js","/assets/lightbulb-jZU3sBg0.js","/assets/file-plus-BseLiXrY.js","/assets/rotate-ccw-clock-Dniaar90.js","/assets/play-QMOasHb8.js","/assets/plug-CyH6D5hd.js","/assets/users-round-D3lxN5MI.js","/assets/JarvisIcon-CILrpwq_.js","/assets/format-BQgQerYt.js","/assets/index-Z91OB6We.css","/assets/inter-latin-wght-normal-Dx4kXJAl.woff2"]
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
  const id = `${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
  try {
    const form = await req.formData()
    const files = form.getAll('files').filter((f) => f && typeof f === 'object' && 'name' in f).slice(0, 10)
    const words = ['title', 'text', 'url'].map((k) => String(form.get(k) || '').trim()).filter((v, i, a) => v && a.indexOf(v) === i)
    // One cache per share, named in the redirect: a second share arriving while the app reads the first one
    // neither replaces nor deletes it (web/src/pwa/share.ts)
    const cache = await caches.open(`${SHARE}-${id}`)
    for (let i = 0; i < files.length; i++) await cache.put(`/__share/${i}`, new Response(files[i]))
    await cache.put('/__share/meta', new Response(JSON.stringify({ text: words.join('\n'), files: files.map((f) => ({ name: f.name || 'file', type: f.type || '' })) })))
  } catch (e) {
    /* nothing kept: the app opens anyway */
  }
  return Response.redirect(`/sessions?shared=${id}`, 303)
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
