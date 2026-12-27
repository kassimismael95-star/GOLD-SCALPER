
export type ApiResult<T> =
  | { ok: true; data: T }
  | { ok: false; message: string };

/** Owner-only, secret-free execution provider status returned by WEB. */
export interface ExecutionProviderControl {
  ok: boolean;
  contract_version: 1;
  selected_provider: 'connector' | 'metaapi';
  default_provider: 'connector';
  supported_providers: Array<'connector' | 'metaapi'>;
  provider_switching_enabled: boolean;
  execution_enabled: boolean;
  trade_adapter_configured?: boolean;
  trade_adapter_enabled?: boolean;
  trade_adapter_default_safe?: boolean;
  bot_dispatch_enabled?: boolean;
  bot_dispatch_default_safe?: boolean;
  switching_note: string;
  metaapi: {
    master_token_configured: boolean;
    master_token_masked: string | null;
    region_configured: boolean;
    region: string | null;
    token_exposed: false;
    billing_status: 'NOT_QUERIED' | string;
    plan_status: 'NOT_QUERIED' | string;
    usage_status: 'NOT_QUERIED' | string;
    provisioning_api_configured?: boolean;
    credential_encryption_configured?: boolean;
    provisioning_api_url_configured?: boolean;
    client_api_configured?: boolean;
    client_api_url_host?: string | null;
    quota?: {
      status: string;
      regions: Array<{
        region: string;
        max_accounts: number;
        accounts_usage_percent: number;
        max_deployed_g1_accounts: number;
        deployed_g1_usage_percent: number;
        max_deployed_g2_accounts: number;
        deployed_g2_usage_percent: number;
      }>;
    };
  };
  client_account_mapping: {
    count: number;
    provisioning_states: Record<string, number>;
    one_platform_master_token: true;
    separate_client_account_ids: true;
    recent_accounts?: MetaApiProvisionedAccountSummary[];
  };
  revision: number;
  updated_at: number | null;
  active_wave_authority_required: true;
  wave_authority_source: string;
  shared_authority: {
    available: boolean;
    active_wave?: 1 | 2 | 3;
    wave_epoch?: number;
    wave_state?: 'ACTIVE' | 'BLOCKED';
    selected_provider?: 'connector' | 'metaapi';
    provider_revision?: number;
    routing_allowed?: boolean;
  };
  account_ownership_model: string;
}

export interface MetaApiProvisionedAccountSummary {
  account_id: string;
  customer_email: string;
  mt5_login: string;
  broker_server: string;
  metaapi_account_id: string | null;
  provisioning_state: 'NOT_PROVISIONED' | 'PENDING' | 'DEPLOYING' | 'DEPLOYED' | 'FAILED' | 'UNDEPLOYED' | string;
  metaapi_state: string | null;
  connection_status: string | null;
  last_error_code: string | null;
  last_checked_at: number | null;
  health_status?: string;
  health_error?: string | null;
  terminal_sync_status?: string;
  terminal_snapshot_at?: number | null;
  created_at: number;
}

export interface MetaApiCustomerAccount {
  id: string;
  mt5_login: string;
  broker_server: string;
  platform: 'mt5';
  metaapi_account_id: string | null;
  provisioning_state: string;
  metaapi_state: string | null;
  connection_status: string | null;
  last_error: string | null;
  next_poll_at: number | null;
  last_checked_at: number | null;
  health_status?: string;
  health_error?: string | null;
  terminal_sync_status?: string;
  terminal_snapshot_at?: number | null;
  created_at: number;
  updated_at: number;
}

export interface MetaApiTerminalSnapshot {
  account_information: Record<string, unknown>;
  positions: Array<Record<string, unknown>>;
  orders: Array<Record<string, unknown>>;
  health_status: string;
  health_error?: string | null;
  sync_status: string;
  snapshot_at: number | null;
  account_state?: string | null;
  connection_status?: string | null;
}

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
/*
 * WEB backend pool. These public Render WEB URLs are deliberately embedded
 * in the website source. No Cloudflare Pages environment variable is needed.
 * Keep the primary first; recovered services regain priority automatically.
 *
 * Only safe GET requests automatically move to another WEB service after a
 * network failure or gateway-unavailable response. Mutating requests are not
 * replayed because the first server may have committed the operation before
 * its response was lost.
 */
const DEFAULT_WEB_API_URLS = [
  'https://gold-scalper-ymvb.onrender.com',
  'https://gold-scalper-3924.onrender.com',
  'https://gold-scalper-us9e.onrender.com',
];

function normalizeApiBase(value: string): string | null {
  const candidate = value.trim().replace(/\/+$/, '');
  if (!candidate) return null;
  try {
    const parsed = new URL(candidate);
    if (parsed.protocol !== 'https:' || parsed.username || parsed.password ||
        parsed.search || parsed.hash || parsed.pathname !== '/') return null;
    return parsed.origin;
  } catch {
    return null;
  }
}

const API_BASE_URLS = DEFAULT_WEB_API_URLS.map((url) => url.replace(/\/+$/, ''));

/** Snapshot returned by the shared Neon-backed wave authority. */
export interface WaveAuthoritySnapshot {
  active_wave: 1 | 2 | 3;
  epoch: number;
  state: 'ACTIVE' | 'BLOCKED';
  selected_provider: 'connector' | 'metaapi';
  provider_revision: number;
  pending_wave: number | null;
  changed_at: string | null;
  routing_allowed: boolean;
  bot_route: { service_id: string; base_url: string };
  active_web_base_url: string;
  local_web: {
    service_id: string;
    configured_wave: number | null;
    is_active_wave_instance: boolean;
  };
}

const WAVE_AUTHORITY_ENDPOINT = '/api/wave/current';
const WAVE_AUTHORITY_CACHE_MS = 2500;
const WAVE_AUTHORITY_FAILURE_CACHE_MS = 500;
const WAVE_AUTHORITY_TIMEOUT_MS = 3500;
let cachedWaveAuthority: WaveAuthoritySnapshot | null = null;
let cachedWaveAuthorityUntil = 0;
let waveAuthorityRequest: Promise<WaveAuthoritySnapshot | null> | null = null;

function parseWaveAuthority(payload: unknown): WaveAuthoritySnapshot | null {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return null;
  const root = payload as Record<string, unknown>;
  const authority = root.authority;
  const localWeb = root.local_web;
  const botRoute = root.bot_route;
  if (!root.ok || !botRoute || typeof botRoute !== 'object' || Array.isArray(botRoute) || !authority || typeof authority !== 'object' || Array.isArray(authority) ||
      !localWeb || typeof localWeb !== 'object' || Array.isArray(localWeb)) return null;
  const value = authority as Record<string, unknown>;
  const local = localWeb as Record<string, unknown>;
  const bot = botRoute as Record<string, unknown>;
  const wave = value.active_wave;
  const epoch = value.epoch;
  const state = value.state;
  const selectedProvider = value.selected_provider;
  const providerRevision = value.provider_revision;
  if ((wave !== 1 && wave !== 2 && wave !== 3) ||
      typeof epoch !== 'number' || !Number.isSafeInteger(epoch) || epoch < 0 ||
      (state !== 'ACTIVE' && state !== 'BLOCKED') ||
      (selectedProvider !== 'connector' && selectedProvider !== 'metaapi') ||
      typeof providerRevision !== 'number' || !Number.isSafeInteger(providerRevision) || providerRevision < 1 ||
      typeof root.routing_allowed !== 'boolean' ||
      typeof bot.service_id !== 'string' || bot.service_id !== `BOT${wave}` ||
      typeof bot.base_url !== 'string' || normalizeApiBase(bot.base_url) !== bot.base_url.replace(/\/+$/, '') ||
      typeof local.service_id !== 'string') return null;
  return {
    active_wave: wave,
    epoch,
    state,
    selected_provider: selectedProvider,
    provider_revision: providerRevision,
    pending_wave: typeof value.pending_wave === 'number' ? value.pending_wave : null,
    changed_at: typeof value.changed_at === 'string' ? value.changed_at : null,
    routing_allowed: root.routing_allowed,
    bot_route: { service_id: bot.service_id, base_url: bot.base_url.replace(/\/+$/, '') },
    active_web_base_url: API_BASE_URLS[wave - 1],
    local_web: {
      service_id: local.service_id,
      configured_wave: typeof local.configured_wave === 'number' ? local.configured_wave : null,
      is_active_wave_instance: local.is_active_wave_instance === true,
    },
  };
}

/**
 * Read the single shared wave decision. No wave is inferred when every WEB
 * endpoint is unavailable or the authority response is invalid. The short
 * cache reduces dashboard polling while keeping owner switches visible quickly.
 */
export async function getWaveAuthority(forceRefresh = false): Promise<WaveAuthoritySnapshot | null> {
  if (!isBrowser()) return null;
  const now = Date.now();
  if (!forceRefresh && now < cachedWaveAuthorityUntil) return cachedWaveAuthority;
  if (waveAuthorityRequest) return waveAuthorityRequest;

  waveAuthorityRequest = (async () => {
    for (const base of API_BASE_URLS) {
      const controller = new AbortController();
      const timeout = window.setTimeout(() => controller.abort(), WAVE_AUTHORITY_TIMEOUT_MS);
      try {
        const response = await fetch(`${base}${WAVE_AUTHORITY_ENDPOINT}`, {
          method: 'GET',
          headers: { Accept: 'application/json' },
          cache: 'no-store',
          signal: controller.signal,
        });
        if (!response.ok) continue;
        const payload: unknown = await response.json().catch(() => null);
        const snapshot = parseWaveAuthority(payload);
        if (!snapshot) continue;
        cachedWaveAuthority = snapshot;
        cachedWaveAuthorityUntil = Date.now() + WAVE_AUTHORITY_CACHE_MS;
        diagnostic('WAVE_AUTHORITY_READ', {
          activeWave: snapshot.active_wave,
          epoch: snapshot.epoch,
          state: snapshot.state,
          routingAllowed: snapshot.routing_allowed,
        });
        return snapshot;
      } catch {
        // Try the next WEB only to read the same shared authority; never
        // manufacture a wave value or mark routing as allowed.
      } finally {
        window.clearTimeout(timeout);
      }
    }
    cachedWaveAuthority = null;
    cachedWaveAuthorityUntil = Date.now() + WAVE_AUTHORITY_FAILURE_CACHE_MS;
    diagnosticError('WAVE_AUTHORITY_UNAVAILABLE', { routingAllowed: false });
    return null;
  })();

  try {
    return await waveAuthorityRequest;
  } finally {
    waveAuthorityRequest = null;
  }
}

const WEB_FAILURE_COOLDOWN_MS = 20000;
const WEB_ATTEMPT_TIMEOUT_MS = 12000;
// Render health checks include a database round-trip; allow a waking service
// enough time to answer before classifying it as unhealthy.
const WEB_HEALTH_TIMEOUT_MS = 8000;
const webUnhealthyUntil = new Map<string, number>();
let webProbeCursor = 0;
function orderedWebBases(_method: ApiMethod): string[] {
  const now = Date.now();
  const healthy = API_BASE_URLS.filter((base) => (webUnhealthyUntil.get(base) || 0) <= now);
  if (healthy.length) return healthy;
  // If every service is cooling down, probe each in rotating order rather than
  // repeatedly pinning the primary and leaving a recovered secondary unused.
  const start = webProbeCursor % API_BASE_URLS.length;
  webProbeCursor = (webProbeCursor + 1) % API_BASE_URLS.length;
  return [...API_BASE_URLS.slice(start), ...API_BASE_URLS.slice(0, start)];
}

async function probeWebHealth(base: string, parentSignal?: AbortSignal | null): Promise<boolean> {
  if (parentSignal?.aborted) return false;
  const controller = new AbortController();
  const abortFromParent = () => controller.abort();
  parentSignal?.addEventListener('abort', abortFromParent, { once: true });
  const timeout = window.setTimeout(() => controller.abort(), WEB_HEALTH_TIMEOUT_MS);
  try {
    const response = await fetch(`${base}/api/health`, {
      method: 'GET',
      headers: { Accept: 'application/json' },
      cache: 'no-store',
      signal: controller.signal,
    });
    if (!response.ok) return false;
    const payload = await response.json().catch(() => null) as { status?: unknown; database?: unknown } | null;
    return payload?.status === 'ok' && payload?.database === 'connected';
  } catch {
    return false;
  } finally {
    window.clearTimeout(timeout);
    parentSignal?.removeEventListener('abort', abortFromParent);
  }
}

async function fetchWebApi(
  endpoint: string,
  init: RequestInit,
  method: ApiMethod
): Promise<Response> {
  let candidates = orderedWebBases(method);
  // Every dashboard request first consults the shared authority (except the
  // authority endpoints themselves, which are the bootstrap source). When the
  // authority is ACTIVE, prefer its matching WEB deployment. The other WEB
  // deployments remain transport fallbacks because all three share the same
  // Neon authority; the backend bridge still enforces the paired BOT identity.
  if (endpoint !== WAVE_AUTHORITY_ENDPOINT && endpoint !== '/api/wave/readiness') {
    const authority = await getWaveAuthority();
    if (authority?.state === 'ACTIVE' && authority.routing_allowed) {
      const activeBase = API_BASE_URLS[authority.active_wave - 1];
      if (activeBase) candidates = [activeBase, ...candidates.filter((base) => base !== activeBase)];
    }
  }
  // Activation is retried only with its stable idempotency key. First probe
  // every candidate's real WEB health endpoint concurrently, then attempt
  // activation only against healthy services, in the configured priority order.
  let idempotentActivation = false;
  if (method === 'POST' && endpoint === '/api/licences/activate' && typeof init.body === 'string') {
    try {
      const activationPayload = JSON.parse(init.body);
      idempotentActivation = typeof activationPayload?.activation_id === 'string' &&
        activationPayload.activation_id.length > 0 && typeof activationPayload?.code === 'string';
    } catch {
      idempotentActivation = false;
    }
  }
  const safeToRetry = method === 'GET' || idempotentActivation;
  if (idempotentActivation) candidates = [...candidates, ...API_BASE_URLS.filter((base) => !candidates.includes(base))]; // Health-check every WEB service, retaining the authority-selected preference.
  let lastError: unknown;
  let activationTimeouts = 0;
  const externalSignal = init.signal;
  let attempts = safeToRetry ? candidates : candidates.slice(0, 1);

  // Do not spend 8 seconds probing every Render service before starting the
  // real operation. Start with the first eligible WEB service immediately.
  // Activation retries reuse the same activation_id, so a lost response can
  // safely be recovered by the next service without consuming another use.
  if (idempotentActivation) attempts = [...candidates];


  for (let index = 0; index < attempts.length; index += 1) {
    if (externalSignal?.aborted) throw new DOMException('Request cancelled.', 'AbortError');
    const base = attempts[index];
    const attemptController = new AbortController();
    const abortFromParent = () => attemptController.abort();
    externalSignal?.addEventListener('abort', abortFromParent, { once: true });
    const attemptTimeout = window.setTimeout(() => attemptController.abort(), WEB_ATTEMPT_TIMEOUT_MS);
    try {
      const response = await fetch(`${base}${endpoint}`, { ...init, signal: attemptController.signal });
      if ([429, 500, 502, 503, 504].includes(response.status)) {
        webUnhealthyUntil.set(base, Date.now() + WEB_FAILURE_COOLDOWN_MS);
        if (safeToRetry && index + 1 < attempts.length) continue;
      } else {
        webUnhealthyUntil.delete(base);
      }
      return response;
    } catch (error) {
      lastError = error;
      if (externalSignal?.aborted) throw new DOMException('Request cancelled.', 'AbortError');
      if (idempotentActivation && error instanceof Error && error.name === 'AbortError') {
        activationTimeouts += 1;
      }
      webUnhealthyUntil.set(base, Date.now() + WEB_FAILURE_COOLDOWN_MS);
      diagnosticError('WEB_UPSTREAM_UNAVAILABLE', {
        endpoint, method, upstreamIndex: API_BASE_URLS.indexOf(base),
        retryingIdempotentRequest: safeToRetry && index + 1 < attempts.length,
        activationAttemptTimedOut: idempotentActivation && error instanceof Error && error.name === 'AbortError',
        error: error instanceof Error ? error.message : 'Unknown network failure',
      });
      if (!safeToRetry || index + 1 >= attempts.length) throw error;
    } finally {
      window.clearTimeout(attemptTimeout);
      externalSignal?.removeEventListener('abort', abortFromParent);
    }
  }
  if (idempotentActivation && activationTimeouts === attempts.length && attempts.length > 0) {
    throw new Error(
      'The activation confirmation is taking longer than expected. The server may still have completed it. Retry the same activation; the same activation ID will be reused so it will not consume another activation.'
    );
  }
  throw lastError instanceof Error ? lastError : new Error('All WEB services are unavailable.');
}

const ACCESS_TOKEN_KEY = 'gold_mobile_access_token';
const REFRESH_TOKEN_KEY = 'gold_mobile_refresh_token';

const REQUEST_TIMEOUT_MS = 50000; // Allows ordered 12s idempotent WEB attempts plus response margin.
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
    apiBasesConfigured: API_BASE_URLS.length,
  });

  try {
    const response = await fetchWebApi(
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

export async function api<T = unknown>(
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
    apiBasesConfigured: API_BASE_URLS.length,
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

    const response = await fetchWebApi(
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
          endpoint === '/api/licences/activate'
            ? 'The activation request exceeded the maximum wait time. The server may still have processed it. Tap Activate again to safely check the same activation; it will not consume another activation.'
            : 'The service did not respond in time. Please try again.'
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

/* Owner-only API wrapper. Authorization is still enforced by the WEB backend;
   this helper only guarantees authenticated requests use the shared token/CSRF flow. */
export function ownerAdminApi<T = unknown>(
  path: string,
  method: ApiMethod = 'GET',
  body?: unknown
): Promise<T> {
  if (!path.startsWith('/api/admin/')) {
    return Promise.reject(new Error('Owner administration requests must use /api/admin routes.'));
  }
  return api<T>(path, method, body, true);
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


/* =========================================================
   CUSTOMER METAAPI ACCOUNT LIFECYCLE
========================================================= */

export interface MetaApiAccountCreateInput {
  login: string;
  server: string;
  password: string;
}

export async function getMetaApiCustomerAccounts(): Promise<{
  ok: boolean;
  accounts: MetaApiCustomerAccount[];
}> {
  return api('/api/metaapi/accounts', 'GET', undefined, true);
}

export async function createMetaApiCustomerAccount(
  input: MetaApiAccountCreateInput
): Promise<{
  ok: boolean;
  pending?: boolean;
  queued?: boolean;
  already_provisioned?: boolean;
  message?: string;
  error?: string;
  error_code?: string;
  account?: MetaApiCustomerAccount;
}> {
  return api('/api/metaapi/accounts', 'POST', input, true);
}

export async function refreshMetaApiCustomerAccount(
  accountId: string
): Promise<{ ok: boolean; account?: MetaApiCustomerAccount; terminal?: MetaApiTerminalSnapshot; terminal_error_code?: string | null; error?: string }> {
  return api(
    `/api/metaapi/accounts/${encodeURIComponent(accountId)}/refresh`,
    'POST',
    {},
    true
  );
}

export async function getMetaApiCustomerTerminal(
  accountId: string
): Promise<{ ok: boolean; terminal?: MetaApiTerminalSnapshot; error?: string }> {
  return api(
    `/api/metaapi/accounts/${encodeURIComponent(accountId)}/terminal`,
    'GET',
    undefined,
    true
  );
}

export async function retryMetaApiCustomerProvisioning(
  accountId: string
): Promise<{
  ok: boolean;
  pending?: boolean;
  queued?: boolean;
  retry_after?: number;
  account?: MetaApiCustomerAccount;
  error?: string;
}> {
  return api(
    `/api/metaapi/accounts/${encodeURIComponent(accountId)}/provision/retry`,
    'POST',
    {},
    true
  );
}


/** Canonical action envelope accepted by the gated MetaApi execution adapter. */
export interface MetaApiTradeIntent {
  action_type: 'OPEN' | 'MODIFY' | 'CLOSE' | 'PARTIAL_CLOSE';
  payload: Record<string, string | number>;
  idempotency_key: string;
}

export interface MetaApiTradeReconciliation {
  trade_id: string;
  observed_at: number;
  status: 'BROKER_REFERENCE_OBSERVED' | 'NOT_YET_OBSERVED' | 'AMBIGUOUS' | string;
  matched_order_id?: string | null;
  matched_position_id?: string | null;
  evidence?: Record<string, unknown>;
}

export interface MetaApiTradeResult {
  id: string;
  status: 'SUBMITTING' | 'CONFIRMED' | 'REJECTED' | 'UNKNOWN';
  result: { numeric_code?: number | null; string_code?: string; order_id?: string | null; position_id?: string | null; accepted?: boolean };
  error_code?: string | null;
  replayed: boolean;
}


/** Submit one customer-owned MetaApi trade intent. The server enforces provider authority,
 * account ownership, terminal freshness, volume ceilings and durable idempotency.
 * This endpoint remains disabled until BOT dispatch and handover acceptance.
 */
export async function submitMetaApiTrade(
  accountId: string,
  intent: MetaApiTradeIntent
): Promise<{ ok: boolean; trade?: MetaApiTradeResult; error?: string }> {
  return api(
    `/api/metaapi/accounts/${encodeURIComponent(accountId)}/trade`,
    'POST',
    intent,
    true
  );
}
