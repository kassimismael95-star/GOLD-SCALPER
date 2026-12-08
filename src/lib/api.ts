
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

type RefreshResult =
  | 'refreshed'
  | 'invalid'
  | 'unavailable';

/*
 * Use the WEB backend, not the BOT backend.
 *
 * Leave VITE_API_BASE_URL empty when the WEB frontend
 * and WEB API are served from the same origin.
 */
const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL || ''
).replace(/\/+$/, '');

const ACCESS_TOKEN_KEY = 'gold_mobile_access_token';
const REFRESH_TOKEN_KEY = 'gold_mobile_refresh_token';

const REQUEST_TIMEOUT_MS = 20000;

const activeRequests = new Set<AbortController>();

let refreshPromise: Promise<RefreshResult> | null = null;

/* =========================================================
   BROWSER AND AUTHENTICATION STORAGE
========================================================= */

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
  if (!isBrowser()) return;

  window.dispatchEvent(new Event('gold-auth-changed'));
}

export function saveTokens(
  accessToken: string,
  refreshToken: string
): void {
  const storage = getStorage();

  if (!storage) {
    throw new Error('Authentication storage is unavailable.');
  }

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

  try {
    storage.setItem(ACCESS_TOKEN_KEY, accessToken);
    storage.setItem(REFRESH_TOKEN_KEY, refreshToken);
  } catch {
    storage.removeItem(ACCESS_TOKEN_KEY);
    storage.removeItem(REFRESH_TOKEN_KEY);

    throw new Error(
      'Unable to save authentication tokens on this device.'
    );
  }

  notifyAuthChanged();
}

export function setAuthTokens(tokens: AuthTokens): void {
  saveTokens(tokens.access_token, tokens.refresh_token);
}

export function clearAuthTokens(): void {
  const storage = getStorage();

  if (!storage) return;

  storage.removeItem(ACCESS_TOKEN_KEY);
  storage.removeItem(REFRESH_TOKEN_KEY);

  notifyAuthChanged();
}

/* =========================================================
   RESPONSE HANDLING
========================================================= */

function getErrorMessage(
  payload: unknown,
  fallback: string
): string {
  if (typeof payload !== 'object' || payload === null) {
    return fallback;
  }

  const data = payload as Record<string, unknown>;

  if (
    typeof data.message === 'string' &&
    data.message.trim()
  ) {
    return data.message;
  }

  if (
    typeof data.msg === 'string' &&
    data.msg.trim()
  ) {
    return data.msg;
  }

  if (
    typeof data.error === 'string' &&
    data.error.trim()
  ) {
    return data.error.replace(/_/g, ' ');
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
    return { message: responseText };
  }
}

/* =========================================================
   REQUEST MANAGEMENT
========================================================= */

function createRequestController(): AbortController {
  const controller = new AbortController();

  activeRequests.add(controller);

  return controller;
}

function releaseRequestController(
  controller: AbortController
): void {
  activeRequests.delete(controller);
}

export function abortAllRequests(): void {
  for (const controller of activeRequests) {
    controller.abort();
  }

  activeRequests.clear();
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
    return 'invalid';
  }

  const controller = createRequestController();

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
          Authorization: `Bearer ${refreshToken}`,
        },
        signal: controller.signal,
        cache: 'no-store',
      }
    );

    const payload = await readResponse(response);

    if (!response.ok) {
      if (
        response.status === 401 ||
        response.status === 422
      ) {
        return 'invalid';
      }

      return 'unavailable';
    }

    if (
      typeof payload !== 'object' ||
      payload === null
    ) {
      return 'unavailable';
    }

    const data = payload as Record<string, unknown>;

    if (
      typeof data.access_token !== 'string' ||
      !data.access_token.trim()
    ) {
      return 'unavailable';
    }

    const nextRefreshToken =
      typeof data.refresh_token === 'string' &&
      data.refresh_token.trim()
        ? data.refresh_token
        : refreshToken;

    saveTokens(
      data.access_token,
      nextRefreshToken
    );

    return 'refreshed';
  } catch {
    /*
     * Network failures and timeouts do not prove
     * that the user's refresh token is invalid.
     */
    return 'unavailable';
  } finally {
    window.clearTimeout(timeout);
    releaseRequestController(controller);
  }
}

async function refreshAccessToken(): Promise<RefreshResult> {
  if (!getRefreshToken()) {
    return 'invalid';
  }

  /*
   * Prevent simultaneous requests from refreshing
   * the same session multiple times.
   */
  if (!refreshPromise) {
    refreshPromise = performTokenRefresh().finally(() => {
      refreshPromise = null;
    });
  }

  return refreshPromise;
}

/* =========================================================
   API URL VALIDATION
========================================================= */

function normalizeApiPath(path: string): string {
  if (typeof path !== 'string' || !path.trim()) {
    throw new Error('An API endpoint is required.');
  }

  const normalized = path.trim();

  if (
    normalized.startsWith('//') ||
    /^[a-z][a-z0-9+.-]*:/i.test(normalized) ||
    /[\r\n]/.test(normalized)
  ) {
    throw new Error('Invalid API endpoint.');
  }

  if (!normalized.startsWith('/')) {
    throw new Error('API endpoints must begin with /.');
  }

  return normalized;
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

  const controller = createRequestController();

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

    const accessToken = getAccessToken();

    if (authenticated) {
      if (!accessToken) {
        throw new Error(
          'No access token found. Please sign in again.'
        );
      }

      headers.Authorization = `Bearer ${accessToken}`;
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

    /*
     * Retry an authenticated request once after
     * a successful access-token refresh.
     */
    if (
      response.status === 401 &&
      authenticated &&
      retryAfterRefresh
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

        throw new Error(
          'Your session has expired. Please sign in again.'
        );
      }

      /*
       * Preserve existing tokens when the server
       * is temporarily unavailable.
       */
      throw new Error(
        'Unable to verify your session because the server is temporarily unavailable. Please try again.'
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
        throw new Error(
          'The request timed out or was cancelled.'
        );
      }

      throw error;
    }

    throw new Error(
      'Cannot reach the server. Please try again.'
    );
  } finally {
    window.clearTimeout(timeout);
    releaseRequestController(controller);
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

  if (!accessToken && !refreshToken) {
    return false;
  }

  if (!refreshToken) {
    return Boolean(accessToken);
  }

  const result = await refreshAccessToken();

  if (result === 'refreshed') {
    return true;
  }

  if (result === 'invalid') {
    clearAuthTokens();
    return false;
  }

  /*
   * Temporary server/network failure:
   * preserve tokens and allow the application to retry.
   */
  return Boolean(accessToken);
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
