
const CACHE_NAME = 'gold-mobile-ea-v5';
const CACHE_PREFIX = 'gold-mobile-ea-';
const APP_SHELL_URL = '/';

const BRANDING_ASSETS = [
  '/manifest.json',
  '/icons/icon.svg',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(
    (async () => {
      const cache = await caches.open(CACHE_NAME);

      // Cache the latest application shell.
      try {
        const response = await fetch(APP_SHELL_URL, {
          cache: 'reload',
        });

        if (response.ok) {
          await cache.put(APP_SHELL_URL, response);
        }
      } catch (error) {
        console.warn(
          'Could not cache the application shell:',
          error
        );
      }

      // Cache each branding asset independently.
      // A missing optional asset must not prevent installation.
      await Promise.all(
        BRANDING_ASSETS.map(async (asset) => {
          try {
            const response = await fetch(asset, {
              cache: 'reload',
            });

            if (response.ok) {
              await cache.put(asset, response);
            } else {
              console.warn(
                'Branding asset returned an unsuccessful response:',
                asset,
                response.status
              );
            }
          } catch (error) {
            console.warn(
              'Could not cache branding asset:',
              asset,
              error
            );
          }
        })
      );

      // Wait for the user to choose Update Now.
    })()
  );
});

// Activate the new worker only when the user requests it.
self.addEventListener('message', (event) => {
  if (event.data?.type === 'SKIP_WAITING') {
    event.waitUntil(self.skipWaiting());
  }
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    (async () => {
      const cacheNames = await caches.keys();

      // Delete only older GOLD MOBILE EA caches.
      await Promise.all(
        cacheNames
          .filter(
            (name) =>
              name.startsWith(CACHE_PREFIX) &&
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

  // Handle this website only.
  if (url.origin !== self.location.origin) return;

  // Never intercept sensitive application endpoints.
  if (
    /\/(api|auth|payments?|accounts?|licenses?|licences?|wallet|admin)(\/|$)/i.test(
      url.pathname
    )
  ) {
    return;
  }

  // Application navigation: network first.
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

  const isBrandingAsset =
    BRANDING_ASSETS.includes(url.pathname);

  const isFrontendAsset =
    ['script', 'style', 'image', 'font'].includes(
      request.destination
    );

  if (!isBrandingAsset && !isFrontendAsset) return;

  // Frontend and branding assets: network first.
  // Cached copies are used only when the network fails.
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

        return new Response(
          'Asset unavailable while offline.',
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
});
