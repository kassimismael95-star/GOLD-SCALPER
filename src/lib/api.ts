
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

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || ''
).replace(/\/+$/, '');

const ACCESS_TOKEN_KEY = 'gold_mobile_access_token';
const REFRESH_TOKEN_KEY = 'gold_mobile_refresh_token';
const REQUEST_TIMEOUT_MS = 20000;

const activeRequests = new Set<AbortController>();

let refreshPromise: Promise<RefreshResult> | null = null;

function isBrowser(): boolean {
  return typeof window !== 'undefined';
}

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
    throw new Error('The server returned invalid authentication tokens.');
  }

  const storage = getStorage();

  if (!storage) {
    throw new Error('Authentication storage is unavailable.');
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

    throw new Error('Unable to save authentication tokens on this device.');
  }

  notifyAuthChanged();
}

export function setAuthTokens(tokens: AuthTokens): void {
  saveTokens(tokens.access_token, tokens.refresh_token);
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

export function abortAllRequests(): void {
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

function releaseController(controller: AbortController): void {
  activeRequests.delete(controller);
}

function decodeJwtPayload(token: string): Record<string, unknown> | null {
  try {
    const parts = token.split('.');
    if (parts.length !== 3) return null;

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

function getErrorMessage(payload: unknown, fallback: string): string {
  if (
    typeof payload !== 'object' ||
    payload === null ||
    Array.isArray(payload)
  ) {
    return fallback;
  }

  const data = payload as Record<string, unknown>;

  for (const key of ['error', 'message', 'msg']) {
    const value = data[key];

    if (typeof value === 'string' && value.trim()) {
      return value;
    }
  }

  return fallback;
}

async function readResponse(response: Response): Promise<unknown> {
  if (response.status === 204) return {};

  const text = await response.text();

  if (!text.trim()) return {};

  try {
    return JSON.parse(text);
  } catch {
    return { message: text };
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return (
    typeof value === 'object' &&
    value !== null &&
    !Array.isArray(value)
  );
}

/* =========================================================
   TOKEN REFRESH

   The WEB backend expects refresh_token in JSON.
   It does not expect the refresh token as a Bearer token.
========================================================= */

async function performTokenRefresh(): Promise<RefreshResult> {
  if (!isBrowser()) return 'unavailable';

  const refreshToken = getRefreshToken();

  if (!refreshToken) return 'invalid';

  const controller = createController();

  const timeout = window.setTimeout(
    () => controller.abort(),
    REQUEST_TIMEOUT_MS
  );

  try {
    const response = await fetch(
      `${API_BASE_URL}/api/auth/refresh`,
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
      }
    );

    const payload = await readResponse(response);

    if (!response.ok) {
      if (response.status === 401 || response.status === 422) {
        return 'invalid';
      }

      return 'unavailable';
    }

    if (
      !isRecord(payload) ||
      typeof payload.access_token !== 'string' ||
      typeof payload.refresh_token !== 'string'
    ) {
      return 'unavailable';
    }

    saveTokens(
      payload.access_token,
      payload.refresh_token
    );

    return 'refreshed';
  } catch {
    return 'unavailable';
  } finally {
    window.clearTimeout(timeout);
    releaseController(controller);
  }
}

async function refreshAccessToken(): Promise<RefreshResult> {
  if (!getRefreshToken()) return 'invalid';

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
    throw new Error('API requests are unavailable outside the browser.');
  }

  const controller = createController();

  const timeout = window.setTimeout(
    () => controller.abort(),
    REQUEST_TIMEOUT_MS
  );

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
        throw new Error('Please sign in again.');
      }

      headers.Authorization = `Bearer ${accessToken}`;

      if (['POST', 'PUT', 'PATCH', 'DELETE'].includes(method)) {
        const csrf = getCsrfToken(accessToken);

        if (!csrf) {
          throw new Error(
            'Your session security token is missing. Please sign in again.'
          );
        }

        headers['X-CSRF-Token'] = csrf;
      }
    }

    const response = await fetch(
      `${API_BASE_URL}${endpoint}`,
      {
        method,
        headers,
        body:
          body === undefined
            ? undefined
            : JSON.stringify(body),
        signal: controller.signal,
        cache: 'no-store',
      }
    );

    if (
      response.status === 401 &&
      authenticated &&
      retryAfterRefresh &&
      endpoint !== '/api/auth/refresh'
    ) {
      const refreshResult = await refreshAccessToken();

      if (refreshResult === 'refreshed') {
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
        throw new Error('Your session has expired. Please sign in again.');
      }

      throw new Error(
        'The authentication server is temporarily unavailable. Please try again.'
      );
    }

    const payload = await readResponse(response);

    if (!response.ok) {
      throw new Error(
        getErrorMessage(
          payload,
          `Server request failed (${response.status}).`
        )
      );
    }

    return payload as T;
  } catch (error) {
    if (error instanceof Error) {
      if (error.name === 'AbortError') {
        throw new Error('The request timed out or was cancelled.');
      }

      throw error;
    }

    throw new Error('Cannot reach the WEB server. Please try again.');
  } finally {
    window.clearTimeout(timeout);
    releaseController(controller);
  }
}

/* =========================================================
   SESSION RESTORATION
========================================================= */

export async function restoreSession(): Promise<boolean> {
  if (!isBrowser()) return false;

  const accessToken = getAccessToken();
  const refreshToken = getRefreshToken();

  if (!accessToken && !refreshToken) return false;

  if (refreshToken) {
    const result = await refreshAccessToken();

    if (result === 'invalid') {
      clearAuthTokens();
      return false;
    }

    if (result === 'unavailable') {
      return Boolean(accessToken);
    }
  }

  try {
    await api('/api/auth/me', 'GET', undefined, true, false);
    return true;
  } catch (error) {
    if (
      error instanceof Error &&
      error.message.includes('temporarily unavailable')
    ) {
      return Boolean(getAccessToken());
    }

    clearAuthTokens();
    return false;
  }
}

/* =========================================================
   LOGOUT
========================================================= */

export async function logout(): Promise<void> {
  const refreshToken = getRefreshToken();

  try {
    if (getAccessToken()) {
      await api(
        '/api/auth/logout',
        'POST',
        { refresh_token: refreshToken },
        true,
        false
      );
    }
  } finally {
    clearAuthTokens();
  }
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
      return {
        ok: false,
        message: 'The server returned an unexpected response.',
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
  return resultRequest('GET', path, undefined, isExpected);
}

export function apiPost<T>(
  path: string,
  body: unknown,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  return resultRequest('POST', path, body, isExpected);
}

export function apiPut<T>(
  path: string,
  body: unknown,
  isExpected: (value: unknown) => value is T
): Promise<ApiResult<T>> {
  return resultRequest('PUT', path, body, isExpected);
}
