/* SODA console service worker (hand-written).
 *
 * - Precaches the app shell only: "/" (index.html) and the hashed build assets.
 *   The build replaces the two placeholders below (vite.config.ts, `swPrecache`).
 * - Never touches /api/*, /runner/*, WebSockets, non-GET requests or other origins:
 *   those go straight to the network and nothing about them is cached.
 * - Navigations: network first; offline → the cached shell.
 * - A new version waits until the page asks for it (the "업데이트" banner posts SKIP_WAITING).
 */
const BUILD_ID = '__SODA_BUILD_ID__'
const PRECACHE = /*__SODA_PRECACHE__*/ ['/']
const CACHE = `soda-shell-${BUILD_ID}`
const SHELL = '/'
const PRECACHED = new Set(PRECACHE)

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE).then((cache) =>
      // credentials: 'omit' — the shell and assets are public; no cookie goes with them.
      cache.addAll(PRECACHE.map((url) => new Request(url, { cache: 'reload', credentials: 'omit' }))),
    ),
  )
})

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      for (const key of await caches.keys()) {
        if (key.startsWith('soda-shell-') && key !== CACHE) await caches.delete(key)
      }
      await self.clients.claim()
    })(),
  )
})

self.addEventListener('message', (event) => {
  if (event.data && event.data.type === 'SKIP_WAITING') self.skipWaiting()
})

/** Requests the service worker must leave alone. */
function bypass(request, url) {
  if (request.method !== 'GET') return true
  if (url.origin !== self.location.origin) return true
  if (url.pathname === '/api' || url.pathname.startsWith('/api/')) return true
  if (url.pathname.startsWith('/runner/')) return true
  if (request.headers.get('upgrade')) return true
  return false
}

self.addEventListener('fetch', (event) => {
  const request = event.request
  const url = new URL(request.url)
  if (bypass(request, url)) return

  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).catch(
        async () => (await caches.match(SHELL, { cacheName: CACHE, ignoreVary: true })) || Response.error(),
      ),
    )
    return
  }

  if (PRECACHED.has(url.pathname)) {
    event.respondWith(
      // ignoreVary: the precache request had no Accept-Encoding/Origin, the page's request does.
      caches
        .match(request, { cacheName: CACHE, ignoreSearch: true, ignoreVary: true })
        .then((hit) => hit || fetch(request)),
    )
  }
  // Everything else: network only, not cached.
})
