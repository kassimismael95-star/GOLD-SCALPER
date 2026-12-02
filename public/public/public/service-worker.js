
const CACHE_NAME = 'gold-mobile-ea-v1';

self.addEventListener('install', (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then(async (cache) => {
      await cache.add('/');
      await self.skipWaiting();
    })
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

  // Only handle this website's own files.
  if (url.origin !== self.location.origin) return;

  // Never cache API, authentication, account, licence,
  // payment, wallet, or other personal data.
  if (
    /\/(api|auth|payments?|accounts?|licenses?|licences?|wallet|admin)(\/|$)/i.test(
      url.pathname
    )
  ) {
    return;
  }

  // Website navigation: try the live website first.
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
            new Response('You are offline. Please reconnect to use Gold Scalper.', {
              status: 503,
              headers: {
                'Content-Type': 'text/plain; charset=utf-8'
              }
            })
          );
        }
      })()
    );

    return;
  }

  // Cache static frontend assets for faster loading.
  if (
    /\.(js|css|png|jpg|jpeg|webp|svg|ico|woff2?)$/i.test(
      url.pathname
    ) ||
    url.pathname === '/manifest.json'
  ) {
    event.respondWith(
      (async () => {
        const cached = await caches.match(request);

        if (cached) return cached;

        const response = await fetch(request);

        if (response.ok) {
          const cache = await caches.open(CACHE_NAME);
          await cache.put(request, response.clone());
        }

        return response;
      })()
    );
  }
});
