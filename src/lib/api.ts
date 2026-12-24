
export type ApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; message: string };

export interface AuthTokens {
  access_token: string;
  refresh_token: string;
}

export type ApiMethod =
  | 'GET'
  | 'POST'
  | 'PUT'
  | 'PATCH'
  | 'DELETE';

type RefreshResult = 'refreshed' | 'invalid' | 'unavailable';

/*
 * GOLD-SCALPER WEB API
 *
 * Cloudflare frontend connects directly to the
 * Render WEB backend.
 *
 * This is NOT the BOT service URL.
 */
// WIX Gold Scalper WEB pool. These are the three existing WEB services.
// They must all run the same app.py release and share the same DATABASE_URL.
const API_BASE_URLS = [
  'https://gold-scalper-ymvb.onrender.com',
  'https://gold-scalper-3924.onrender.com',
  'https://gold-scalper-us9e.onrender.com',
] as const;

const HEALTH_CACHE_MS = 8000;
let healthCache: { checkedAt: number; healthy: string[] } = { checkedAt: 0, healthy: [] };
let poolCursor = Math.floor(Math.random() * API_BASE_URLS.length);

function rotateBases(values: readonly string[]): string[] {
  if (values.length < 2) return [...values];
  const start = poolCursor++ % values.length;
  return [...values.slice(start), ...values.slice(0, start)];
}

async function getHealthyBases(force = false): Promise<string[]> {
  const now = Date.now();
  if (!force && now - healthCache.checkedAt < HEALTH_CACHE_MS && healthCache.healthy.length) {
    return rotateBases(healthCache.healthy);
  }
  const checks = await Promise.all(API_BASE_URLS.map(async base => {
    try {
      const response = await fetch(`${base}/api/health`, {
        method: 'GET', headers: { Accept: 'application/json' }, cache: 'no-store',
        signal: AbortSignal.timeout(5000),
      });
      if (!response.ok) return null;
      const payload = await response.json() as Record<string, unknown>;
      return String(payload.status || '').toLowerCase() === 'ok' &&
        String(payload.database || '').toLowerCase() === 'connected' ? base : null;
    } catch { return null; }
  }));
  const healthy: string[] = checks.filter((value): value is (typeof API_BASE_URLS)[number] => value !== null);
  healthCache = { checkedAt: now, healthy };
  return rotateBases(healthy);
}

function isRetryableUpstreamStatus(status: number): boolean {
  return status === 502 || status === 503 || status === 504;
}

// Mutations are sent only once, after selecting a healthy WEB. This prevents
// duplicate registration, licence, account, or trading-control operations.
// Safe GET requests may fail over after transport/502/503/504 failures.
async function fetchFromWebPool(
  endpoint: string,
  init: RequestInit,
  method: ApiMethod,
): Promise<Response> {
  let candidates = await getHealthyBases();
  if (!candidates.length) {
    throw new Error('All WIX WEB services are currently unavailable or their databases are disconnected.');
  }
  const safeRead = method === 'GET';
  let lastError: unknown = null;
  for (let index = 0; index < (safeRead ? candidates.length : 1); index++) {
    const base = candidates[index];
    try {
      const response = await fetch(`${base}${endpoint}`, init);
      if (safeRead && isRetryableUpstreamStatus(response.status) && index < candidates.length - 1) {
        lastError = new Error(`WEB upstream returned HTTP ${response.status}`);
        continue;
      }
      return response;
    } catch (error) {
      lastError = error;
      if (!safeRead || index >= candidates.length - 1) throw error;
    }
  }
  // One fresh health round is useful when the cached pool became stale.
  if (safeRead) {
    candidates = await getHealthyBases(true);
    for (const base of candidates) {
      try {
        const response = await fetch(`${base}${endpoint}`, init);
        if (!isRetryableUpstreamStatus(response.status)) return response;
        lastError = new Error(`WEB upstream returned HTTP ${response.status}`);
      } catch (error) { lastError = error; }
    }
  }
  throw lastError instanceof Error ? lastError : new Error('No healthy WIX WEB service could complete the request.');
}

const ACCESS_TOKEN_KEY = 'gold_mobile_access_token';
const REFRESH_TOKEN_KEY = 'gold_mobile_refresh_token';

const REQUEST_TIMEOUT_MS = 20000;
const TOKEN_EXPIRY_MARGIN_SECONDS = 30;

const activeRequests = new Set<AbortController>();

let refreshPromise: Promise<RefreshResult> | null = null;

/* =========================================================
   SAFE BROWSER DIAGNOSTICS
========================================================= */

function isBrowser(): boolean {
  return typeof window !== 'undefined';
}

function diagnostic(
  event: string,
  details: Record<string, unknown> = {}
): void {
  if (!isBrowser()) return;

  console.info('[GOLD-SCALPER API]', {
    event,
    timestamp: new Date().toISOString(),
    ...details,
  });
}

function diagnosticError(
  event: string,
  details: Record<string, unknown> = {}
): void {
  if (!isBrowser()) return;

  console.error('[GOLD-SCALPER API]', {
    event,
    timestamp: new Date().toISOString(),
    ...details,
  });
}

/* =========================================================
   STORAGE
========================================================= */

function getStorage(): Storage | null {
  if (!isBrowser()) return null;

  try {
    return window.localStorage;
  } catch {
    return null;
  }
}

export function getAccessToken(): string | null {
  return getStorage()?.getItem(ACCESS_TOKEN_KEY) ?? null;
}

export function getRefreshToken(): string | null {
  return getStorage()?.getItem(REFRESH_TOKEN_KEY) ?? null;
}

function notifyAuthChanged(): void {
  if (isBrowser()) {
    window.dispatchEvent(new Event('gold-auth-changed'));
  }
}

export function saveTokens(
  accessToken: string,
  refreshToken: string
): void {
  if (
    typeof accessToken !== 'string' ||
    !accessToken.trim() ||
    typeof refreshToken !== 'string' ||
    !refreshToken.trim()
  ) {
    throw new Error(
      'The server returned invalid authentication tokens.'
    );
  }

  const storage = getStorage();

  if (!storage) {
    throw new Error(
      'Authentication storage is unavailable.'
    );
  }

  try {
    storage.setItem(ACCESS_TOKEN_KEY, accessToken);
    storage.setItem(REFRESH_TOKEN_KEY, refreshToken);
  } catch {
    try {
      storage.removeItem(ACCESS_TOKEN_KEY);
      storage.removeItem(REFRESH_TOKEN_KEY);
    } catch {
      // Storage may be unavailable.
    }

    throw new Error(
      'Unable to save authentication tokens on this device.'
    );
  }

  notifyAuthChanged();
}

export function setAuthTokens(tokens: AuthTokens): void {
  saveTokens(
    tokens.access_token,
    tokens.refresh_token
  );
}

export function clearAuthTokens(): void {
  const storage = getStorage();

  if (storage) {
    try {
      storage.removeItem(ACCESS_TOKEN_KEY);
      storage.removeItem(REFRESH_TOKEN_KEY);
    } catch {
      // Storage may be unavailable.
    }
  }

  notifyAuthChanged();
}

/* =========================================================
   REQUEST CONTROLLERS
========================================================= */

export function abortAllRequests(): void {
  diagnostic('ABORT_ALL_REQUESTS', {
    activeRequestCount: activeRequests.size,
  });

  for (const controller of activeRequests) {
    controller.abort();
  }

  activeRequests.clear();
}

function createController(): AbortController {
  const controller = new AbortController();

  activeRequests.add(controller);

  return controller;
}

function releaseController(
  controller: AbortController
): void {
  activeRequests.delete(controller);
}

/* =========================================================
   JWT AND CSRF HELPERS
========================================================= */

function decodeJwtPayload(
  token: string
): Record<string, unknown> | null {
  try {
    const parts = token.split('.');

    if (parts.length !== 3) {
      return null;
    }

    const normalized = parts[1]
      .replace(/-/g, '+')
      .replace(/_/g, '/');

    const decoded = atob(
      normalized.padEnd(
        Math.ceil(normalized.length / 4) * 4,
        '='
      )
    );

    const payload: unknown = JSON.parse(decoded);

    if (
      typeof payload !== 'object' ||
      payload === null ||
      Array.isArray(payload)
    ) {
      return null;
    }

    return payload as Record<string, unknown>;
  } catch {
    return null;
  }
}

function getCsrfToken(accessToken: string): string {
  const payload = decodeJwtPayload(accessToken);
  const csrf = payload?.csrf;

  return typeof csrf === 'string' ? csrf : '';
}

function isAccessTokenExpiring(
  token: string
): boolean {
  const payload = decodeJwtPayload(token);
  const expiry = payload?.exp;

  if (typeof expiry !== 'number' || !Number.isFinite(expiry)) {
    // Let the backend validate tokens whose expiry cannot
    // be read locally.
    return false;
  }

  const now = Math.floor(Date.now() / 1000);

  return expiry <= now + TOKEN_EXPIRY_MARGIN_SECONDS;
}

/* =========================================================
   RESPONSE HELPERS
========================================================= */

function normalizeApiPath(path: string): string {
  if (typeof path !== 'string' || !path.trim()) {
    throw new Error('An API endpoint is required.');
  }

  const normalized = path.trim();

  if (
    normalized.startsWith('//') ||
    /^[a-z][a-z0-9+.-]*:/i.test(normalized) ||
    /[\r\n]/.test(normalized) ||
    !normalized.startsWith('/')
  ) {
    throw new Error('Invalid API endpoint.');
  }

  return normalized;
}

function isRecord(
  value: unknown
): value is Record<string, unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value)
  );
}

function getErrorMessage(
  payload: unknown,
  fallback: string
): string {
  if (!isRecord(payload)) {
    return fallback;
  }

  for (const key of ['error', 'message', 'msg']) {
    const value = payload[key];

    if (
      typeof value === 'string' &&
      value.trim()
    ) {
      return value;
    }
  }

  return fallback;
}

async function readResponse(
  response: Response
): Promise<unknown> {
  if (response.status === 204) {
    return {};
  }

  const responseText = await response.text();

  if (!responseText.trim()) {
    return {};
  }

  try {
    return JSON.parse(responseText);
  } catch {
    return {
      message: responseText,
    };
  }
}

class ApiRequestError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);

    this.name = 'ApiRequestError';
    this.status = status;
  }
}

function isNetworkFailure(error: unknown): boolean {
  if (!(error instanceof Error)) {
    return false;
  }

  return (
    error instanceof TypeError ||
    /fetch|network|cors|connection|temporarily unavailable/i.test(
      error.message
    )
  );
}

/* =========================================================
   TOKEN REFRESH
========================================================= */

async function performTokenRefresh(): Promise<RefreshResult> {
  if (!isBrowser()) {
    return 'unavailable';
  }

  const refreshToken = getRefreshToken();

  if (!refreshToken) {
    diagnostic('TOKEN_REFRESH_SKIPPED', {
      reason: 'NO_REFRESH_TOKEN',
    });

    return 'invalid';
  }

  const endpoint = '/api/auth/refresh';

  const controller = createController();

  const timeout = window.setTimeout(
    () => controller.abort(),
    REQUEST_TIMEOUT_MS
  );

  diagnostic('REQUEST_START', {
    endpoint,
    method: 'POST',
    requestType: 'TOKEN_REFRESH',
    apiBases: API_BASE_URLS,
  });

  try {
    const response = await fetchFromWebPool(
      endpoint,
      {
        method: 'POST',

        headers: {
          Accept: 'application/json',
          'Content-Type': 'application/json',
        },

        body: JSON.stringify({
          refresh_token: refreshToken,
        }),

        signal: controller.signal,
        cache: 'no-store',
      },
      'POST'
    );

    diagnostic('RESPONSE_RECEIVED', {
      endpoint,
      method: 'POST',
      status: response.status,
      ok: response.ok,
    });

    const payload = await readResponse(response);

    if (!response.ok) {
      if (
        response.status === 401 ||
        response.status === 422
      ) {
        diagnostic('TOKEN_REFRESH_REJECTED', {
          status: response.status,
        });

        return 'invalid';
      }

      return 'unavailable';
    }

    if (
      !isRecord(payload) ||
      typeof payload.access_token !== 'string' ||
      !payload.access_token.trim() ||
      typeof payload.refresh_token !== 'string' ||
      !payload.refresh_token.trim()
    ) {
      diagnosticError('INVALID_REFRESH_RESPONSE', {
        endpoint,
        status: response.status,
      });

      return 'unavailable';
    }

    saveTokens(
      payload.access_token,
      payload.refresh_token
    );

    diagnostic('TOKEN_REFRESH_SUCCESS', {
      endpoint,
    });

    return 'refreshed';
  } catch (error) {
    diagnosticError('TOKEN_REFRESH_FAILURE', {
      endpoint,
      error:
        error instanceof Error
          ? error.message
          : 'Unknown error',
    });

    return 'unavailable';
  } finally {
    window.clearTimeout(timeout);
    releaseController(controller);
  }
}

async function refreshAccessToken(): Promise<RefreshResult> {
  if (!getRefreshToken()) {
    return 'invalid';
  }

  // Prevent simultaneous API requests from rotating the same
  // refresh token more than once.
  if (!refreshPromise) {
    refreshPromise = performTokenRefresh().finally(() => {
      refreshPromise = null;
    });
  }

  return refreshPromise;
}

/* =========================================================
   MAIN API REQUEST
========================================================= */

export async function api<T = any>(
  path: string,
  method: ApiMethod = 'GET',
  body?: unknown,
  authenticated = true,
  retryAfterRefresh = true
): Promise<T> {
  const endpoint = normalizeApiPath(path);

  if (!isBrowser()) {
    throw new Error(
      'API requests are unavailable outside the browser.'
    );
  }

  const controller = createController();

  const timeout = window.setTimeout(
    () => controller.abort(),
    REQUEST_TIMEOUT_MS
  );

  diagnostic('REQUEST_START', {
    endpoint,
    method,
    authenticated,
    apiBases: API_BASE_URLS,
  });

  try {
    const headers: Record<string, string> = {
      Accept: 'application/json',
    };

    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }

    if (authenticated) {
      const accessToken = getAccessToken();

      if (!accessToken) {
        diagnostic('REQUEST_BLOCKED', {
          endpoint,
          method,
          reason: 'MISSING_ACCESS_TOKEN',
        });

        throw new Error(
          'Please sign in again.'
        );
      }

      headers.Authorization = `Bearer ${accessToken}`;

      if (
        ['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)
      ) {
        const csrf = getCsrfToken(accessToken);

        if (!csrf) {
          diagnostic('REQUEST_BLOCKED', {
            endpoint,
            method,
            reason: 'MISSING_CSRF_TOKEN',
          });

          throw new Error(
            'Your session security token is missing. Please sign in again.'
          );
        }

        headers['X-CSRF-Token'] = csrf;
      }
    }

    const response = await fetchFromWebPool(
      endpoint,
      {
        method,
        headers,

        body:
          body === undefined
            ? undefined
            : JSON.stringify(body),

        signal: controller.signal,
        cache: 'no-store',
      },
      method
    );

    diagnostic('RESPONSE_RECEIVED', {
      endpoint,
      method,
      status: response.status,
      ok: response.ok,
    });

    /*
     * If the access token has expired, refresh it and retry
     * the original request once.
     */
    if (
      response.status === 401 &&
      authenticated &&
      retryAfterRefresh &&
      endpoint !== '/api/auth/refresh'
    ) {
      diagnostic('AUTH_REFRESH_TRIGGERED', {
        endpoint,
        method,
      });

      const refreshResult = await refreshAccessToken();

      if (refreshResult === 'refreshed') {
        diagnostic('REQUEST_RETRY_AFTER_REFRESH', {
          endpoint,
          method,
        });

        return await api<T>(
          endpoint,
          method,
          body,
          authenticated,
          false
        );
      }

      if (refreshResult === 'invalid') {
        clearAuthTokens();

        throw new Error(
          'Your session has expired. Please sign in again.'
        );
      }

      throw new Error(
        'The authentication server is temporarily unavailable. Please try again.'
      );
    }

    const payload = await readResponse(response);

    if (!response.ok) {
      const message = getErrorMessage(
        payload,
        `Server request failed (${response.status}).`
      );

      diagnosticError('HTTP_REQUEST_FAILED', {
        endpoint,
        method,
        status: response.status,
        message,
      });

      throw new ApiRequestError(
        message,
        response.status
      );
    }

    diagnostic('REQUEST_SUCCESS', {
      endpoint,
      method,
      status: response.status,
    });

    return payload as T;
  } catch (error) {
    if (error instanceof Error) {
      if (error.name === 'AbortError') {
        diagnosticError('REQUEST_TIMEOUT_OR_ABORT', {
          endpoint,
          method,
        });

        throw new Error(
          'The request timed out or was cancelled.'
        );
      }

      if (isNetworkFailure(error)) {
        diagnosticError('REQUEST_NETWORK_FAILURE', {
          endpoint,
          method,
          error: error.message,

          possibleCauses: [
            'CORS rejection',
            'Incorrect API address',
            'WEB server unavailable',
            'Network connection failure',
            'Browser blocked the request',
          ],
        });
      }

      throw error;
    }

    diagnosticError('UNKNOWN_REQUEST_FAILURE', {
      endpoint,
      method,
    });

    throw new Error(
      'Cannot reach the WEB server. Please try again.'
    );
  } finally {
    window.clearTimeout(timeout);
    releaseController(controller);
  }
}

/* =========================================================
   SESSION RESTORATION
========================================================= */

export async function restoreSession(): Promise<boolean> {
  if (!isBrowser()) {
    return false;
  }

  const accessToken = getAccessToken();
  const refreshToken = getRefreshToken();

  diagnostic('SESSION_RESTORE_START', {
    hasAccessToken: Boolean(accessToken),
    hasRefreshToken: Boolean(refreshToken),
  });

  if (!accessToken && !refreshToken) {
    diagnostic('SESSION_RESTORE_NO_SESSION');

    return false;
  }

  /*
   * If there is no access token, use the refresh token
   * to obtain a new session.
   */
  if (!accessToken && refreshToken) {
    const refreshResult = await refreshAccessToken();

    if (refreshResult === 'invalid') {
      clearAuthTokens();

      diagnostic('SESSION_RESTORE_INVALID_REFRESH');

      return false;
    }

    if (refreshResult === 'unavailable') {
      diagnostic('SESSION_RESTORE_REFRESH_UNAVAILABLE');

      return false;
    }
  }

  /*
   * Only refresh immediately when the existing JWT says
   * it is expired or about to expire.
   */
  const currentAccessToken = getAccessToken();

  if (
    currentAccessToken &&
    isAccessTokenExpiring(currentAccessToken)
  ) {
    diagnostic('SESSION_RESTORE_TOKEN_EXPIRING');

    const refreshResult = await refreshAccessToken();

    if (refreshResult === 'invalid') {
      clearAuthTokens();

      diagnostic('SESSION_RESTORE_INVALID_REFRESH');

      return false;
    }

    if (refreshResult === 'unavailable') {
      diagnostic('SESSION_RESTORE_REFRESH_UNAVAILABLE');

      // Preserve the local session during temporary outages.
      return Boolean(getAccessToken());
    }
  }

  /*
   * Validate the current session with the backend.
   * If the access token is rejected, api() automatically
   * attempts one refresh and retries /me.
   */
  try {
    await api(
      '/api/auth/me',
      'GET',
      undefined,
      true,
      true
    );

    diagnostic('SESSION_RESTORE_SUCCESS');

    return true;
  } catch (error) {
    /*
     * A network outage must not automatically erase
     * the customer's saved local tokens.
     */
    if (isNetworkFailure(error)) {
      diagnostic('SESSION_RESTORE_NETWORK_UNAVAILABLE');

      return Boolean(getAccessToken());
    }

    if (
      error instanceof Error &&
      /temporarily unavailable|cannot reach/i.test(
        error.message
      )
    ) {
      diagnostic('SESSION_RESTORE_SERVER_UNAVAILABLE');

      return Boolean(getAccessToken());
    }

    /*
     * A rejected session or forbidden account should not
     * be treated as an authenticated session.
     */
    if (
      error instanceof ApiRequestError &&
      (
        error.status === 401 ||
        error.status === 403
      )
    ) {
      clearAuthTokens();

      diagnostic('SESSION_RESTORE_AUTH_REJECTED', {
        status: error.status,
      });

      return false;
    }

    /*
     * Other unexpected failures are logged.
     * Preserve tokens rather than deleting them blindly.
     */
    diagnosticError('SESSION_RESTORE_FAILED', {
      error:
        error instanceof Error
          ? error.message
          : 'Unknown error',
    });

    return Boolean(getAccessToken());
  }
}

/* =========================================================
   LOGOUT
========================================================= */

export async function logout(): Promise<void> {
  const refreshToken = getRefreshToken();

  diagnostic('LOGOUT_START');

  try {
    if (getAccessToken()) {
      await api(
        '/api/auth/logout',
        'POST',
        {
          refresh_token: refreshToken,
        },
        true,
        false
      );
    }
  } catch (error) {
    diagnosticError('SERVER_LOGOUT_FAILED', {
      error:
        error instanceof Error
          ? error.message
          : 'Unknown error',
    });
  } finally {
    /*
     * Always clear the local session, even when the
     * server cannot be reached.
     */
    clearAuthTokens();

    diagnostic('LOGOUT_LOCAL_SESSION_CLEARED');
  }
}

/* =========================================================
   OWNER ADMIN API COMPATIBILITY
========================================================= */

// The owner TSX uses this authenticated helper for all owner-only routes.
// Authorization is still enforced by app.py; this wrapper does not grant roles.
export async function ownerAdminApi<T = any>(
  path: string,
  method: ApiMethod = 'GET',
  body?: unknown,
): Promise<T> {
  return api<T>(path, method, body, true);
}

/* =========================================================
   API RESULT COMPATIBILITY
========================================================= */

async function resultRequest<T>(
  method: 'GET' | 'POST' | 'PUT',
  path: string,
  body: unknown,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  try {
    const payload = await api<unknown>(
      path,
      method,
      body,
      true
    );

    if (!isExpected(payload)) {
      diagnosticError('UNEXPECTED_API_RESPONSE', {
        endpoint: path,
        method,
      });

      return {
        ok: false,
        message:
          'The server returned an unexpected response.',
      };
    }

    return {
      ok: true,
      data: payload,
    };
  } catch (error) {
    return {
      ok: false,

      message:
        error instanceof Error
          ? error.message
          : 'The server request failed.',
    };
  }
}

export function apiGet<T>(
  path: string,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  return resultRequest(
    'GET',
    path,
    undefined,
    isExpected
  );
}

export function apiPost<T>(
  path: string,
  body: unknown,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  return resultRequest(
    'POST',
    path,
    body,
    isExpected
  );
}

export function apiPut<T>(
  path: string,
  body: unknown,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  return resultRequest(
    'PUT',
    path,
    body,
    isExpected
  );
}
