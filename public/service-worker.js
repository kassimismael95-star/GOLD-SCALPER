
const CACHE_NAME = 'gold-mobile-ea-v2';

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);
      await cache.add('/');
      await self.skipWaiting();
    })()
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const cacheNames = await caches.keys();

      await Promise.all(
        cacheNames
          .filter(
            (name) =>
              name.startsWith('gold-mobile-ea-') &&
              name !== CACHE_NAME
          )
          .map((name) => caches.delete(name))
      );

      await self.clients.claim();
    })()
  );
});

self.addEventListener('fetch', (event) => {
  const request = event.request;

  if (request.method !== 'GET') return;

  const url = new URL(request.url);

  if (url.origin !== self.location.origin) return;

  // Never cache API or private account data.
  if (
    /\/(api|auth|payments?|accounts?|licenses?|licences?|wallet|admin)(\/|$)/i.test(
      url.pathname
    )
  ) {
    return;
  }

  // Always try the latest website page first.
  if (request.mode === 'navigate') {
    event.respondWith(
      (async () => {
        try {
          const response = await fetch(request);

          if (response.ok) {
            const cache = await caches.open(CACHE_NAME);
            await cache.put('/', response.clone());
          }

          return response;
        } catch {
          return (
            (await caches.match('/')) ||
            new Response(
              'You are offline. Please reconnect to use Gold Scalper.',
              {
                status: 503,
                headers: {
                  'Content-Type': 'text/plain; charset=utf-8'
                }
              }
            )
          );
        }
      })()
    );

    return;
  }

  // Network-first for frontend assets so updated code is used.
  if (
    /\.(js|css|png|jpg|jpeg|webp|svg|ico|woff2?)$/i.test(
      url.pathname
    ) ||
    url.pathname === '/manifest.json'
  ) {
    event.respondWith(
      (async () => {
        const cache = await caches.open(CACHE_NAME);

        try {
          const response = await fetch(request);

          if (response.ok) {
            await cache.put(request, response.clone());
          }

          return response;
        } catch {
          const cached = await cache.match(request);

          if (cached) return cached;

          return new Response('Asset unavailable while offline.', {
            status: 503,
            headers: {
              'Content-Type': 'text/plain; charset=utf-8'
            }
          });
        }
      })()
    );
  }
});
