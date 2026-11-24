// CACHE and URLS are provided by the Vite build. No user data or API responses are cached.
self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache =>
    cache.addAll(URLS.map(url => new Request(url, { cache: 'reload' })))))
})

self.addEventListener('activate', event => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith('comfy-canvas-shell-') && key !== CACHE) await caches.delete(key)
    }
    await self.clients.claim()
  })())
})

self.addEventListener('fetch', event => {
  const { request } = event
  const url = new URL(request.url)
  if (request.method !== 'GET' || url.origin !== self.location.origin) return
  if (request.mode === 'navigate' && /^\/v2\/canvas(?:\/|$)/.test(url.pathname)) {
    event.respondWith(fetch(request).catch(async () => {
      const page = await (await caches.open(CACHE)).match('/index.html')
      return page || Response.error()
    }))
  } else if (URLS.includes(url.pathname) && url.pathname !== '/index.html') {
    event.respondWith(caches.open(CACHE).then(async cache => await cache.match(url.pathname) || fetch(request)))
  }
})
