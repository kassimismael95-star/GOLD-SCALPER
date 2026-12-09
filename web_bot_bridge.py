
"""Authenticated WEB-to-BOT bridge for Gold Scalper AI.

Install as web_bot_bridge.py beside app.py.

Required WEB environment variables:
    BOT_API_URL
    WEB_SHARED_SECRET

The WEB application must authenticate browser requests and apply CSRF
protection before this blueprint handles them.
"""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import math
import os
import re
import time
import uuid

from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import (
    HTTPRedirectHandler,
    Request,
    build_opener,
)


# ---------------------------------------------------------------------
# Limits and errors
# ---------------------------------------------------------------------

MAX_REQUEST_BYTES = 65536
MAX_RESPONSE_BYTES = 1048576
MAX_IDENTIFIER_LENGTH = 200

ALLOWED_ROLES = {"customer", "admin"}
ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE"}


class BotBridgeError(RuntimeError):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status)


# ---------------------------------------------------------------------
# HTTP redirect protection
# ---------------------------------------------------------------------

class _NoRedirectHandler(HTTPRedirectHandler):
    """Never forward signed WEB headers to a redirect destination."""

    def redirect_request(
        self,
        req,
        fp,
        code,
        msg,
        headers,
        newurl,
    ):
        return None


# ---------------------------------------------------------------------
# Signed BOT API client
# ---------------------------------------------------------------------

class BotBridge:
    def __init__(
        self,
        base_url=None,
        secret=None,
        timeout=15,
    ):
        raw_url = (
            base_url
            if base_url is not None
            else os.environ.get("BOT_API_URL", "")
        )

        self.base_url = str(raw_url).strip().rstrip("/")

        parsed = urlsplit(self.base_url)

        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
        ):
            raise RuntimeError(
                "BOT_API_URL must be a valid HTTPS base URL "
                "without credentials, query parameters or fragments."
            )

        if parsed.port is not None and not (
            1 <= parsed.port <= 65535
        ):
            raise RuntimeError("BOT_API_URL contains an invalid port.")

        raw_secret = (
            secret
            if secret is not None
            else os.environ.get("WEB_SHARED_SECRET", "")
        )

        self.secret = str(raw_secret)

        if len(self.secret) < 32:
            raise RuntimeError(
                "WEB_SHARED_SECRET must contain at least 32 characters."
            )

        try:
            timeout = int(timeout)
        except (TypeError, ValueError):
            timeout = 15

        self.timeout = max(3, min(timeout, 60))

        self._opener = build_opener(_NoRedirectHandler())

    @staticmethod
    def _validate_path(path):
        if not isinstance(path, str):
            raise BotBridgeError(400, "Invalid BOT API path.")

        if (
            not path.startswith("/api/v1/web/")
            or path.startswith("//")
            or "\\" in path
            or "#" in path
            or "?" in path
            or re.search(r"[\x00-\x20\x7f]", path)
        ):
            raise BotBridgeError(400, "Invalid BOT API path.")

        # Reject dot segments and encoded path separators.
        for segment in path.split("/"):
            lowered = segment.lower()

            if (
                segment in (".", "..")
                or "%2f" in lowered
                or "%5c" in lowered
            ):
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
            raise BotBridgeError(
                400,
                "Invalid BOT query parameters.",
            ) from exc

    @staticmethod
    def _read_json_response(response):
        body = response.read(MAX_RESPONSE_BYTES + 1)

        if len(body) > MAX_RESPONSE_BYTES:
            raise BotBridgeError(
                502,
                "BOT response exceeded the permitted size.",
            )

        if not body:
            return {}

        try:
            result = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise BotBridgeError(
                502,
                "BOT returned an invalid response.",
            ) from exc

        if not isinstance(result, dict):
            raise BotBridgeError(
                502,
                "BOT returned an unexpected response.",
            )

        return result

    def request(
        self,
        method,
        path,
        actor,
        role,
        payload=None,
        query=None,
    ):
        method = str(method).upper()

        if method not in ALLOWED_METHODS:
            raise BotBridgeError(
                405,
                "Unsupported BOT method.",
            )

        path = self._validate_path(path)

        if (
            role not in ALLOWED_ROLES
            or not isinstance(actor, str)
            or not actor
            or len(actor) > MAX_IDENTIFIER_LENGTH
        ):
            raise BotBridgeError(
                401,
                "A valid authenticated WEB identity is required.",
            )

        query_string = self._encode_query(query)

        target = path

        if query_string:
            target += "?" + query_string

        if len(target) > 4096:
            raise BotBridgeError(
                400,
                "BOT request URL is too long.",
            )

        if payload is None:
            raw = b""
        else:
            try:
                raw = json.dumps(
                    payload,
                    separators=(",", ":"),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise BotBridgeError(
                    400,
                    "Invalid BOT request payload.",
                ) from exc

        if len(raw) > MAX_REQUEST_BYTES:
            raise BotBridgeError(
                413,
                "Request payload is too large.",
            )

        timestamp = "%.6f" % time.time()

        canonical = "\n".join(
            (
                timestamp,
                method,
                target,
                actor,
                role,
                hashlib.sha256(raw).hexdigest(),
            )
        )

        signature = hmac.new(
            self.secret.encode("utf-8"),
            canonical.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()

        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "X-Web-Timestamp": timestamp,
            "X-Web-Actor": actor,
            "X-Web-Role": role,
            "X-Web-Signature": signature,
        }

        bot_request = Request(
            self.base_url + target,
            data=raw if method != "GET" else None,
            method=method,
            headers=headers,
        )

        try:
            with self._opener.open(
                bot_request,
                timeout=self.timeout,
            ) as response:
                return self._read_json_response(response)

        except HTTPError as exc:
            try:
                body = exc.read(16384)
                parsed = json.loads(body.decode("utf-8"))
            except Exception:
                parsed = {}

            if not isinstance(parsed, dict):
                parsed = {}

            message = (
                parsed.get("error")
                or parsed.get("message")
                or "BOT request failed."
            )

            # Never pass an arbitrary upstream status outside HTTP range.
            status = int(exc.code)

            if status < 400 or status > 599:
                status = 502

            raise BotBridgeError(
                status,
                str(message)[:500],
            ) from exc

        except BotBridgeError:
            raise

        except (URLError, TimeoutError, OSError) as exc:
            raise BotBridgeError(
                502,
                "BOT service is temporarily unavailable.",
            ) from exc

        except Exception as exc:
            raise BotBridgeError(
                502,
                "BOT communication failed.",
            ) from exc


# ---------------------------------------------------------------------
# Data conversion helpers
# ---------------------------------------------------------------------

def _iso_timestamp(value):
    if value in (None, ""):
        return None

    try:
        stamp = float(value)

        if not math.isfinite(stamp):
            return None

        return (
            _dt.datetime.fromtimestamp(
                stamp,
                tz=_dt.timezone.utc,
            )
            .isoformat()
            .replace("+00:00", "Z")
        )

    except (
        TypeError,
        ValueError,
        OverflowError,
        OSError,
    ):
        return None


def _safe_segment(value):
    value = str(value or "").strip()

    if (
        not value
        or len(value) > MAX_IDENTIFIER_LENGTH
        or re.search(r"[\r\n/\\\x00]", value)
        or value in (".", "..")
    ):
        raise BotBridgeError(
            400,
            "Invalid resource identifier.",
        )

    return quote(value, safe="")


def _account_shape(account):
    if not isinstance(account, dict):
        account = {}

    result = dict(account)

    telemetry = result.get("telemetry") or {}

    if not isinstance(telemetry, dict):
        telemetry = {}

    telemetry = dict(telemetry)

    # Preserve the BOT's original telemetry fields.
    telemetry["connected_to_broker"] = bool(
        telemetry.get("mt5_connected")
    )

    if "entries_allowed" in result:
        telemetry["entries_enabled"] = bool(
            result.get("entries_allowed")
        )

    telemetry["updated_at"] = _iso_timestamp(
        telemetry.get("updated_at")
    )

    desired_state = result.get(
        "desired_state",
        "STOPPED",
    )

    result.update({
        "label": (
            result.get("label")
            or (
                "%s %s"
                % (
                    result.get("broker") or "MT5",
                    result.get("login") or "",
                )
            ).strip()
        ),
        "symbol": result.get("symbol_hint") or "AUTO",
        "is_deleted": not bool(
            result.get("is_active", True)
        ),
        "state": desired_state,
        "status": desired_state,
        "desired_state": desired_state,
        "telemetry": telemetry,
        "connection": result.get(
            "connection",
            "offline",
        ),
    })

    return result


def _command_status(value):
    status = str(value or "").strip().lower()

    if status in (
        "confirmed",
        "completed",
        "complete",
        "success",
        "succeeded",
    ):
        return "DONE"

    if status in (
        "failed",
        "rejected",
        "expired",
        "cancelled",
        "canceled",
    ):
        return "FAILED"

    return "PENDING"


def _json_object():
    from flask import request

    data = request.get_json(silent=True)

    if data is None:
        return {}

    if not isinstance(data, dict):
        raise BotBridgeError(
            400,
            "A JSON object is required.",
        )

    return data


# ---------------------------------------------------------------------
# Flask blueprint
# ---------------------------------------------------------------------

def create_blueprint(get_identity, bridge=None):
    """Create WEB-compatible routes backed by the BOT API.

    get_identity() must return a trusted identity dictionary.

    Browser-supplied user IDs and roles are never trusted.
    """

    from flask import Blueprint, current_app, jsonify, request

    if not callable(get_identity):
        raise RuntimeError(
            "create_blueprint requires a trusted get_identity function."
        )

    bp = Blueprint(
        "gold_scalper_bot_bridge",
        __name__,
    )

    client = bridge if bridge is not None else BotBridge()

    # -----------------------------------------------------------------
    # Request limits and identity
    # -----------------------------------------------------------------

    @bp.before_request
    def limit_request_body():
        if (
            request.content_length is not None
            and request.content_length > MAX_REQUEST_BYTES
        ):
            return jsonify({
                "error": "Request payload is too large."
            }), 413

        return None

    def identity():
        try:
            value = get_identity()
        except BotBridgeError:
            raise
        except Exception as exc:
            raise BotBridgeError(
                401,
                "Please sign in again.",
            ) from exc

        if (
            not isinstance(value, dict)
            or not value.get("user_id")
        ):
            raise BotBridgeError(
                401,
                "Please sign in again.",
            )

        actor = str(value["user_id"])
        role = value.get("role")
        active = bool(value.get("is_active", True))

        if (
            not actor
            or len(actor) > MAX_IDENTIFIER_LENGTH
        ):
            raise BotBridgeError(
                401,
                "Invalid WEB identity.",
            )

        if role not in ALLOWED_ROLES:
            raise BotBridgeError(
                403,
                "A valid WEB role is required.",
            )

        if not active:
            raise BotBridgeError(
                403,
                "This WEB account is disabled.",
            )

        return actor, role, active

    def ensure_user(actor, role, active=True):
        if role == "customer":
            client.request(
                "POST",
                "/api/v1/web/users/sync",
                "web-bridge-service",
                "admin",
                {
                    "user_id": actor,
                    "is_active": bool(active),
                },
            )

    def call(method, path, payload=None, query=None):
        actor, role, active = identity()

        ensure_user(
            actor,
            role,
            active,
        )

        return client.request(
            method,
            path,
            actor,
            role,
            payload,
            query,
        )

    def respond(fn):
        try:
            result = fn()

            if not isinstance(result, dict):
                raise BotBridgeError(
                    502,
                    "Unexpected bridge response.",
                )

            return jsonify(result)

        except BotBridgeError as exc:
            current_app.logger.warning(
                "WEB_BRIDGE_REJECTED method=%s path=%s status=%s reason=%s",
                request.method,
                request.path,
                exc.status,
                str(exc)[:300],
            )

            return jsonify({
                "error": str(exc)
            }), exc.status

        except Exception:
            current_app.logger.exception(
                "WEB_BRIDGE_UNEXPECTED_FAILURE method=%s path=%s",
                request.method,
                request.path,
            )

            return jsonify({
                "error": (
                    "The WEB-to-BOT request could not be completed."
                )
            }), 500

    def account_path(account_id, suffix=""):
        return (
            "/api/v1/web/accounts/"
            + _safe_segment(account_id)
            + suffix
        )

    def require_admin():
        _actor, role, _active = identity()

        if role != "admin":
            raise BotBridgeError(
                403,
                "Administrator access is required.",
            )

    # -----------------------------------------------------------------
    # Health
    # -----------------------------------------------------------------

    @bp.get("/api/health/ready")
    def ready():
        def run():
            actor, _role, _active = identity()

            result = call(
                "GET",
                "/api/v1/web/users/%s/entitlement"
                % _safe_segment(actor),
            )

            return {
                "status": "ok",
                "licence_service": "ok",
                "entitlement_active": bool(
                    result.get("active")
                ),
                "bot_service": "reachable",
            }

        return respond(run)

    # -----------------------------------------------------------------
    # Licences
    # -----------------------------------------------------------------

    @bp.get("/api/licences/status")
    def licence_status():
        def run():
            actor, _role, _active = identity()

            result = call(
                "GET",
                "/api/v1/web/users/%s/entitlement"
                % _safe_segment(actor),
            )

            result = dict(result)

            if "expires_at" in result:
                result["expires_at"] = _iso_timestamp(
                    result.get("expires_at")
                )

            return result

        return respond(run)

    @bp.post("/api/licences/activate")
    def licence_activate():
        def run():
            actor, role, active = identity()

            ensure_user(actor, role, active)

            data = _json_object()

            code = str(
                data.get("code") or ""
            ).strip().upper()

            if not code:
                raise BotBridgeError(
                    400,
                    "Licence code is required.",
                )

            if len(code) > 100:
                raise BotBridgeError(
                    400,
                    "Invalid licence code.",
                )

            activation_id = str(
                data.get("activation_id")
                or request.headers.get("Idempotency-Key")
                or uuid.uuid4().hex
            )

            if len(activation_id) > 200:
                raise BotBridgeError(
                    400,
                    "Invalid activation identifier.",
                )

            result = client.request(
                "POST",
                "/api/v1/web/users/%s/licence/activate"
                % _safe_segment(actor),
                actor,
                role,
                {
                    "code": code,
                    "activation_id": activation_id,
                },
            )

            result = dict(result)

            if "expires_at" in result:
                result["expires_at"] = _iso_timestamp(
                    result.get("expires_at")
                )

            return result

        return respond(run)

    # -----------------------------------------------------------------
    # Customer accounts
    # -----------------------------------------------------------------

    @bp.get("/api/accounts")
    def list_accounts():
        def run():
            actor, role, active = identity()

            ensure_user(actor, role, active)

            result = client.request(
                "GET",
                "/api/v1/web/users/%s/accounts"
                % _safe_segment(actor),
                actor,
                role,
            )

            accounts = result.get("accounts", [])

            if not isinstance(accounts, list):
                accounts = []

            return {
                "accounts": [
                    _account_shape(account)
                    for account in accounts
                ]
            }

        return respond(run)

    @bp.post("/api/accounts")
    def create_account():
        def run():
            data = _json_object()

            actor, role, active = identity()

            ensure_user(actor, role, active)

            login = str(
                data.get("login") or ""
            ).strip()

            server = str(
                data.get("server") or ""
            ).strip()

            password = (
                data.get("mt5_password")
                or data.get("password")
            )

            mode = str(
                data.get("mode") or "demo"
            ).strip().lower()

            if not login or not login.isdigit():
                raise BotBridgeError(
                    400,
                    "A valid numeric MT5 login is required.",
                )

            if len(login) > 40:
                raise BotBridgeError(
                    400,
                    "Invalid MT5 login.",
                )

            if not server or len(server) > 200:
                raise BotBridgeError(
                    400,
                    "A valid MT5 broker server is required.",
                )

            if not isinstance(password, str) or not password:
                raise BotBridgeError(
                    400,
                    "MT5 password is required.",
                )

            if len(password) > 512:
                raise BotBridgeError(
                    400,
                    "Invalid MT5 password.",
                )

            if mode not in ("demo", "live"):
                raise BotBridgeError(
                    400,
                    "Account mode must be demo or live.",
                )

            result = client.request(
                "POST",
                "/api/v1/web/accounts",
                actor,
                role,
                {
                    "user_id": actor,
                    "server": server,
                    "login": login,
                    "password": password,
                    "mode": mode,
                    "broker": data.get("broker"),
                    "symbol": (
                        data.get("symbol")
                        or data.get("symbol_hint")
                        or "AUTO"
                    ),
                },
            )

            account_id = result.get("account_id")

            if account_id is None:
                raise BotBridgeError(
                    502,
                    "BOT did not return an account identifier.",
                )

            account = {
                "id": account_id,
                "label": (
                    data.get("label")
                    or "Gold Mobile EA"
                ),
                "login": login,
                "server": server,
                "mode": result.get("mode", mode),
                "symbol": (
                    data.get("symbol")
                    or data.get("symbol_hint")
                    or "AUTO"
                ),
                "broker": data.get("broker") or "MT5",
                "is_deleted": False,
                "desired_state": "STOPPED",
                "state": "STOPPED",
                "status": "STOPPED",
            }

            return {
                "account": account,
                "account_id": account_id,
                "state": result.get("state", "STOPPED"),
                "live_risk_acknowledged": result.get(
                    "live_risk_acknowledged"
                ),
            }

        return respond(run)

    @bp.get("/api/accounts/<account_id>")
    def get_account(account_id):
        def run():
            result = call(
                "GET",
                account_path(account_id),
            )

            return _account_shape(result)

        return respond(run)

    @bp.put("/api/accounts/<account_id>/credentials")
    def update_credentials(account_id):
        def run():
            data = _json_object()

            password = (
                data.get("mt5_password")
                or data.get("password")
            )

            if not isinstance(password, str) or not password:
                raise BotBridgeError(
                    400,
                    "MT5 password is required.",
                )

            if len(password) > 512:
                raise BotBridgeError(
                    400,
                    "Invalid MT5 password.",
                )

            current = call(
                "GET",
                account_path(account_id),
            )

            checks = (
                ("login", "login"),
                ("server", "server"),
                ("symbol", "symbol_hint"),
            )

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
                        (
                            "Login, broker server and symbol cannot "
                            "be changed in place. Stop and remove the "
                            "old account, then register the correct account."
                        ),
                    )

            actor, role, active = identity()

            ensure_user(actor, role, active)

            return client.request(
                "PUT",
                account_path(
                    account_id,
                    "/credentials",
                ),
                actor,
                role,
                {
                    "user_id": actor,
                    "password": password,
                },
            )

        return respond(run)

    @bp.delete("/api/accounts/<account_id>")
    def delete_account(account_id):
        def run():
            return call(
                "DELETE",
                account_path(account_id),
            )

        return respond(run)

    # -----------------------------------------------------------------
    # Account commands
    # -----------------------------------------------------------------

    @bp.post("/api/accounts/<account_id>/commands")
    def create_command(account_id):
        def run():
            data = _json_object()

            command = str(
                data.get("command")
                or data.get("type")
                or ""
            ).strip().upper()

            allowed = {
                "START",
                "STOP",
                "CLOSE_ALL",
                "EMERGENCY_STOP",
                "RESET",
            }

            if command not in allowed:
                raise BotBridgeError(
                    400,
                    "Unsupported account command.",
                )

            actor, role, active = identity()

            ensure_user(actor, role, active)

            idempotency_key = (
                request.headers.get("Idempotency-Key")
                or data.get("idempotency_key")
            )

            if idempotency_key is not None:
                idempotency_key = str(idempotency_key)

                if (
                    not idempotency_key
                    or len(idempotency_key) > 200
                    or re.search(r"[\r\n]", idempotency_key)
                ):
                    raise BotBridgeError(
                        400,
                        "Invalid idempotency key.",
                    )

            result = client.request(
                "POST",
                account_path(
                    account_id,
                    "/commands",
                ),
                actor,
                role,
                {
                    "user_id": actor,
                    "type": command,
                    "idempotency_key": idempotency_key,
                },
            )

            result = dict(result)

            original_status = str(
                result.get("status") or "created"
            ).lower()

            result["status"] = _command_status(
                original_status
            )

            result["broker_confirmed"] = (
                original_status in (
                    "confirmed",
                    "completed",
                    "complete",
                    "success",
                    "succeeded",
                )
            )

            # Do not invent a new state for CLOSE_ALL or RESET.
            if command == "START":
                result["desired_state"] = "RUNNING"
            elif command in ("STOP", "EMERGENCY_STOP"):
                result["desired_state"] = "STOPPED"

            return result

        return respond(run)

    @bp.get("/api/accounts/<account_id>/commands")
    def list_commands(account_id):
        def run():
            result = call(
                "GET",
                account_path(
                    account_id,
                    "/commands",
                ),
            )

            commands = result.get("commands", [])

            if not isinstance(commands, list):
                commands = []

            mapped_commands = []

            for item in commands:
                if not isinstance(item, dict):
                    continue

                command = dict(item)

                original_status = str(
                    command.get("status") or "created"
                ).lower()

                command["status"] = _command_status(
                    original_status
                )

                command["broker_confirmed"] = (
                    original_status in (
                        "confirmed",
                        "completed",
                        "complete",
                        "success",
                        "succeeded",
                    )
                )

                mapped_commands.append(command)

            return {
                **result,
                "commands": mapped_commands,
            }

        return respond(run)

    @bp.get("/api/accounts/<account_id>/commands/<command_id>")
    def get_command(account_id, command_id):
        def run():
            result = call(
                "GET",
                account_path(
                    account_id,
                    "/commands",
                ),
            )

            commands = result.get("commands", [])

            if not isinstance(commands, list):
                commands = []

            command = next(
                (
                    item
                    for item in commands
                    if isinstance(item, dict)
                    and str(item.get("id")) == str(command_id)
                ),
                None,
            )

            if not command:
                raise BotBridgeError(
                    404,
                    "Command not found.",
                )

            original_status = str(
                command.get("status") or "created"
            ).lower()

            detail = command.get("detail")

            if isinstance(detail, str):
                try:
                    detail = json.loads(detail)
                except Exception:
                    detail = {"message": detail}

            if not isinstance(detail, dict):
                detail = {}

            return {
                "command_id": command.get("id"),
                "status": _command_status(original_status),
                "result": detail,
                "broker_confirmed": (
                    original_status in (
                        "confirmed",
                        "completed",
                        "complete",
                        "success",
                        "succeeded",
                    )
                ),
            }

        return respond(run)

    # -----------------------------------------------------------------
    # Positions and history
    # -----------------------------------------------------------------

    @bp.get("/api/accounts/<account_id>/positions")
    def positions(account_id):
        def run():
            return call(
                "GET",
                account_path(
                    account_id,
                    "/positions",
                ),
            )

        return respond(run)

    @bp.get("/api/accounts/<account_id>/history")
    def history(account_id):
        def run():
            try:
                limit = int(
                    request.args.get("limit", "200")
                )
            except (TypeError, ValueError):
                limit = 200

            limit = max(1, min(limit, 1000))

            return call(
                "GET",
                account_path(
                    account_id,
                    "/history",
                ),
                query={"limit": str(limit)},
            )

        return respond(run)

    # -----------------------------------------------------------------
    # Administrator routes
    # -----------------------------------------------------------------

    @bp.get("/api/admin/accounts")
    def admin_accounts():
        def run():
            require_admin()

            return call(
                "GET",
                "/api/v1/web/admin/accounts",
            )

        return respond(run)

    @bp.get("/api/admin/workers")
    def admin_workers():
        def run():
            require_admin()

            return call(
                "GET",
                "/api/v1/web/admin/workers",
            )

        return respond(run)

    @bp.get("/api/admin/audit")
    def admin_audit():
        def run():
            require_admin()

            return call(
                "GET",
                "/api/v1/web/admin/audit",
            )

        return respond(run)

    @bp.get("/api/admin/entitlements")
    def admin_entitlements():
        def run():
            require_admin()

            return call(
                "GET",
                "/api/v1/web/admin/entitlements",
            )

        return respond(run)

    @bp.post("/api/admin/accounts/<account_id>/commands")
    def admin_account_command(account_id):
        def run():
            require_admin()

            data = _json_object()

            command = str(
                data.get("type") or ""
            ).strip().upper()

            allowed = {
                "START",
                "STOP",
                "CLOSE_ALL",
                "EMERGENCY_STOP",
                "RESET",
            }

            if command not in allowed:
                raise BotBridgeError(
                    400,
                    "Unsupported account command.",
                )

            result = call(
                "POST",
                (
                    "/api/v1/web/admin/accounts/"
                    + _safe_segment(account_id)
                    + "/commands"
                ),
                {"type": command},
            )

            return result

        return respond(run)

    @bp.post("/api/admin/accounts/<account_id>/release-lease")
    def admin_release_lease(account_id):
        def run():
            require_admin()

            data = _json_object()

            return call(
                "POST",
                (
                    "/api/v1/web/admin/accounts/"
                    + _safe_segment(account_id)
                    + "/release-lease"
                ),
                {
                    "force_after_worker_stopped": bool(
                        data.get("force_after_worker_stopped")
                    )
                },
            )

        return respond(run)

    @bp.post("/api/admin/workers/<worker_id>/revoke")
    def admin_revoke_worker(worker_id):
        def run():
            require_admin()

            return call(
                "POST",
                (
                    "/api/v1/web/admin/workers/"
                    + _safe_segment(worker_id)
                    + "/revoke"
                ),
                {},
            )

        return respond(run)

    @bp.post("/api/admin/enroll-tokens")
    def admin_enroll_token():
        def run():
            require_admin()

            data = _json_object()

            return call(
                "POST",
                "/api/v1/web/admin/enroll-tokens",
                data,
            )

        return respond(run)

    return bp
