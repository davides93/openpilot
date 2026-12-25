const SCOPE = self.registration.scope;
const namespace = `openpilot-observer:${SCOPE}:`;
const CACHE = `${namespace}v1`;
const index = new URL('index.html', SCOPE).href;
const assets = new Set([
  index,
  new URL('replay.js', SCOPE).href,
  new URL('manifest.webmanifest', SCOPE).href,
  new URL('observer-192.png', SCOPE).href,
  new URL('observer-512.png', SCOPE).href,
]);

self.addEventListener('install', event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll([...assets])));
});

self.addEventListener('activate', event => {
  event.waitUntil(Promise.all([
    self.clients.claim(),
    caches.keys().then(keys => Promise.all(
      keys.filter(key => key.startsWith(namespace) && key !== CACHE)
        .map(key => caches.delete(key)),
    )),
  ]));
});

self.addEventListener('fetch', event => {
  if (event.request.method !== 'GET') return;
  const request = new URL(event.request.url);
  const file = request.href === SCOPE ? index : request.href;
  if (!assets.has(file)) return;
  event.respondWith(caches.open(CACHE).then(async cache => {
    try {
      const response = await fetch(event.request);
      if (response.ok) await cache.put(file, response.clone()).catch(() => {});
      return response;
    } catch {
      return await cache.match(file) || Response.error();
    }
  }));
});
