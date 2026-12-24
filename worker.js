
/**
 * WIX GOLD SCALPER
 * Health-aware Cloudflare authorization gateway.
 *
 * This Worker is exclusively for the WIX Gold Scalper project.
 *
 * Required environment variables:
 * WIX_WEB1_ORIGIN
 * WIX_WEB2_ORIGIN
 * WIX_WEB3_ORIGIN
 *
 * Routes:
 * GET  /health
 * POST /api/wix/ea/authorize
 */

const HEALTH_PATH = "/api/health";
const AUTH_PATH = "/api/wix/ea/authorize";

const HEALTH_CACHE_MS = 10000;
const REQUEST_TIMEOUT_MS = 8000;

// Short-lived per-isolate cache.
// Cloudflare may run multiple isolates, so this is not
// a globally shared health database.
let healthCache = {
  checkedAt: 0,
  healthy: []
};

let selectionCursor = 0;


function configuredOrigins(env) {
  return [
    ["WEB1", env.WIX_WEB1_ORIGIN],
    ["WEB2", env.WIX_WEB2_ORIGIN],
    ["WEB3", env.WIX_WEB3_ORIGIN]
  ]
    .filter(([, value]) =>
      typeof value === "string" && value.trim()
    )
    .map(([name, value]) => [
      name,
      value.trim().replace(/\/+$/, "")
    ]);
}


async function fetchWithTimeout(url, init = {}) {
  const controller = new AbortController();

  const timer = setTimeout(
    () => controller.abort(),
    REQUEST_TIMEOUT_MS
  );

  try {
    return await fetch(url, {
      ...init,
      signal: controller.signal,
      redirect: "manual"
    });
  } finally {
    clearTimeout(timer);
  }
}


async function probeOne([name, origin]) {
  try {
    const response = await fetchWithTimeout(
      origin + HEALTH_PATH,
      {
        method: "GET",
        headers: {
          "Accept": "application/json"
        }
      }
    );

    if (!response.ok) {
      return null;
    }

    const data = await response.json();

    const databaseOk =
      data.database === "connected" ||
      data.database === "ok" ||
      data.database_status === "connected";

    const serviceOk =
      data.status === "ok" ||
      data.status === "healthy" ||
      data.ok === true;

    if (serviceOk && databaseOk) {
      return {
        name,
        origin
      };
    }

    return null;

  } catch (error) {
    return null;
  }
}


async function getHealthy(env, force = false) {
  const now = Date.now();

  if (
    !force &&
    now - healthCache.checkedAt < HEALTH_CACHE_MS
  ) {
    return healthCache.healthy;
  }

  const all = configuredOrigins(env);

  const results = await Promise.all(
    all.map(probeOne)
  );

  healthCache = {
    checkedAt: now,
    healthy: results.filter(Boolean)
  };

  return healthCache.healthy;
}


function rotate(items) {
  if (items.length < 2) {
    return items.slice();
  }

  const start = selectionCursor++ % items.length;

  return items
    .slice(start)
    .concat(items.slice(0, start));
}


function json(data, status = 200) {
  return new Response(
    JSON.stringify(data),
    {
      status,
      headers: {
        "content-type": "application/json; charset=utf-8",
        "cache-control": "no-store"
      }
    }
  );
}


async function handleHealth(env) {
  const configured = configuredOrigins(env);

  const healthy = await getHealthy(env, true);

  const unhealthy = configured
    .map(([name]) => name)
    .filter(name =>
      !healthy.some(item => item.name === name)
    );

  return json(
    {
      service: "WIX Gold Scalper Gateway",

      status: healthy.length
        ? "ok"
        : "unavailable",

      configured: configured.map(
        ([name]) => name
      ),

      healthy: healthy.map(
        ({ name }) => name
      ),

      unhealthy,

      checked_at: new Date().toISOString()
    },
    healthy.length ? 200 : 503
  );
}


async function authorize(request, env) {
  const configured = configuredOrigins(env);

  if (!configured.length) {
    return json(
      {
        error: "No WIX WEB origins are configured."
      },
      503
    );
  }

  let body;

  try {
    body = await request.clone().arrayBuffer();
  } catch (error) {
    return json(
      {
        error: "Unable to read authorization request."
      },
      400
    );
  }

  // Get the currently healthy services.
  let candidates = await getHealthy(env);

  // If none are healthy, refresh the checks once.
  if (!candidates.length) {
    candidates = await getHealthy(env, true);
  }

  if (!candidates.length) {
    return json(
      {
        error:
          "No healthy WIX authorization service is currently available.",

        gateway:
          "WIX Gold Scalper Gateway"
      },
      503
    );
  }

  // No permanent primary or secondary service.
  // Rotate among all currently healthy services.
  const attempts = rotate(candidates);

  let lastFailure = null;

  for (const backend of attempts) {
    try {
      const upstream = await fetchWithTimeout(
        backend.origin + AUTH_PATH,
        {
          method: "POST",

          headers: {
            "content-type":
              request.headers.get("content-type") ||
              "application/json",

            "accept": "application/json"
          },

          body
        }
      );

      const responseText = await upstream.text();

      // A valid authorization decision is authoritative.
      // Never retry a valid owner denial against another
      // server, because doing so could bypass an owner block.
      if (upstream.ok) {
        try {
          const decision = JSON.parse(responseText);

          if (
            decision &&
            typeof decision.authorized === "boolean" &&
            typeof decision.entries_allowed === "boolean"
          ) {
            return new Response(
              responseText,
              {
                status: upstream.status,

                headers: {
                  "content-type":
                    upstream.headers.get("content-type") ||
                    "application/json",

                  "cache-control": "no-store",

                  "x-wix-gateway-backend":
                    backend.name
                }
              }
            );
          }

        } catch (error) {
          // Invalid JSON: treat as backend failure.
        }
      }

      lastFailure =
        `${backend.name} returned HTTP ${upstream.status} or an invalid authorization payload`;

    } catch (error) {
      lastFailure =
        `${backend.name} request failed`;
    }

    // Mark health cache stale after a failed attempt.
    healthCache.checkedAt = 0;
  }

  return json(
    {
      error:
        "All currently healthy WIX authorization services failed.",

      detail:
        lastFailure || "No usable backend response."
    },
    502
  );
}


export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    // Gateway health endpoint.
    if (
      request.method === "GET" &&
      url.pathname === "/health"
    ) {
      return handleHealth(env);
    }

    // WIX EA authorization endpoint.
    if (url.pathname === AUTH_PATH) {
      if (request.method !== "POST") {
        return json(
          {
            error: "Method not allowed."
          },
          405
        );
      }

      return authorize(request, env);
    }

    return json(
      {
        error: "Not found."
      },
      404
    );
  }
};
