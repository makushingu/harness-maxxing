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
const VERSION = "51ec1ff1de00"
const PRECACHE = ["/assets/index-ifLDdBcH.js","/assets/rolldown-runtime-BLXQ4ufn.js","/assets/vendor-react-atJqy6ht.js","/assets/ui-BZSHZDh3.js","/assets/react-kPZZ6q_m.js","/assets/middleware-CpWMw2yu.js","/assets/preload-helper-DdBB-4Xk.js","/assets/vendor-query-4KXfypsD.js","/assets/media-IO1k48mM.js","/assets/pwa-BY-012hq.js","/assets/queries-DqodE_1j.js","/assets/files-BkbU4x_X.js","/assets/toast-44vKV0u8.js","/assets/vendor-ui-DPNTBBih.js","/assets/agents-BsmDA4PQ.js","/assets/prefetchIdle-CP-M41eg.js","/assets/refresh-cw-DYPOONR2.js","/assets/createLucideIcon-CeH2NBOg.js","/assets/sparkles-J8wOpRVg.js","/assets/triangle-exclamation-point-Dmjp_Ykh.js","/assets/utils-DR6hqZEe.js","/assets/vendor-router-Dy5wvxVK.js","/assets/button-BcVwkm-g.js","/assets/spinner-DKth2qT5.js","/assets/tooltip-CTjR_1u8.js","/assets/circle-check-COZQ8WqN.js","/assets/store-B4EEBTLz.js","/assets/chevron-right-DRaO_ssi.js","/assets/HealthIndicator-DgcN5ZbM.js","/assets/check-BWffejgi.js","/assets/circle-exclamation-point-4H_fcKeO.js","/assets/cpu-DFRcJmD4.js","/assets/eye-off-D9QNqsRt.js","/assets/eye-DEY30OoC.js","/assets/memory-stick-CB8DQvOW.js","/assets/info-CLZxoph7.js","/assets/moon-clLEdSmh.js","/assets/sun-BY76iBMc.js","/assets/undo-2-Dp3wTKVD.js","/assets/badge-D5DCavQQ.js","/assets/dialog-UOlMQUZw.js","/assets/x-BzlZS0JT.js","/assets/sheet-drag-EXdOviYw.js","/assets/popover-DMqyVNsA.js","/assets/skeleton-3xcmiBZW.js","/assets/presence-CtAjOA_-.js","/assets/progress-DgUwnpFp.js","/assets/sensitive-BsDQHvgP.js","/assets/nav-BUjJ2sll.js","/assets/building-complex-Bnlmkc3F.js","/assets/bot-BpJiwXN3.js","/assets/boxes-BZdJtAvO.js","/assets/folder-open-BCnriHi_.js","/assets/git-branch-CpT22i5W.js","/assets/icon-o7FTr8LF.js","/assets/archive-DjH3JoP6.js","/assets/chart-column-DsMJMIZM.js","/assets/bell-DQl_P2zv.js","/assets/brain-DK8v6PwD.js","/assets/calendar-clock-m5JYErs_.js","/assets/calendar-days-D9DUMWtK.js","/assets/clock-DXQ-SoId.js","/assets/cloud-Bvd9taOB.js","/assets/code-xml-BoTHtP6c.js","/assets/network-kvF55AS4.js","/assets/download-Dbp13nBa.js","/assets/file-Dnt6-bw7.js","/assets/file-text-7sN9Vqd0.js","/assets/flag-Ts_411gJ.js","/assets/folder-Dtbo5Oe3.js","/assets/gauge-Cw3hIdOY.js","/assets/globe-BpJAHdrG.js","/assets/hammer-m6dlapY6.js","/assets/house-uDIrBQ7u.js","/assets/inbox-InKFzltM.js","/assets/star-BxifvWCf.js","/assets/layout-grid-CZbleMsh.js","/assets/list-DHdohR5z.js","/assets/list-checks-CRHBpP9K.js","/assets/lock-CMfutXcR.js","/assets/mail-BETEpUVD.js","/assets/message-square-DOgQDq9u.js","/assets/messages-square-D17J87jx.js","/assets/mic-DdGBtC3e.js","/assets/monitor-HOey95Cy.js","/assets/rss-DogslHga.js","/assets/search-BBh3rBEK.js","/assets/send-C9zfvESA.js","/assets/server-Cl9R-ame.js","/assets/shopping-bag-D8a0H6pZ.js","/assets/tag-Jvyj3xcN.js","/assets/terminal-IpETDIeR.js","/assets/timer-BtKX3DXQ.js","/assets/upload-DgMx7tn7.js","/assets/user-BouN3qyd.js","/assets/users-DlqehtaN.js","/assets/wrench--4FCjLfs.js","/assets/zap-CvRl4OCP.js","/assets/notebook-pen-DaziHJ0M.js","/assets/book-open-Ci9SIwIM.js","/assets/bug-BIeapwKJ.js","/assets/image-D4Sy2z6Q.js","/assets/clapperboard-BDy_9QSW.js","/assets/graduation-cap-DoWap2x_.js","/assets/folder-plus-CiRbnqdX.js","/assets/credit-card-C-HoUJkj.js","/assets/app-window-h3WxRbPY.js","/assets/arrow-right-BY0zVnVg.js","/assets/external-link-DNlXJkcz.js","/assets/plus-CR2U37pE.js","/assets/pencil-BkCfrM32.js","/assets/trash-AA2cm_PD.js","/assets/funnel-Dp5sv8QH.js","/assets/message-circle-vObcvlUd.js","/assets/lightbulb-BiOmhpt2.js","/assets/file-plus-C8FMop9z.js","/assets/rotate-ccw-clock-Ii2kA2jk.js","/assets/play-FQy2V4jO.js","/assets/plug-DSQ0fZGh.js","/assets/users-round-BfFOFw5Y.js","/assets/JarvisIcon-CgJ8QPgV.js","/assets/format-BQgQerYt.js","/assets/index-yW2Kedri.css","/assets/inter-latin-wght-normal-B-_oQOMI.woff2"]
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
