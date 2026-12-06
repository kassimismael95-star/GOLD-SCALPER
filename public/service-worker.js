
const CACHE_NAME = 'gold-mobile-ea-v3';
const APP_SHELL_URL = '/';

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);

      // Keep a copy of the application shell for offline loading.
      try {
        await cache.add(APP_SHELL_URL);
      } catch (error) {
        console.warn('Could not cache the application shell:', error);
      }

      // Activate the new worker without waiting for the old one to close.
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

  // Only handle requests belonging to this website.
  if (url.origin !== self.location.origin) return;

  // Never cache API responses, authentication, licences,
  // MT5 account information, credentials or trading commands.
  if (
    /\/(api|auth|payments?|accounts?|licenses?|licences?|wallet|admin)(\/|$)/i.test(
      url.pathname
    )
  ) {
    return;
  }

  // Always request the newest application page first.
  if (request.mode === 'navigate') {
    event.respondWith(
      (async () => {
        try {
          const response = await fetch(request, {
            cache: 'no-cache',
          });

          if (response.ok) {
            const cache = await caches.open(CACHE_NAME);
            await cache.put(APP_SHELL_URL, response.clone());
          }

          return response;
        } catch {
          const cached = await caches.match(APP_SHELL_URL);

          if (cached) return cached;

          return new Response(
            'You are offline. Reconnect to use GOLD MOBILE EA.',
            {
              status: 503,
              headers: {
                'Content-Type': 'text/plain; charset=utf-8',
              },
            }
          );
        }
      })()
    );

    return;
  }

  // Cache only frontend assets. Never cache API data.
  const isFrontendAsset =
    ['script', 'style', 'image', 'font'].includes(request.destination) ||
    url.pathname === '/manifest.json' ||
    url.pathname === '/icons/icon.svg';

  if (!isFrontendAsset) return;

  event.respondWith(
    (async () => {
      const cache = await caches.open(CACHE_NAME);

      try {
        const response = await fetch(request, {
          cache: 'no-cache',
        });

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
            'Content-Type': 'text/plain; charset=utf-8',
          },
        });
      }
    })()
  );
});
