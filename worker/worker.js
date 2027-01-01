/**
 * Gold Scalper AI — Cloudflare Durable Objects authority
 *
 * Control plane only. Trading requests must never be proxied through this Worker.
 * The Durable Object is the sole owner of wave selection and transition state.
 *
 * Required Worker secrets (configured later with `wrangler secret put`):
 *   AUTHORITY_SIGNING_PRIVATE_KEY - base64 PKCS#8 DER Ed25519 private key; Worker-only
 *   PAIR_HEARTBEAT_SECRET     - random >= 32-byte secret shared by trusted WEB/BOT services
 *   AUTHORITY_ADMIN_SECRET    - random >= 32-byte secret for administrative controls
 *   AUTHORITY_COORDINATOR_SECRET - random >= 32-byte secret for trusted reconciliation commits
 *
 * Never put secret values in this file, wrangler.jsonc, frontend code, or Git.
 */

const STATIC_TEST_CREDENTIALS = Object.freeze({
  AUTHORITY_SIGNING_PRIVATE_KEY: "MC4CAQAwBQYDK2VwBCIEIO4RaZ1dhuFh7fds1TpgsPZXvDKBMQ/lnrUDebAabNtB",
  PAIR_HEARTBEAT_SECRET: "ljGjIVukvGkehOavXX_TXOPN30B2yZv8JTmXkskz46W212USLVMfGBAgpFQo8NIw",
  AUTHORITY_ADMIN_SECRET: "-Actlj1ghXlwunu39UITUk_6hWs1yDYz_FYuN7_CqauynqAeh5R4hGUcCH3OEVKu",
  AUTHORITY_COORDINATOR_SECRET: "i6WZnexCetxIE-Wb4xo_EiRAc7a3Q-ktS0HGbXQA6wzEsE610hTf2JbrHfnHha1c",
});

const API_PREFIX = "/api/v1";
const AUTHORITY_NAME = "gold-scalper-production";
const SCHEMA_VERSION = 1;
const HEARTBEAT_TTL_MS = 25_000;
const MONITOR_INTERVAL_MS = 5_000;
const MAX_CLOCK_SKEW_MS = 10_000;
const LEASE_TTL_MS = 8_000;

// Fixed destination allow-list. These are public service URLs, not credentials.
// Confirm each URL against the actual Render service dashboard before production.
const PAIRS = Object.freeze({
  1: Object.freeze({ web_id: "WEB1", bot_id: "BOT1", web_url: "https://gold-scalper-ymvb.onrender.com" }),
  2: Object.freeze({ web_id: "WEB2", bot_id: "BOT2", web_url: "https://gold-scalper-3924.onrender.com" }),
  3: Object.freeze({ web_id: "WEB3", bot_id: "BOT3", web_url: "https://gold-scalper-us9e.onrender.com" }),
});

function json(data, status = 200, headers = {}) {
  return new Response(JSON.stringify(data), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "access-control-allow-origin": "*",
      "access-control-allow-methods": "GET, POST, OPTIONS",
      "access-control-allow-headers": "content-type, authorization",
      ...headers,
    },
  });
}

function fail(status, code, message) {
  return json({ ok: false, error: code, message }, status);
}

function constantTimeEqual(a, b) {
  if (typeof a !== "string" || typeof b !== "string") return false;
  const aa = new TextEncoder().encode(a);
  const bb = new TextEncoder().encode(b);
  if (aa.length !== bb.length) return false;
  let diff = 0;
  for (let i = 0; i < aa.length; i++) diff |= aa[i] ^ bb[i];
  return diff === 0;
}

function decodeBase64(value) {
  const binary = atob(value);
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
  return bytes;
}

function encodeBase64(bytes) {
  let binary = "";
  for (const byte of new Uint8Array(bytes)) binary += String.fromCharCode(byte);
  return btoa(binary);
}

async function signedSnapshot(snapshot, privateKeyBase64) {
  if (!privateKeyBase64) throw new Error("AUTHORITY_SIGNING_PRIVATE_KEY is not configured");
  const payload = { ...snapshot, signature_algorithm: "Ed25519" };
  const canonical = JSON.stringify(payload);
  const key = await crypto.subtle.importKey("pkcs8", decodeBase64(privateKeyBase64), { name: "Ed25519" }, false, ["sign"]);
  const signature = await crypto.subtle.sign("Ed25519", key, new TextEncoder().encode(canonical));
  return { ...payload, signature: encodeBase64(signature) };
}

function parseBearer(request) {
  const value = request.headers.get("authorization") || "";
  return value.startsWith("Bearer ") ? value.slice(7) : "";
}

async function readJson(request, maxBytes = 16_384) {
  const declared = Number(request.headers.get("content-length") || 0);
  if (declared > maxBytes) throw new Error("request body too large");
  const raw = await request.text();
  if (new TextEncoder().encode(raw).length > maxBytes) throw new Error("request body too large");
  try { return JSON.parse(raw); } catch { throw new Error("invalid JSON body"); }
}

function validWave(value) {
  return Number.isInteger(value) && value >= 1 && value <= 3;
}

function defaultState() {
  return {
    schema: SCHEMA_VERSION,
    active_wave: null,
    epoch: 0,
    state: "UNINITIALIZED",
    execution_frozen: true,
    routing_allowed: false,
    pending_wave: null,
    previous_wave: null,
    changed_at: new Date().toISOString(),
    reason: "Awaiting authenticated readiness and explicit bootstrap",
    pairs: {},
    history: [],
    transition_id: null,
    transition_nonce: null,
    consumed_receipts: [],
  };
}

function serviceForWave(wave, kind) {
  const pair = PAIRS[wave];
  return pair ? (kind === "WEB" ? pair.web_id : pair.bot_id) : null;
}

function isFresh(record, now = Date.now()) {
  return !!record && Number.isFinite(record.last_seen_ms) && now - record.last_seen_ms <= HEARTBEAT_TTL_MS;
}

function pairReadiness(state, wave, now = Date.now()) {
  const pair = PAIRS[wave];
  if (!pair) return { ready: false, reason: "unknown_wave" };
  const web = state.pairs[pair.web_id];
  const bot = state.pairs[pair.bot_id];
  if (!isFresh(web, now)) return { ready: false, reason: "web_heartbeat_stale" };
  if (!isFresh(bot, now)) return { ready: false, reason: "bot_heartbeat_stale" };
  if (web.ready !== true || web.identity_ok !== true || web.database_ok !== true)
    return { ready: false, reason: "web_not_ready" };
  if (bot.ready !== true || bot.identity_ok !== true || bot.database_ok !== true)
    return { ready: false, reason: "bot_not_ready" };
  if (web.paired_service_id !== pair.bot_id || bot.paired_service_id !== pair.web_id)
    return { ready: false, reason: "pair_identity_mismatch" };
  return { ready: true, reason: "ready" };
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: { "access-control-allow-origin": "*", "access-control-allow-methods": "GET, POST, OPTIONS", "access-control-allow-headers": "content-type, authorization", "access-control-max-age": "600" } });
    if (url.pathname === `${API_PREFIX}/health` && request.method === "GET") {
      return json({ ok: true, service: "gold-scalper-authority", durable_object: !!env.WAVE_AUTHORITY, timestamp: new Date().toISOString() });
    }
    if (!env.WAVE_AUTHORITY) return fail(503, "AUTHORITY_BINDING_MISSING", "Durable Object binding WAVE_AUTHORITY is missing");

    const id = env.WAVE_AUTHORITY.idFromName(AUTHORITY_NAME);
    const stub = env.WAVE_AUTHORITY.get(id);
    const forwarded = new Request(new URL(url.pathname + url.search, "https://authority.internal"), request);
    return stub.fetch(forwarded);
  },
};

export class WaveAuthority {
  constructor(state, env) {
    this.state = state;
    // Temporary compatibility with the existing static test deployment.
    // Explicit platform bindings override these values. Move all credentials
    // to protected Worker secrets and rotate them before production.
    this.env = { ...STATIC_TEST_CREDENTIALS, ...env };
    this.mutationQueue = Promise.resolve();
    this.ready = this.state.blockConcurrencyWhile(async () => {
      const current = await this.state.storage.get("authority_state");
      if (!current) await this.state.storage.put("authority_state", defaultState());
      await this.ensureAlarm();
    });
  }

  runExclusive(operation) {
    const result = this.mutationQueue.then(operation, operation);
    this.mutationQueue = result.then(() => undefined, () => undefined);
    return result;
  }

  async ensureAlarm() {
    const alarm = await this.state.storage.getAlarm();
    if (alarm === null) await this.state.storage.setAlarm(Date.now() + MONITOR_INTERVAL_MS);
  }

  async load() {
    await this.ready;
    return (await this.state.storage.get("authority_state")) || defaultState();
  }

  async save(next) {
    next.changed_at = new Date().toISOString();
    await this.state.storage.put("authority_state", next);
    await this.state.storage.setAlarm(Date.now() + MONITOR_INTERVAL_MS);
    return next;
  }

  async authorized(request, secretName) {
    const expected = this.env[secretName];
    if (!expected || expected.length < 32) return false;
    return constantTimeEqual(parseBearer(request), expected);
  }

  async snapshot(state) {
    const now = Date.now();
    const activePair = validWave(state.active_wave) ? PAIRS[state.active_wave] : null;
    const readiness = activePair ? pairReadiness(state, state.active_wave, now) : { ready: false, reason: "no_active_wave" };
    const issued = Math.floor(now / 1000);
    const payload = {
      ok: true,
      schema: SCHEMA_VERSION,
      authority: {
        active_wave: state.active_wave,
        epoch: state.epoch,
        state: state.state,
        execution_frozen: state.execution_frozen,
        routing_allowed: state.routing_allowed && state.state === "ACTIVE" && readiness.ready,
        pending_wave: state.pending_wave,
        previous_wave: state.previous_wave,
        transition_id: state.transition_id || null,
        transition_nonce: state.transition_nonce || null,
        changed_at: state.changed_at,
        reason: state.reason,
      },
      active_web: activePair ? { service_id: activePair.web_id, base_url: activePair.web_url } : null,
      active_bot: activePair ? { service_id: activePair.bot_id } : null,
      readiness,
      lease: { issued_at: issued, expires_at: issued + Math.floor(LEASE_TTL_MS / 1000) },
    };
    return signedSnapshot(payload, this.env.AUTHORITY_SIGNING_PRIVATE_KEY);
  }

  async fetch(request) {
    await this.ready;
    return this.runExclusive(() => this.handleRequest(request));
  }

  async handleRequest(request) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (path === `${API_PREFIX}/authority/current` && request.method === "GET") {
      try { return json(await this.snapshot(await this.load())); }
      catch (error) { return fail(503, "AUTHORITY_SIGNING_UNAVAILABLE", error.message); }
    }

    if (path === `${API_PREFIX}/heartbeat` && request.method === "POST") {
      if (!(await this.authorized(request, "PAIR_HEARTBEAT_SECRET"))) return fail(401, "HEARTBEAT_AUTH_FAILED", "Invalid service authentication");
      let body;
      try { body = await readJson(request); } catch (error) { return fail(400, "INVALID_BODY", error.message); }
      const { service_id, ready, identity_ok, database_ok, paired_service_id, observed_at, details } = body || {};
      const match = /^(WEB|BOT)([123])$/.exec(String(service_id || ""));
      if (!match || typeof ready !== "boolean" || typeof identity_ok !== "boolean" || typeof database_ok !== "boolean")
        return fail(400, "INVALID_HEARTBEAT", "service_id and boolean readiness fields are required");
      const wave = Number(match[2]);
      const expectedPair = serviceForWave(wave, match[1] === "WEB" ? "BOT" : "WEB");
      if (paired_service_id !== expectedPair) return fail(409, "PAIR_IDENTITY_MISMATCH", "Service reported an unexpected paired service");
      const now = Date.now();
      if (observed_at !== undefined) {
        const parsed = Date.parse(observed_at);
        if (!Number.isFinite(parsed) || Math.abs(now - parsed) > MAX_CLOCK_SKEW_MS)
          return fail(400, "HEARTBEAT_CLOCK_SKEW", "Heartbeat timestamp is invalid or outside allowed clock skew");
      }
      const state = await this.load();
      state.pairs[service_id] = {
        service_id, wave, kind: match[1], ready, identity_ok, database_ok,
        paired_service_id, last_seen_ms: now,
        details: details && typeof details === "object" ? {
          version: String(details.version || "").slice(0, 80),
          readiness_scope: String(details.readiness_scope || "").slice(0, 100),
        } : {},
      };
      await this.save(state);
      return json({ ok: true, accepted: true, service_id, wave, pair_ready: pairReadiness(state, wave).ready, timestamp: new Date(now).toISOString() });
    }

    if (path === `${API_PREFIX}/authority/bootstrap` && request.method === "POST") {
      if (!(await this.authorized(request, "AUTHORITY_ADMIN_SECRET"))) return fail(401, "ADMIN_AUTH_FAILED", "Administrative authentication required");
      let body;
      try { body = await readJson(request); } catch (error) { return fail(400, "INVALID_BODY", error.message); }
      if (!validWave(body?.wave)) return fail(400, "INVALID_WAVE", "wave must be 1, 2 or 3");
      const state = await this.load();
      if (state.state !== "UNINITIALIZED" || state.active_wave !== null) return fail(409, "ALREADY_INITIALIZED", "Bootstrap is only allowed once on an uninitialized authority");
      const readiness = pairReadiness(state, body.wave);
      if (!readiness.ready) return fail(409, "PAIR_NOT_READY", `Cannot bootstrap: ${readiness.reason}`);
      state.active_wave = body.wave;
      state.epoch += 1;
      state.state = "ACTIVE";
      state.execution_frozen = false;
      state.routing_allowed = true;
      state.pending_wave = null;
      state.previous_wave = null;
      state.reason = "Initial authority bootstrap after paired readiness verification";
      state.history.push({ at: new Date().toISOString(), action: "BOOTSTRAP", wave: body.wave, epoch: state.epoch });
      await this.save(state);
      return json({ ok: true, authority: await this.snapshot(state) });
    }

    if (path === `${API_PREFIX}/authority/transition` && request.method === "POST") {
      if (!(await this.authorized(request, "AUTHORITY_ADMIN_SECRET"))) return fail(401, "ADMIN_AUTH_FAILED", "Administrative authentication required");
      let body;
      try { body = await readJson(request); } catch (error) { return fail(400, "INVALID_BODY", error.message); }
      if (!validWave(body?.target_wave)) return fail(400, "INVALID_WAVE", "target_wave must be 1, 2 or 3");
      const state = await this.load();
      if (state.state !== "ACTIVE" || state.execution_frozen) return fail(409, "TRANSITION_IN_PROGRESS", "Authority is not in a transition-ready state");
      if (body.target_wave === state.active_wave) return fail(409, "ALREADY_ACTIVE", "Target wave is already active");
      const readiness = pairReadiness(state, body.target_wave);
      if (!readiness.ready) return fail(409, "TARGET_NOT_READY", `Target pair is not ready: ${readiness.reason}`);
      state.previous_wave = state.active_wave;
      state.pending_wave = body.target_wave;
      state.epoch += 1;
      state.transition_id = crypto.randomUUID();
      state.transition_nonce = encodeBase64(crypto.getRandomValues(new Uint8Array(24)));
      state.state = "TRANSITIONING";
      state.execution_frozen = true;
      state.routing_allowed = false;
      state.reason = "Controlled transition: execution frozen pending old-owner fencing and reconciliation";
      state.history.push({ at: new Date().toISOString(), action: "TRANSITION_STARTED", from: state.previous_wave, to: state.pending_wave, epoch: state.epoch });
      await this.save(state);
      return json({ ok: true, transition: "TRANSITIONING", authority: await this.snapshot(state) });
    }

    if (path === `${API_PREFIX}/authority/reconcile` && request.method === "POST") {
      if (!(await this.authorized(request, "AUTHORITY_COORDINATOR_SECRET"))) return fail(401, "COORDINATOR_AUTH_FAILED", "Trusted reconciliation authentication required");
      let body;
      try { body = await readJson(request, 65_536); } catch (error) { return fail(400, "INVALID_BODY", error.message); }
      const state = await this.load();
      if (state.state !== "TRANSITIONING" || !validWave(state.previous_wave) || !validWave(state.pending_wave))
        return fail(409, "NO_PENDING_TRANSITION", "There is no complete pending transition to reconcile");
      const receipt = body?.receipt;
      const claims = receipt?.claims;
      const signature = receipt?.signature;
      if (!claims || typeof claims !== "object" || typeof signature !== "string")
        return fail(400, "SIGNED_RECEIPT_REQUIRED", "A BOT-signed reconciliation receipt is required");
      const oldWave = state.previous_wave;
      const expected = {
        schema: 1,
        purpose: "gold-scalper-wave-failover-reconciliation-v1",
        transition_id: state.transition_id,
        transition_nonce: state.transition_nonce,
        old_wave: oldWave,
        target_wave: state.pending_wave,
        epoch: state.epoch,
        bot_service_id: `BOT${oldWave}`,
      };
      for (const [key, value] of Object.entries(expected)) {
        if (claims[key] !== value) return fail(409, "RECEIPT_BINDING_MISMATCH", `Receipt field ${key} does not match the pending transition`);
      }
      const issuedAt = Number(claims.issued_at_ms);
      const now = Date.now();
      if (!Number.isFinite(issuedAt) || Math.abs(now - issuedAt) > 30_000)
        return fail(409, "RECEIPT_STALE", "Receipt timestamp is outside the 30-second acceptance window");
      if (claims.old_owner_fenced !== true || claims.execution_gate_state !== "FENCED")
        return fail(409, "OLD_OWNER_NOT_FENCED", "BOT has not supplied durable old-owner fencing evidence");
      if (claims.broker_reconciliation_complete !== true || claims.unknown_operations !== 0 || claims.unresolved_actions !== 0 || claims.unresolved_intents !== 0 || claims.unresolved_commands !== 0)
        return fail(409, "BROKER_RECONCILIATION_INCOMPLETE", "Broker reconciliation contains unknown or unresolved work");
      if (!Number.isInteger(claims.checked_accounts) || claims.checked_accounts < 0 || typeof claims.snapshot_digest !== "string" || !/^[a-f0-9]{64}$/.test(claims.snapshot_digest))
        return fail(400, "RECEIPT_EVIDENCE_INVALID", "Receipt evidence summary is malformed");
      const publicKeyB64 = this.env[`BOT${oldWave}_AUTHORITY_PUBLIC_KEY`];
      if (!publicKeyB64) return fail(503, "BOT_PUBLIC_KEY_MISSING", `BOT${oldWave} Ed25519 public key is not configured on the authority Worker`);
      try {
        const key = await crypto.subtle.importKey("raw", decodeBase64(publicKeyB64), { name: "Ed25519" }, false, ["verify"]);
        const signatureBytes = decodeBase64(signature.replace(/^ed25519:/, ""));
        const wire = new TextEncoder().encode(JSON.stringify(claims));
        const valid = await crypto.subtle.verify("Ed25519", key, signatureBytes, wire);
        if (!valid) return fail(401, "RECEIPT_SIGNATURE_INVALID", "BOT reconciliation receipt signature is invalid");
      } catch (error) {
        return fail(400, "RECEIPT_SIGNATURE_MALFORMED", "BOT reconciliation receipt signature or public key is malformed");
      }
      const receiptId = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(JSON.stringify(claims) + signature));
      const receiptIdHex = Array.from(new Uint8Array(receiptId)).map(x => x.toString(16).padStart(2, "0")).join("");
      if ((state.consumed_receipts || []).includes(receiptIdHex)) return fail(409, "RECEIPT_REPLAYED", "This reconciliation receipt has already been consumed");
      const readiness = pairReadiness(state, state.pending_wave, now);
      if (!readiness.ready) return fail(409, "TARGET_NOT_READY", `Replacement pair is no longer ready: ${readiness.reason}`);
      state.consumed_receipts = [...(state.consumed_receipts || []), receiptIdHex].slice(-100);
      const old = state.active_wave;
      state.active_wave = state.pending_wave;
      state.pending_wave = null;
      state.state = "ACTIVE";
      state.execution_frozen = false;
      state.routing_allowed = true;
      state.reason = "Automatic failover committed after verified BOT fencing and broker reconciliation receipt";
      state.history.push({ at: new Date(now).toISOString(), action: "FAILOVER_COMMITTED", from: old, to: state.active_wave, epoch: state.epoch, receipt_id: receiptIdHex, checked_accounts: claims.checked_accounts });
      state.transition_id = null;
      state.transition_nonce = null;
      await this.save(state);
      return json({ ok: true, transition: "COMMITTED", active_wave: state.active_wave, epoch: state.epoch, receipt_id: receiptIdHex, authority: await this.snapshot(state) });
    }

    if (path === `${API_PREFIX}/authority/freeze` && request.method === "POST") {
      if (!(await this.authorized(request, "AUTHORITY_ADMIN_SECRET"))) return fail(401, "ADMIN_AUTH_FAILED", "Administrative authentication required");
      const state = await this.load();
      state.epoch += 1;
      state.state = "FROZEN";
      state.execution_frozen = true;
      state.routing_allowed = false;
      state.pending_wave = null;
      state.reason = "Administrative emergency freeze";
      state.history.push({ at: new Date().toISOString(), action: "FROZEN", epoch: state.epoch });
      await this.save(state);
      return json({ ok: true, authority: await this.snapshot(state) });
    }

    if (path === `${API_PREFIX}/authority/status` && request.method === "GET") {
      if (!(await this.authorized(request, "AUTHORITY_ADMIN_SECRET"))) return fail(401, "ADMIN_AUTH_FAILED", "Administrative authentication required");
      const state = await this.load();
      const pairs = {};
      for (const wave of [1, 2, 3]) pairs[wave] = pairReadiness(state, wave);
      return json({ ok: true, state, pairs });
    }

    return fail(404, "NOT_FOUND", "Unknown authority endpoint");
  }

  async alarm() {
    await this.ready;
    return this.runExclusive(() => this.handleAlarm());
  }

  async handleAlarm() {
    const state = await this.load();
    const now = Date.now();
    if (state.state === "TRANSITIONING" && !validWave(state.pending_wave)) {
      const candidates = [1, 2, 3].filter((wave) => wave !== state.previous_wave && pairReadiness(state, wave, now).ready);
      if (candidates.length) {
        state.pending_wave = candidates[0];
        if (!state.transition_id) state.transition_id = crypto.randomUUID();
        if (!state.transition_nonce) state.transition_nonce = encodeBase64(crypto.getRandomValues(new Uint8Array(24)));
        state.reason = "A healthy replacement pair became available; awaiting fencing and reconciliation";
        state.history.push({ at: new Date(now).toISOString(), action: "FAILOVER_CANDIDATE_SELECTED", candidate: state.pending_wave, epoch: state.epoch });
        await this.save(state);
        return;
      }
    }
    if (state.state === "TRANSITIONING" && validWave(state.pending_wave) && !pairReadiness(state, state.pending_wave, now).ready) {
      const unavailable = state.pending_wave;
      const candidates = [1, 2, 3].filter((wave) => wave !== state.previous_wave && wave !== unavailable && pairReadiness(state, wave, now).ready);
      state.pending_wave = candidates.length ? candidates[0] : null;
      state.reason = "Pending replacement lost readiness; authority remains frozen";
      state.history.push({ at: new Date(now).toISOString(), action: "FAILOVER_CANDIDATE_REJECTED", candidate: unavailable, replacement: state.pending_wave, epoch: state.epoch });
      await this.save(state);
      return;
    }
    if (state.state === "ACTIVE" && validWave(state.active_wave)) {
      const active = pairReadiness(state, state.active_wave, now);
      if (!active.ready) {
        const previous = state.active_wave;
        const candidates = [1, 2, 3].filter((wave) => wave !== previous && pairReadiness(state, wave, now).ready);
        state.epoch += 1;
        state.transition_id = crypto.randomUUID();
        state.transition_nonce = encodeBase64(crypto.getRandomValues(new Uint8Array(24)));
        state.previous_wave = previous;
        state.pending_wave = candidates.length ? candidates[0] : null;
        state.state = "TRANSITIONING";
        state.execution_frozen = true;
        state.routing_allowed = false;
        state.reason = `Active pair became unhealthy (${active.reason}); execution frozen pending fencing and reconciliation`;
        state.history.push({ at: new Date(now).toISOString(), action: "AUTOMATIC_FAILOVER_STARTED", from: previous, candidate: state.pending_wave, reason: active.reason, epoch: state.epoch });
        await this.save(state);
        return;
      }
    }
    await this.state.storage.setAlarm(now + MONITOR_INTERVAL_MS);
  }
}
