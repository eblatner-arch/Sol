const CACHE_NAME = 'sol-shell-v2';

self.addEventListener('install', () => {
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k)))
    )
  );
  self.clients.claim();
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  // Never cache API, SSE, MCP, OAuth, or HTML navigations so PWA data and upgrades are always live
  if (
    event.request.method !== 'GET' ||
    event.request.mode === 'navigate' ||
    url.pathname.includes('/api/') ||
    url.pathname.startsWith('/mcp') ||
    url.pathname.startsWith('/oauth/') ||
    url.pathname.startsWith('/.well-known/') ||
    url.pathname.endsWith('/index.html') ||
    url.pathname.endsWith('/manifest.json')
  ) {
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => caches.match(event.request))
  );
});
