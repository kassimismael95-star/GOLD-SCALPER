"""Authenticated WEB-to-BOT bridge for Gold Scalper AI.

Install as web_bot_bridge.py beside app.py.

Required WEB environment variables:
    BOT_API_URL
    WEB_SHARED_SECRET

The WEB application must authenticate browser requests and apply CSRF
protection before this blueprint handles them.

Runtime truth:
    desired_state is the requested state and is never treated as proof that
    the trading engine is running. runtime_confirmed is true only when the
    BOT reports actual_state=RUNNING and fresh, connected, broker-reconciled
    telemetry confirms engine_state=RUNNING.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
import uuid
import threading

from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


# ---------------------------------------------------------------------
# Limits and errors
# ---------------------------------------------------------------------

MAX_REQUEST_BYTES = 65536
MAX_RESPONSE_BYTES = 1048576
MAX_IDENTIFIER_LENGTH = 200
TELEMETRY_MAX_AGE_SECONDS = 20.0
DEFAULT_BOT_API_URLS = (
    "https://gold-trading-bot-1-15n5.onrender.com",
    "https://gold-trading-bot-1h2n.onrender.com",
    "https://gold-trading-bot-lrqo.onrender.com",
)

ALLOWED_ROLES = {"customer", "admin"}
ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE"}

# Shared provider contract version. The bridge remains transport-only: it does
# not select an execution provider or hold provider credentials. WEB wave
# authority and the BOT's per-account execution lease remain authoritative.
EXECUTION_PROVIDER_CONTRACT_VERSION = 1
EXECUTION_PROVIDERS = frozenset({"connector"})


class BotBridgeError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)


# ---------------------------------------------------------------------
# HTTP redirect protection
# ---------------------------------------------------------------------

class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward signed WEB headers to a redirect destination."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


# ---------------------------------------------------------------------
# Signed BOT API client
# ---------------------------------------------------------------------

class BotBridge:
    """Signed BOT client with primary-first, health-aware upstream selection.

    BOT_API_URLS is a comma-separated ordered list (primary first). BOT_API_URL
    remains supported for backward compatibility. Only GET requests are retried
    across upstreams after a transport/availability failure. Mutating requests
    are never automatically replayed because a timeout can happen after the BOT
    has already committed the operation.
    """

    def __init__(self, base_url=None, secret=None, timeout=7, urls=None, route_resolver=None):
        # In production the WEB app supplies a resolver backed by the shared
        # Neon wave authority. When present, it is the sole source of routing;
        # the legacy multi-upstream pool is never consulted as a fallback.
        self.route_resolver = route_resolver
        if urls is not None:
            raw_urls = urls
        elif base_url is not None:
            raw_urls = [base_url]
        else:
            configured = os.environ.get("BOT_API_URLS", "").strip()
            legacy = os.environ.get("BOT_API_URL", "").strip()
            raw_urls = (configured.split(",") if configured else ([legacy] if legacy else [])) + list(DEFAULT_BOT_API_URLS)

        if isinstance(raw_urls, str):
            raw_urls = raw_urls.split(",")
        self.base_urls = []
        for item in raw_urls:
            value = str(item or "").strip().rstrip("/")
            if not value:
                continue
            try:
                parsed = urlsplit(value)
                parsed_port = parsed.port
            except ValueError as exc:
                raise RuntimeError("BOT_API_URLS contains an invalid host or port.") from exc
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment
                    or (parsed_port is not None and not (1 <= parsed_port <= 65535))):
                raise RuntimeError(
                    "Every BOT_API_URLS entry must be a valid HTTPS base URL without credentials, query parameters or fragments."
                )
            if value not in self.base_urls:
                self.base_urls.append(value)
        if not self.base_urls:
            raise RuntimeError("Configure BOT_API_URLS or BOT_API_URL with at least one HTTPS BOT URL.")

        raw_secret = secret if secret is not None else os.environ.get("WEB_SHARED_SECRET", "")
        self.secret = str(raw_secret)
        if len(self.secret) < 32:
            raise RuntimeError("WEB_SHARED_SECRET must contain at least 32 characters.")

        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 7
        self.timeout = max(3, min(timeout, 20))
        try:
            cooldown = int(os.environ.get("BOT_FAILOVER_COOLDOWN_SECONDS", "20"))
        except (TypeError, ValueError):
            cooldown = 20
        self.cooldown = max(5, min(cooldown, 300))
        self._opener = build_opener(_NoRedirectHandler())
        self._lock = threading.Lock()
        self._unhealthy_until = {}
        self._last_failure = {}
        self._probe_cursor = 0

    @staticmethod
    def _validate_path(path):
        if not isinstance(path, str):
            raise BotBridgeError(400, "Invalid BOT API path.")
        allowed_prefixes = ("/api/v1/web/", "/api/v1/workers/")
        allowed_exact = {"/api/v1/wave/identity", "/api/v1/engine/config"}
        if (not (path.startswith(allowed_prefixes) or path in allowed_exact)
                or path.startswith("//") or "\\" in path or "#" in path or "?" in path
                or re.search(r"[\x00-\x20\x7f]", path)):
            raise BotBridgeError(400, "Invalid BOT API path.")
        for segment in path.split("/"):
            lowered = segment.lower()
            if segment in (".", "..") or "%2f" in lowered or "%5c" in lowered:
                raise BotBridgeError(400, "Invalid BOT API path.")
        return path

    @staticmethod
    def _encode_query(query):
        if query is None:
            return ""
        if not isinstance(query, dict):
            raise BotBridgeError(400, "Invalid BOT query.")
        try:
            return urlencode(query, doseq=True)
        except Exception as exc:
            raise BotBridgeError(400, "Invalid BOT query parameters.") from exc

    @staticmethod
    def _read_json_response(response):
        body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise BotBridgeError(502, "BOT response exceeded the permitted size.")
        if not body:
            return {}
        try:
            result = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BotBridgeError(502, "BOT returned an invalid response.") from exc
        if not isinstance(result, dict):
            raise BotBridgeError(502, "BOT returned an unexpected response.")
        return result

    def _ordered_urls(self, path):
        if self.route_resolver is None:
            raise BotBridgeError(503, "Shared wave authority is required; BOT routing is blocked.")
        if self.route_resolver is not None:
            try:
                route = self.route_resolver(path)
            except BotBridgeError:
                raise
            except Exception as exc:
                raise BotBridgeError(503, "Shared wave authority is unavailable; BOT routing is blocked.") from exc
            if not isinstance(route, dict):
                raise BotBridgeError(503, "Shared wave authority returned an invalid BOT route.")
            wave = route.get("active_wave")
            epoch = route.get("epoch")
            state = route.get("state")
            service_id = route.get("service_id")
            base_url = route.get("base_url")
            control_plane = state == "CONTROL_PLANE" and self._is_control_plane_path(path) and epoch == 0
            if (isinstance(wave, bool) or wave not in (1, 2, 3)
                    or isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 0
                    or (state != "ACTIVE" and not control_plane) or service_id != "BOT%d" % wave
                    or not isinstance(base_url, str) or not base_url):
                raise BotBridgeError(503, "Shared wave authority is blocked or has an invalid BOT pairing.")
            try:
                parsed = urlsplit(base_url)
                port = parsed.port
            except ValueError as exc:
                raise BotBridgeError(503, "The active wave BOT endpoint is invalid.") from exc
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                    or parsed.password or parsed.query or parsed.fragment
                    or parsed.path not in ("", "/")
                    or (port is not None and not (1 <= port <= 65535))):
                raise BotBridgeError(503, "The active wave BOT endpoint is invalid.")
            # The authority resolver may select only a BOT URL already present
            # in this WEB deployment's configured allow-list. This prevents a
            # compromised/misconfigured resolver from turning the bridge into
            # an arbitrary signed-request proxy.
            normalized = base_url.rstrip("/")
            configured = {item.rstrip("/") for item in self.base_urls}
            if normalized not in configured:
                raise BotBridgeError(503, "The active BOT endpoint is not in this WEB service's configured pairing allow-list.")
            # Exactly one candidate: this resolver is the same configured-wave
            # pairing returned by app.py at /api/wave/current as bot_route.
            # GET retry and mutation retry cannot drift to a different wave or BOT.
            self._active_route_log = (wave, epoch, service_id)
            self._active_route_identity = (str(wave), str(epoch))
            return [base_url.rstrip("/")]

        now = time.monotonic()
        with self._lock:
            healthy = [u for u in self.base_urls if self._unhealthy_until.get(u, 0) <= now]
            if healthy:
                return healthy
            # All endpoints are cooling: rotate probes across the entire pool.
            # This allows a recovered secondary to be rediscovered promptly.
            start = self._probe_cursor % len(self.base_urls)
            self._probe_cursor = (self._probe_cursor + 1) % len(self.base_urls)
            return self.base_urls[start:] + self.base_urls[:start]

    @staticmethod
    def _is_control_plane_path(path):
        """Narrow allow-list for non-execution requests permitted before bootstrap."""
        if not isinstance(path, str):
            return False
        exact = {
            "/api/v1/web/users/sync", "/api/v1/web/accounts",
            "/api/v1/web/admin/accounts", "/api/v1/web/admin/workers",
            "/api/v1/web/admin/connectors", "/api/v1/web/admin/audit",
            "/api/v1/web/admin/entitlements",
        }
        if path in exact:
            return True
        patterns = (
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/licence/activate",
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/accounts",
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/entitlement",
        )
        return any(re.fullmatch(pattern, path) for pattern in patterns)

    def _mark_healthy(self, url):
        with self._lock:
            self._unhealthy_until.pop(url, None)
            self._last_failure.pop(url, None)

    def _mark_unhealthy(self, url, reason):
        with self._lock:
            self._unhealthy_until[url] = time.monotonic() + self.cooldown
            self._last_failure[url] = str(reason)[:160]

    def request(self, method, path, actor, role, payload=None, query=None, upstream_headers=None):
        method = str(method).upper()
        if method not in ALLOWED_METHODS:
            raise BotBridgeError(405, "Unsupported BOT method.")
        path = self._validate_path(path)
        if (role not in ALLOWED_ROLES or not isinstance(actor, str) or not actor
                or len(actor) > MAX_IDENTIFIER_LENGTH):
            raise BotBridgeError(401, "A valid authenticated WEB identity is required.")

        query_string = self._encode_query(query)
        target = path + (("?" + query_string) if query_string else "")
        if len(target) > 4096:
            raise BotBridgeError(400, "BOT request URL is too long.")
        if payload is None:
            raw = b""
        else:
            try:
                raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False,
                                 allow_nan=False).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise BotBridgeError(400, "Invalid BOT request payload.") from exc
        if len(raw) > MAX_REQUEST_BYTES:
            raise BotBridgeError(413, "Request payload is too large.")

        urls = self._ordered_urls(path)
        route_identity = getattr(self, "_active_route_identity", None)
        if not route_identity or len(route_identity) != 2:
            raise BotBridgeError(503, "Shared wave authority identity is unavailable; BOT routing is blocked.")
        wave_id, wave_epoch = route_identity
        timestamp = "%.6f" % time.time()
        canonical = "\n".join((timestamp, method, target, actor, role,
                                hashlib.sha256(raw).hexdigest(), wave_id, wave_epoch))
        signature = hmac.new(self.secret.encode("utf-8"), canonical.encode("utf-8"),
                             hashlib.sha256).hexdigest()
        headers = {
            "Accept": "application/json", "Content-Type": "application/json",
            "X-Web-Timestamp": timestamp, "X-Web-Actor": actor,
            "X-Web-Role": role, "X-Web-Signature": signature,
            "X-GS-Wave-ID": wave_id, "X-GS-Wave-Epoch": wave_epoch,
        }
        if upstream_headers is not None:
            if not isinstance(upstream_headers, dict) or set(upstream_headers) - {"Authorization"}:
                raise BotBridgeError(400, "Unsupported upstream authentication headers.")
            bearer = upstream_headers.get("Authorization", "")
            if bearer and (not isinstance(bearer, str) or not bearer.startswith("Bearer ")
                           or len(bearer) > 8192 or "\r" in bearer or "\n" in bearer):
                raise BotBridgeError(400, "Invalid worker bearer authentication.")
            if bearer:
                headers["Authorization"] = bearer

        if self.route_resolver is not None:
            route_info = getattr(self, "_active_route_log", None)
            if route_info:
                logging.getLogger("gold_scalper.web_bot_bridge").debug(
                    "BOT_WAVE_ROUTE wave=%s epoch=%s service=%s method=%s path=%s",
                    route_info[0], route_info[1], route_info[2], method, path
                )
        if not urls:
            urls = [self.base_urls[0]]
        # Reads are safe to retry. Mutations are sent to exactly one upstream;
        # a lost response is ambiguous and must never cause blind replay.
        candidates = urls if method == "GET" else urls[:1]
        last_error = None
        for index, base_url in enumerate(candidates):
            bot_request = Request(base_url + target,
                                  data=raw if method != "GET" else None,
                                  method=method, headers=headers)
            try:
                with self._opener.open(bot_request, timeout=self.timeout) as response:
                    result = self._read_json_response(response)
                self._mark_healthy(base_url)
                if index:
                    logging.getLogger("gold_scalper.web_bot_bridge").warning(
                        "BOT_FAILOVER_SUCCESS method=%s path=%s selected_upstream=%s",
                        method, path, base_url)
                return result
            except HTTPError as exc:
                try:
                    body = exc.read(16384)
                    parsed = json.loads(body.decode("utf-8"))
                except Exception:
                    parsed = {}
                if not isinstance(parsed, dict):
                    parsed = {}
                message = parsed.get("error") or parsed.get("message") or "BOT request failed."
                status = int(exc.code) if 400 <= int(exc.code) <= 599 else 502
                last_error = BotBridgeError(status, str(message)[:500])
                if status in (502, 503, 504):
                    self._mark_unhealthy(base_url, "HTTP %s" % status)
                    if method == "GET" and index + 1 < len(candidates):
                        continue
                raise last_error from exc
            except BotBridgeError as exc:
                last_error = exc
                if method == "GET" and index + 1 < len(candidates):
                    self._mark_unhealthy(base_url, str(exc))
                    continue
                raise
            except (URLError, TimeoutError, OSError) as exc:
                self._mark_unhealthy(base_url, type(exc).__name__)
                logging.getLogger("gold_scalper.web_bot_bridge").warning(
                    "BOT_UPSTREAM_UNAVAILABLE method=%s path=%s upstream=%s error_type=%s error=%s",
                    method, path, base_url, type(exc).__name__, str(exc)[:240])
                last_error = BotBridgeError(502, "BOT service is temporarily unavailable.")
                if method == "GET" and index + 1 < len(candidates):
                    continue
                raise last_error from exc
            except Exception as exc:
                logging.getLogger("gold_scalper.web_bot_bridge").exception(
                    "BOT_BRIDGE_UNEXPECTED_FAILURE method=%s path=%s upstream=%s",
                    method, path, base_url)
                raise BotBridgeError(502, "BOT communication failed.") from exc
        raise last_error or BotBridgeError(502, "All configured BOT services are unavailable.")


# ---------------------------------------------------------------------
# Data conversion and runtime-truth helpers
# ---------------------------------------------------------------------

def _iso_timestamp(value):
    if value in (None, ""):
        return None
    try:
        stamp = float(value)
        if not math.isfinite(stamp):
            return None
        return (
            _dt.datetime.fromtimestamp(stamp, tz=_dt.timezone.utc)
            .isoformat()
            .replace("+00:00", "Z")
        )
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _safe_segment(value):
    value = str(value or "").strip()
    if (
        not value
        or len(value) > MAX_IDENTIFIER_LENGTH
        or re.search(r"[\r\n/\\\x00]", value)
        or value in (".", "..")
    ):
        raise BotBridgeError(400, "Invalid resource identifier.")
    return quote(value, safe="")


def _finite_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _runtime_confirmation(account):
    """Return conservative runtime facts; never infer RUNNING from intent."""
    if not isinstance(account, dict):
        account = {}
    telemetry = account.get("telemetry")
    if not isinstance(telemetry, dict):
        telemetry = {}

    age = _finite_number(telemetry.get("age_seconds"))
    connected = telemetry.get("mt5_connected") is True
    fresh = age is not None and 0.0 <= age <= TELEMETRY_MAX_AGE_SECONDS and connected
    engine_running = str(telemetry.get("engine_state") or "").strip().upper() == "RUNNING"
    broker_reconciled = telemetry.get("broker_reconciled") is True
    actual_running = str(account.get("actual_state") or "").strip().upper() == "RUNNING"

    return {
        "runtime_fresh": bool(fresh),
        "runtime_confirmed": bool(fresh and engine_running and broker_reconciled and actual_running),
    }


def _account_shape(account):
    if not isinstance(account, dict):
        account = {}
    result = dict(account)
    telemetry = result.get("telemetry") or {}
    if not isinstance(telemetry, dict):
        telemetry = {}
    telemetry = dict(telemetry)

    runtime = _runtime_confirmation(result)
    telemetry["connected_to_broker"] = telemetry.get("mt5_connected") is True
    telemetry["runtime_fresh"] = runtime["runtime_fresh"]
    telemetry["runtime_confirmed"] = runtime["runtime_confirmed"]
    if "entries_allowed" in result:
        telemetry["entries_enabled"] = bool(result.get("entries_allowed"))
    telemetry["updated_at"] = _iso_timestamp(telemetry.get("updated_at"))

    # Keep requested state for compatibility; expose actual state separately.
    desired_state = result.get("desired_state", "STOPPED")
    result.update({
        "label": result.get("label") or (
            "%s %s" % (result.get("broker") or "MT5", result.get("login") or "")
        ).strip(),
        "symbol": result.get("symbol_hint") or "AUTO",
        "is_deleted": not bool(result.get("is_active", True)),
        "state": desired_state,
        "status": desired_state,
        "desired_state": desired_state,
        "actual_state": result.get("actual_state", "UNKNOWN"),
        "runtime_fresh": runtime["runtime_fresh"],
        "runtime_confirmed": runtime["runtime_confirmed"],
        "telemetry": telemetry,
        "connection": result.get("connection", "offline"),
    })
    return result


def _command_status(value):
    status = str(value or "").strip().lower()
    if status in ("confirmed", "completed", "complete", "success", "succeeded"):
        return "DONE"
    if status in ("failed", "rejected", "expired", "cancelled", "canceled"):
        return "FAILED"
    return "PENDING"


def _command_broker_confirmed(value):
    # A queued/accepted/created command is not a broker-confirmed result.
    return str(value or "").strip().lower() in (
        "confirmed", "completed", "complete", "success", "succeeded"
    )


def _json_object():
    from flask import request
    data = request.get_json(silent=True)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise BotBridgeError(400, "A JSON object is required.")
    return data


# ---------------------------------------------------------------------
# Flask blueprint
# ---------------------------------------------------------------------

def create_blueprint(get_identity, bridge=None, on_licence_activated=None):
    """Create WEB-compatible routes backed by the BOT API.

    get_identity() must return a trusted identity dictionary. Browser-supplied
    user IDs and roles are never trusted. Authentication and CSRF validation
    must be performed by the parent WEB application.
    """
    from flask import Blueprint, current_app, jsonify, request

    if not callable(get_identity):
        raise RuntimeError("create_blueprint requires a trusted get_identity function.")

    bp = Blueprint("gold_scalper_bot_bridge", __name__)
    client = bridge if bridge is not None else BotBridge()

    @bp.before_request
    def limit_request_body():
        if request.content_length is not None and request.content_length > MAX_REQUEST_BYTES:
            return jsonify({"error": "Request payload is too large."}), 413
        return None

    def identity():
        try:
            value = get_identity()
        except BotBridgeError:
            raise
        except Exception as exc:
            raise BotBridgeError(401, "Please sign in again.") from exc
        if not isinstance(value, dict) or not value.get("user_id"):
            raise BotBridgeError(401, "Please sign in again.")
        actor = str(value["user_id"])
        role = value.get("role")
        active = bool(value.get("is_active", True))
        if not actor or len(actor) > MAX_IDENTIFIER_LENGTH:
            raise BotBridgeError(401, "Invalid WEB identity.")
        if role not in ALLOWED_ROLES:
            raise BotBridgeError(403, "A valid WEB role is required.")
        if not active:
            raise BotBridgeError(403, "This WEB account is disabled.")
        return actor, role, active

    def ensure_user(actor, role, active=True):
        if role == "customer":
            # Email is taken only from the trusted server-side identity provider callback.
            try:
                trusted = get_identity() or {}
                email = str(trusted.get("email") or trusted.get("email_address") or "").strip().lower()[:320] or None
            except Exception:
                email = None
            client.request(
                "POST", "/api/v1/web/users/sync", "web-bridge-service", "admin",
                {"user_id": actor, "is_active": bool(active), "email": email},
            )

    def call(method, path, payload=None, query=None):
        actor, role, active = identity()
        ensure_user(actor, role, active)
        return client.request(method, path, actor, role, payload, query)

    def respond(fn):
        try:
            result = fn()
            if not isinstance(result, dict):
                raise BotBridgeError(502, "Unexpected bridge response.")
            return jsonify(result)
        except BotBridgeError as exc:
            current_app.logger.warning(
                "WEB_BRIDGE_REJECTED method=%s path=%s status=%s reason=%s",
                request.method, request.path, exc.status, str(exc)[:300],
            )
            return jsonify({"error": str(exc)}), exc.status
        except Exception:
            current_app.logger.exception(
                "WEB_BRIDGE_UNEXPECTED_FAILURE method=%s path=%s",
                request.method, request.path,
            )
            return jsonify({"error": "The WEB-to-BOT request could not be completed."}), 500

    def account_path(account_id, suffix=""):
        return "/api/v1/web/accounts/" + _safe_segment(account_id) + suffix

    def require_admin():
        # The WEB app's global /api/admin/* middleware additionally requires
        # the configured BOOTSTRAP_ADMIN_EMAIL and database admin role before
        # this bridge route can execute. Keep this BOT-facing role check too.
        _actor, role, _active = identity()
        if role != "admin":
            raise BotBridgeError(403, "Owner administrator access is required.")

    # First-time connector enrollment. The parent WEB app has already validated
    # the customer's bearer session and CSRF token before this route is reached.
    @bp.post("/api/connector/enrollment")
    def customer_connector_enrollment():
        """Reject customer-owned workers: this installation is an owner-managed shared pool."""
        def run():
            identity()  # Require an authenticated WEB session before returning the policy denial.
            raise BotBridgeError(403, "Customer connector enrollment is disabled. Shared Windows workers must be enrolled by the owner administrator through /api/admin/enroll-tokens.")
        return respond(run)

    # Health
    @bp.get("/api/health/ready")
    def ready():
        def run():
            actor, _role, _active = identity()
            result = call("GET", "/api/v1/web/users/%s/entitlement" % _safe_segment(actor))
            return {
                "status": "ok",
                "licence_service": "ok",
                "entitlement_active": bool(result.get("active")),
                "bot_service": "reachable",
            }
        return respond(run)

    # Licences
    @bp.get("/api/licences/status")
    def licence_status():
        def run():
            actor, _role, _active = identity()
            result = dict(call("GET", "/api/v1/web/users/%s/entitlement" % _safe_segment(actor)))
            for key in ("expires_at", "trial_last_activated_at", "trial_last_expires_at", "trial_cooldown_until"):
                if key in result:
                    result[key] = _iso_timestamp(result.get(key))
            return result
        return respond(run)

    @bp.post("/api/licences/activate")
    def licence_activate():
        def run():
            actor, role, active = identity()
            ensure_user(actor, role, active)
            data = _json_object()
            code = str(data.get("code") or "").strip().upper()
            if not code:
                raise BotBridgeError(400, "Licence code is required.")
            if len(code) > 100:
                raise BotBridgeError(400, "Invalid licence code.")
            activation_id = str(
                data.get("activation_id") or request.headers.get("Idempotency-Key") or uuid.uuid4().hex
            )
            if len(activation_id) > 200 or re.search(r"[\r\n]", activation_id):
                raise BotBridgeError(400, "Invalid activation identifier.")
            # Reuse the exact same activation_id for every attempt. The BOT persists
            # activation_requests under (user_id, activation_id), making a lost
            # response safe to retry without consuming another licence/trial use.
            payload = {"code": code, "activation_id": activation_id}
            last_error = None
            for attempt in range(3):
                try:
                    result = dict(client.request(
                        "POST", "/api/v1/web/users/%s/licence/activate" % _safe_segment(actor),
                        actor, role, payload,
                    ))
                    last_error = None
                    break
                except BotBridgeError as exc:
                    last_error = exc
                    if exc.status not in (429, 500, 502, 503, 504) or attempt >= 2:
                        raise
                    time.sleep(0.20 * (2 ** attempt))
            if last_error is not None:
                raise last_error
            # Optional server-side callback: the WEB app owns durable notification
            # deduplication and provider credentials. It is invoked only after BOT
            # confirms successful activation; repeated idempotent activations are
            # safe because the callback must enforce a unique user/activation key.
            if result.get("active") is True and callable(on_licence_activated):
                try:
                    on_licence_activated(actor, code, activation_id, result)
                except Exception:
                    current_app.logger.exception(
                        "LICENCE_ACTIVATION_NOTIFICATION_CALLBACK_FAILED user_id=%s", actor
                    )
            for key in ("expires_at", "trial_last_activated_at", "trial_last_expires_at", "trial_cooldown_until"):
                if key in result:
                    result[key] = _iso_timestamp(result.get(key))
            return result
        return respond(run)

    # Customer accounts
    @bp.get("/api/accounts")
    def list_accounts():
        def run():
            actor, role, active = identity()
            ensure_user(actor, role, active)
            result = client.request(
                "GET", "/api/v1/web/users/%s/accounts" % _safe_segment(actor), actor, role
            )
            accounts = result.get("accounts", [])
            if not isinstance(accounts, list):
                accounts = []
            return {"accounts": [_account_shape(account) for account in accounts]}
        return respond(run)

    @bp.post("/api/accounts")
    def create_account():
        def run():
            data = _json_object()
            actor, role, active = identity()
            ensure_user(actor, role, active)
            login = str(data.get("login") or "").strip()
            server = str(data.get("server") or "").strip()
            password = data.get("mt5_password") or data.get("password")
            mode = str(data.get("mode") or "demo").strip().lower()
            if not login or not login.isdigit() or len(login) > 40:
                raise BotBridgeError(400, "A valid numeric MT5 login is required.")
            if not server or len(server) > 200:
                raise BotBridgeError(400, "A valid MT5 broker server is required.")
            if not isinstance(password, str) or not password or len(password) > 512:
                raise BotBridgeError(400, "A valid MT5 password is required.")
            if mode not in ("demo", "live"):
                raise BotBridgeError(400, "Account mode must be demo or live.")
            live_risk_acknowledged = data.get("live_risk_acknowledged") is True
            if mode == "live" and not live_risk_acknowledged:
                raise BotBridgeError(400, "Explicit LIVE trading risk acknowledgement is required before saving this account.")
            symbol = data.get("symbol") or data.get("symbol_hint") or "AUTO"
            result = client.request(
                "POST", "/api/v1/web/accounts", actor, role,
                {
                    "user_id": actor, "server": server, "login": login,
                    "password": password, "mode": mode,
                    "live_risk_acknowledged": live_risk_acknowledged,
                    "label": data.get("label") or "My MT5 Account",
                    "broker": data.get("broker"), "symbol": symbol,
                },
            )
            account_id = result.get("account_id")
            if account_id is None:
                raise BotBridgeError(502, "BOT did not return an account identifier.")
            account = {
                "id": account_id,
                "label": data.get("label") or "My MT5 Account",
                "login": login,
                "server": server,
                "mode": result.get("mode", mode),
                "symbol": symbol,
                "broker": data.get("broker") or "MT5",
                "is_deleted": False,
                "desired_state": "STOPPED",
                "actual_state": "STOPPED",
                "state": "STOPPED",
                "status": "STOPPED",
                "runtime_fresh": False,
                "runtime_confirmed": False,
            }
            return {
                "account": account,
                "account_id": account_id,
                "state": result.get("state", "STOPPED"),
                "live_risk_acknowledged": result.get("live_risk_acknowledged"),
            }
        return respond(run)

    @bp.get("/api/accounts/<account_id>")
    def get_account(account_id):
        def run():
            return _account_shape(call("GET", account_path(account_id)))
        return respond(run)

    @bp.put("/api/accounts/<account_id>")
    def update_account(account_id):
        def run():
            data = _json_object()
            actor, role, active = identity()
            ensure_user(actor, role, active)
            # GET first enforces tenant ownership before any update is forwarded.
            call("GET", account_path(account_id))
            payload = {
                "user_id": actor,
                "label": data.get("label"),
                "login": data.get("login"),
                "server": data.get("server"),
                "broker": data.get("broker"),
                "symbol": data.get("symbol"),
                "mode": data.get("mode"),
                "live_risk_acknowledged": data.get("live_risk_acknowledged") is True,
            }
            password = data.get("mt5_password") or data.get("password")
            if password is not None:
                payload["password"] = password
            return client.request("PUT", account_path(account_id), actor, role, payload)
        return respond(run)

    @bp.put("/api/accounts/<account_id>/credentials")
    def update_credentials(account_id):
        def run():
            data = _json_object()
            password = data.get("mt5_password") or data.get("password")
            if not isinstance(password, str) or not password or len(password) > 512:
                raise BotBridgeError(400, "A valid MT5 password is required.")
            current = call("GET", account_path(account_id))
            checks = (("login", "login"), ("server", "server"), ("symbol", "symbol_hint"))
            for incoming, stored in checks:
                value = data.get(incoming)
                if value in (None, ""):
                    continue
                existing = current.get(stored)
                if stored == "symbol_hint" and not existing:
                    existing = "AUTO"
                if str(value) != str(existing or ""):
                    raise BotBridgeError(
                        409,
                        "Login, broker server and symbol cannot be changed in place. "
                        "Stop and remove the old account, then register the correct account.",
                    )
            actor, role, active = identity()
            ensure_user(actor, role, active)
            return client.request(
                "PUT", account_path(account_id, "/credentials"), actor, role,
                {"user_id": actor, "password": password},
            )
        return respond(run)

    @bp.delete("/api/accounts/<account_id>")
    def delete_account(account_id):
        def run():
            return call("DELETE", account_path(account_id))
        return respond(run)

    # Account commands
    @bp.post("/api/accounts/<account_id>/commands")
    def create_command(account_id):
        def run():
            data = _json_object()
            command = str(data.get("command") or data.get("type") or "").strip().upper()
            allowed = {"START", "STOP", "CLOSE_ALL", "RESET"}
            if command not in allowed:
                raise BotBridgeError(400, "Unsupported account command.")
            actor, role, active = identity()
            ensure_user(actor, role, active)
            idempotency_key = request.headers.get("Idempotency-Key") or data.get("idempotency_key")
            if idempotency_key is not None:
                idempotency_key = str(idempotency_key)
                if not idempotency_key or len(idempotency_key) > 200 or re.search(r"[\r\n]", idempotency_key):
                    raise BotBridgeError(400, "Invalid idempotency key.")
            result = dict(client.request(
                "POST", account_path(account_id, "/commands"), actor, role,
                {"user_id": actor, "type": command, "idempotency_key": idempotency_key},
            ))
            upstream_status = result.get("status") or "created"
            result["status"] = _command_status(upstream_status)
            result["broker_confirmed"] = _command_broker_confirmed(upstream_status)
            if command == "START":
                result["desired_state"] = "RUNNING"
            elif command == "STOP":
                result["desired_state"] = "STOPPED"
            # Deliberately do not set actual_state/runtime_confirmed here.
            return result
        return respond(run)

    def _shape_command(item):
        command = dict(item)
        upstream_status = command.get("status") or "created"
        command["status"] = _command_status(upstream_status)
        command["broker_confirmed"] = _command_broker_confirmed(upstream_status)
        return command

    @bp.get("/api/accounts/<account_id>/commands")
    def list_commands(account_id):
        def run():
            result = call("GET", account_path(account_id, "/commands"))
            commands = result.get("commands", [])
            if not isinstance(commands, list):
                commands = []
            return {**result, "commands": [_shape_command(item) for item in commands if isinstance(item, dict)]}
        return respond(run)

    @bp.get("/api/accounts/<account_id>/commands/<command_id>")
    def get_command(account_id, command_id):
        def run():
            _safe_segment(command_id)
            result = call("GET", account_path(account_id, "/commands/" + command_id))
            upstream_status = result.get("status") or "created"
            result["status"] = _command_status(upstream_status)
            result["broker_confirmed"] = result.get("broker_confirmed") is True or _command_broker_confirmed(upstream_status)
            return result
        return respond(run)

    # Positions and history
    @bp.get("/api/accounts/<account_id>/positions")
    def positions(account_id):
        def run():
            return call("GET", account_path(account_id, "/positions"))
        return respond(run)

    @bp.get("/api/accounts/<account_id>/history")
    def history(account_id):
        def run():
            try:
                limit = int(request.args.get("limit", "200"))
            except (TypeError, ValueError):
                limit = 200
            limit = max(1, min(limit, 1000))
            return call("GET", account_path(account_id, "/history"), query={"limit": str(limit)})
        return respond(run)

    # Administrator routes
    @bp.get("/api/admin/accounts")
    def admin_accounts():
        def run():
            require_admin()
            return call("GET", "/api/v1/web/admin/accounts")
        return respond(run)

    @bp.get("/api/admin/workers")
    def admin_workers():
        def run():
            require_admin()
            return call("GET", "/api/v1/web/admin/workers")
        return respond(run)

    @bp.get("/api/admin/connectors")
    def admin_connectors():
        def run():
            # Server-side role check uses the trusted identity returned by app.py;
            # no browser-supplied email or role is accepted.
            require_admin()
            return call("GET", "/api/v1/web/admin/connectors")
        return respond(run)

    @bp.get("/api/admin/workers/<worker_id>/logs")
    def admin_worker_logs(worker_id):
        def run():
            require_admin()
            try:
                limit = max(1, min(500, int(request.args.get("limit", "200"))))
            except (TypeError, ValueError):
                limit = 200
            query = {"limit": str(limit)}
            before = request.args.get("before")
            if before:
                query["before"] = before[:32]
            before_id = request.args.get("before_id")
            if before_id:
                query["before_id"] = before_id[:64]
            return call("GET", "/api/v1/web/admin/workers/%s/logs" % _safe_segment(worker_id), query=query)
        return respond(run)

    @bp.get("/api/admin/audit")
    def admin_audit():
        def run():
            require_admin()
            return call("GET", "/api/v1/web/admin/audit")
        return respond(run)

    @bp.get("/api/admin/entitlements")
    def admin_entitlements():
        def run():
            require_admin()
            return call("GET", "/api/v1/web/admin/entitlements")
        return respond(run)

    @bp.post("/api/admin/licence-users/<user_id>/<code>/access")
    def admin_licence_user_access(user_id, code):
        def run():
            require_admin()
            data = _json_object()
            allowed = data.get("allowed")
            if not isinstance(allowed, bool):
                raise BotBridgeError(400, "The allowed field must be true or false.")
            safe_code = str(code or "").upper()
            if safe_code not in {"BOSSMODE98", "BOSSMODE99", "BOSSMODE01D"}:
                raise BotBridgeError(400, "Unknown licence code.")
            return call("POST", "/api/v1/web/admin/entitlements/%s/%s/access" %
                        (_safe_segment(user_id), _safe_segment(safe_code)), {"allowed": allowed})
        return respond(run)

    @bp.post("/api/admin/accounts/<account_id>/commands")
    def admin_account_command(account_id):
        def run():
            require_admin()
            data = _json_object()
            command = str(data.get("type") or "").strip().upper()
            allowed = {"START", "STOP", "CLOSE_ALL", "RESET"}
            if command not in allowed:
                raise BotBridgeError(400, "Unsupported account command.")
            payload = {"type": command}
            idem = data.get("idempotency_key")
            if idem is not None:
                if not isinstance(idem, str) or not (8 <= len(idem) <= 128):
                    raise BotBridgeError(400, "Invalid idempotency_key.")
                payload["idempotency_key"] = idem
            return call(
                "POST",
                "/api/v1/web/admin/accounts/" + _safe_segment(account_id) + "/commands",
                payload,
            )
        return respond(run)

    @bp.post("/api/admin/accounts/<account_id>/release-lease")
    def admin_release_lease(account_id):
        def run():
            require_admin()
            data = _json_object()
            return call(
                "POST",
                "/api/v1/web/admin/accounts/" + _safe_segment(account_id) + "/release-lease",
                {"force_after_worker_stopped": bool(data.get("force_after_worker_stopped"))},
            )
        return respond(run)

    @bp.post("/api/admin/workers/<worker_id>/revoke")
    def admin_revoke_worker(worker_id):
        def run():
            require_admin()
            return call(
                "POST",
                "/api/v1/web/admin/workers/" + _safe_segment(worker_id) + "/revoke",
                {},
            )
        return respond(run)

    @bp.post("/api/admin/enroll-tokens")
    def admin_enroll_token():
        """Owner-only issuance of a short-lived, single-use connector token."""
        def run():
            require_admin()
            data = _json_object()
            ttl = data.get("ttl_seconds", 1800)
            if isinstance(ttl, bool) or not isinstance(ttl, int) or not 60 <= ttl <= 3600:
                raise BotBridgeError(400, "ttl_seconds must be an integer between 60 and 3600.")
            # Never accept a caller-supplied token, master key, worker identity,
            # or expiration. The BOT generates the secret and owns its lifecycle.
            if set(data) - {"ttl_seconds"}:
                raise BotBridgeError(400, "Only ttl_seconds may be supplied.")
            result = call("POST", "/api/v1/web/admin/enroll-tokens", {"ttl_seconds": ttl})
            token = result.get("enrollment_token")
            expires_at = result.get("expires_at")
            expires_in = result.get("expires_in_seconds")
            if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", token)
                    or result.get("single_use") is not True
                    or isinstance(expires_at, bool) or not isinstance(expires_at, (int, float))
                    or not math.isfinite(float(expires_at))
                    or not time.time() < float(expires_at) <= time.time() + 3605
                    or isinstance(expires_in, bool) or not isinstance(expires_in, int)
                    or not 60 <= expires_in <= 3600):
                raise BotBridgeError(502, "The BOT returned an invalid owner enrollment authorization.")
            return {"enrollment_token": token, "expires_at": expires_at,
                    "expires_in_seconds": expires_in, "single_use": True}
        return respond(run)

    return bp
