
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

const API_BASE_URL = (
  import.meta.env.VITE_API_BASE_URL ||
  'https://gold-trading-bot-1-15n5.onrender.com'
).replace(/\/+$/, '');

const ACCESS_TOKEN_KEY = 'gold_mobile_access_token';
const REFRESH_TOKEN_KEY = 'gold_mobile_refresh_token';

const REQUEST_TIMEOUT_MS = 20000;

const activeRequests = new Set<AbortController>();

let refreshPromise: Promise<boolean> | null = null;

/* =========================================================
   AUTHENTICATION STORAGE
========================================================= */

function isBrowser(): boolean {
  return typeof window !== 'undefined' &&
    typeof localStorage !== 'undefined';
}

export function getAccessToken(): string | null {
  if (!isBrowser()) return null;

  return localStorage.getItem(ACCESS_TOKEN_KEY);
}

export function getRefreshToken(): string | null {
  if (!isBrowser()) return null;

  return localStorage.getItem(REFRESH_TOKEN_KEY);
}

function notifyAuthChanged(): void {
  if (isBrowser()) {
    window.dispatchEvent(
      new Event('gold-auth-changed')
    );
  }
}

export function saveTokens(
  accessToken: string,
  refreshToken: string
): void {
  if (!isBrowser()) {
    throw new Error('Authentication storage is unavailable.');
  }

  if (!accessToken || !refreshToken) {
    throw new Error('The server returned invalid authentication tokens.');
  }

  localStorage.setItem(
    ACCESS_TOKEN_KEY,
    accessToken
  );

  localStorage.setItem(
    REFRESH_TOKEN_KEY,
    refreshToken
  );

  notifyAuthChanged();
}

export function setAuthTokens(
  tokens: AuthTokens
): void {
  saveTokens(
    tokens.access_token,
    tokens.refresh_token
  );
}

export function clearAuthTokens(): void {
  if (!isBrowser()) return;

  localStorage.removeItem(ACCESS_TOKEN_KEY);
  localStorage.removeItem(REFRESH_TOKEN_KEY);

  notifyAuthChanged();
}

/* =========================================================
   RESPONSE HANDLING
========================================================= */

function getErrorMessage(
  payload: unknown,
  fallback: string
): string {
  if (
    typeof payload !== 'object' ||
    payload === null
  ) {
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
    return data.error.replaceAll('_', ' ');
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

async function performTokenRefresh(): Promise<boolean> {
  const refreshToken = getRefreshToken();

  if (!refreshToken) {
    return false;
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
      }
    );

    const payload = await readResponse(response);

    if (!response.ok) {
      /*
       * A rejected refresh token means the session
       * cannot be refreshed.
       *
       * A server error is not automatically treated
       * as proof that the refresh token is invalid.
       */
      if (
        response.status === 401 ||
        response.status === 422
      ) {
        clearAuthTokens();
        return false;
      }

      throw new Error(
        getErrorMessage(
          payload,
          `Session refresh failed (${response.status}).`
        )
      );
    }

    if (
      typeof payload !== 'object' ||
      payload === null
    ) {
      throw new Error(
        'The server returned an invalid refresh response.'
      );
    }

    const data = payload as Record<string, unknown>;

    if (
      typeof data.access_token !== 'string' ||
      !data.access_token
    ) {
      throw new Error(
        'The server did not return a valid access token.'
      );
    }

    /*
     * Support token rotation when the backend returns
     * a new refresh token.
     */
    const nextRefreshToken =
      typeof data.refresh_token === 'string' &&
      data.refresh_token
        ? data.refresh_token
        : refreshToken;

    saveTokens(
      data.access_token,
      nextRefreshToken
    );

    return true;
  } finally {
    window.clearTimeout(timeout);
    releaseRequestController(controller);
  }
}

async function refreshAccessToken(): Promise<boolean> {
  if (!getRefreshToken()) {
    return false;
  }

  /*
   * All simultaneous expired-token requests share
   * one refresh operation.
   */
  if (!refreshPromise) {
    refreshPromise = performTokenRefresh()
      .catch(() => false)
      .finally(() => {
        refreshPromise = null;
      });
  }

  return refreshPromise;
}

/* =========================================================
   API URL VALIDATION
========================================================= */

function normalizeApiPath(path: string): string {
  if (
    typeof path !== 'string' ||
    !path.trim()
  ) {
    throw new Error('An API endpoint is required.');
  }

  const normalized = path.trim();

  /*
   * This client accepts application-relative API paths.
   * It does not allow arbitrary external URLs.
   */
  if (
    normalized.startsWith('//') ||
    /^[a-z][a-z0-9+.-]*:/i.test(normalized)
  ) {
    throw new Error('Invalid API endpoint.');
  }

  if (!normalized.startsWith('/')) {
    throw new Error(
      'API endpoints must begin with /.'
    );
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
      }
    );

    /*
     * Attempt one refresh after an authenticated
     * request receives HTTP 401.
     */
    if (
      response.status === 401 &&
      authenticated &&
      retryAfterRefresh &&
      getRefreshToken()
    ) {
      const refreshed = await refreshAccessToken();

      if (refreshed) {
        return await api<T>(
          endpoint,
          method,
          body,
          authenticated,
          false
        );
      }

      clearAuthTokens();

      throw new Error(
        'Your session has expired. Please sign in again.'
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
  const accessToken = getAccessToken();
  const refreshToken = getRefreshToken();

  if (!accessToken && !refreshToken) {
    return false;
  }

  if (!refreshToken) {
    /*
     * Without a refresh token, the application can
     * attempt the existing access token. Protected
     * API requests will handle an expired session.
     */
    return Boolean(accessToken);
  }

  const refreshed = await refreshAccessToken();

  if (!refreshed) {
    clearAuthTokens();
    return false;
  }

  return true;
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
        {
          refresh_token: refreshToken,
        },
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
