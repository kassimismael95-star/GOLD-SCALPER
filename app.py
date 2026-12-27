
"""Gold Scalper WEB API: PostgreSQL authentication + signed BOT bridge.

Customer registration and sign-in do not require email verification.
Optional email verification and resend endpoints remain available.

Deploy separately from the static Vite/Cloudflare frontend.

Required environment variables:
    DATABASE_URL
    WEB_JWT_SECRET
    WEB_SHARED_SECRET
    BOT_API_URLS (comma-separated; BOT_API_URL remains supported)
    Optional automatic wave coordinator:
        RENDER_API_KEY_WAVE_1/2/3 (read-only service access, one key per Render workspace)
        GS_RENDER_WEB_SERVICE_ID_WAVE_1/2/3
        GS_RENDER_BOT_SERVICE_ID_WAVE_1/2/3
"""

from __future__ import annotations

import base64
import hashlib
import math
import hmac
import json
import os
import re
import secrets
import smtplib
import threading
import time
import urllib.error
import urllib.request
import uuid

from contextlib import contextmanager
from email.message import EmailMessage
from functools import wraps
from types import SimpleNamespace

import psycopg
from psycopg.rows import dict_row
from psycopg import errors as pg_errors

from flask import Flask, g, jsonify, request
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.middleware.proxy_fix import ProxyFix
from cryptography.fernet import Fernet, InvalidToken

from web_bot_bridge import BotBridge, BotBridgeError, create_blueprint


APP_NAME = "Gold Scalper WEB API"

# Proportion 1: central execution-provider contract. The WEB service owns the
# platform-wide provider decision; client browsers never receive the MetaApi
# master token. Provider execution/switching is deliberately disabled until
# the later adapter and handover proportions are implemented and verified.
EXECUTION_PROVIDER_CONTRACT_VERSION = 1
EXECUTION_PROVIDERS = ("connector", "metaapi")
DEFAULT_EXECUTION_PROVIDER = "connector"
METAAPI_MASTER_TOKEN = os.environ.get("METAAPI_TOKEN", "").strip()
METAAPI_REGION = os.environ.get("METAAPI_REGION", "").strip()

METAAPI_PROVISIONING_URL = os.environ.get(
    "METAAPI_PROVISIONING_URL",
    "https://mt-provisioning-api-v1.agiliumtrade.agiliumtrade.ai",
).strip().rstrip("/")
# MetaApi client API is separate from the provisioning API. Configure a
# region-specific base URL if MetaApi assigns this account to a dedicated region.
METAAPI_CLIENT_API_URL = os.environ.get(
    "METAAPI_CLIENT_API_URL",
    "https://mt-client-api-v1.agiliumtrade.agiliumtrade.ai",
).strip().rstrip("/")
METAAPI_CREDENTIALS_FERNET_KEY = os.environ.get(
    "METAAPI_CREDENTIALS_FERNET_KEY", ""
).strip()
# Proportion 5: MetaApi trade adapter remains disabled until the later BOT
# dispatch/ownership handover proportions pass their end-to-end acceptance.
METAAPI_TRADE_EXECUTION_ENABLED = os.environ.get(
    "METAAPI_TRADE_EXECUTION_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
# Proportion 6: automatic BOT-to-WEB dispatch is independently gated. Both
# flags must be explicitly enabled after paired-wave and reconciliation acceptance.
METAAPI_BOT_DISPATCH_ENABLED = os.environ.get(
    "METAAPI_BOT_DISPATCH_ENABLED", "false"
).strip().lower() in {"1", "true", "yes", "on"}
CENTRAL_BRIDGE_AUTH_SECRET = os.environ.get("CENTRAL_BRIDGE_AUTH_SECRET", "")
try:
    METAAPI_TRADE_MAX_VOLUME = float(os.environ.get("METAAPI_TRADE_MAX_VOLUME", "5.0"))
    if not (METAAPI_TRADE_MAX_VOLUME > 0 and METAAPI_TRADE_MAX_VOLUME < float("inf")):
        METAAPI_TRADE_MAX_VOLUME = 0.0
except (TypeError, ValueError, OverflowError):
    METAAPI_TRADE_MAX_VOLUME = 0.0
try:
    METAAPI_TRADE_MAX_AGE_SECONDS = max(15, min(300, int(os.environ.get("METAAPI_TRADE_MAX_AGE_SECONDS", "90"))))
except (TypeError, ValueError, OverflowError):
    METAAPI_TRADE_MAX_AGE_SECONDS = 90

DEFAULT_BOT_API_URLS = (
    "https://gold-trading-bot-1-15n5.onrender.com",
    "https://gold-trading-bot-1h2n.onrender.com",
    "https://gold-trading-bot-lrqo.onrender.com",
)

# Immutable service-pair contract. Each WEB deployment is paired with exactly
# one BOT deployment; the shared wave authority selects the active pair. These
# URLs are independently overridable per Render environment without changing
# the service identity contract.
WAVE_BOT_SERVICE_IDS = {1: "BOT1", 2: "BOT2", 3: "BOT3"}
WAVE_BOT_DEFAULT_URLS = {
    1: DEFAULT_BOT_API_URLS[0],
    2: DEFAULT_BOT_API_URLS[1],
    3: DEFAULT_BOT_API_URLS[2],
}


def configured_wave_bot_pair(wave_id):
    """Return the configured BOT identity/URL for a wave, or fail closed."""
    if isinstance(wave_id, bool) or wave_id not in (1, 2, 3):
        raise ValueError("A valid wave ID is required")
    url = (os.environ.get(f"GS_BOT_API_URL_WAVE_{wave_id}") or
           WAVE_BOT_DEFAULT_URLS[wave_id]).strip().rstrip("/")
    from urllib.parse import urlsplit
    parsed = urlsplit(url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment or
            parsed.path not in ("", "/")):
        raise RuntimeError(f"GS_BOT_API_URL_WAVE_{wave_id} must be a valid HTTPS BOT base URL")
    return {"service_id": WAVE_BOT_SERVICE_IDS[wave_id], "base_url": url}


BOT_REQUEST_TIMEOUT_SECONDS = max(3, min(20, int(os.environ.get("BOT_REQUEST_TIMEOUT_SECONDS", "7"))))

DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
JWT_SECRET = os.environ.get("WEB_JWT_SECRET", "")

ACCESS_TTL = int(os.environ.get("ACCESS_TOKEN_TTL_SECONDS", "900"))
REFRESH_TTL = int(os.environ.get("REFRESH_TOKEN_TTL_SECONDS", "2592000"))
VERIFY_TTL = int(os.environ.get("EMAIL_CODE_TTL_SECONDS", "900"))


# WhatsApp Cloud API notification configuration. Notifications are deliberately
# asynchronous and never form part of the licence-activation success path.
WHATSAPP_ENABLED = os.environ.get("WHATSAPP_ENABLED", "false").strip().lower() in {
    "1", "true", "yes", "on"
}
WHATSAPP_ACCESS_TOKEN = os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip()
WHATSAPP_PHONE_NUMBER_ID = os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip()
WHATSAPP_TEMPLATE_NAME = os.environ.get(
    "WHATSAPP_TEMPLATE_NAME", "gold_scalper_licence_activated"
).strip()
WHATSAPP_TEMPLATE_LANGUAGE = os.environ.get(
    "WHATSAPP_TEMPLATE_LANGUAGE", "en_US"
).strip()
WHATSAPP_RECIPIENT = (
    os.environ.get("WHATSAPP_RECIPIENT")
    or os.environ.get("WHATSAPP_TO")
    or "256767088554"
).strip()
WHATSAPP_GRAPH_VERSION = os.environ.get(
    "WHATSAPP_GRAPH_VERSION", "v23.0"
).strip()
try:
    WHATSAPP_POLL_SECONDS = max(
        2, min(int(os.environ.get("WHATSAPP_POLL_SECONDS", "10")), 300)
    )
except (TypeError, ValueError):
    WHATSAPP_POLL_SECONDS = 10
try:
    WHATSAPP_MAX_ATTEMPTS = max(
        1, min(int(os.environ.get("WHATSAPP_MAX_ATTEMPTS", "8")), 20)
    )
except (TypeError, ValueError):
    WHATSAPP_MAX_ATTEMPTS = 8

_whatsapp_worker_started = False
_whatsapp_worker_lock = threading.Lock()
_wave_coordinator_worker_started = False
_wave_coordinator_worker_lock = threading.Lock()



class MetaApiProvisioningError(RuntimeError):
    """Sanitized MetaApi provisioning failure; never carries submitted secrets."""

    def __init__(self, status_code, code="METAAPI_REQUEST_FAILED", retry_after=None):
        super().__init__(code)
        self.status_code = int(status_code)
        self.code = str(code)[:80]
        self.retry_after = retry_after


def _metaapi_fernet():
    """Return the stable Render-managed encryption key or fail closed."""
    if not METAAPI_CREDENTIALS_FERNET_KEY:
        raise RuntimeError("METAAPI_CREDENTIALS_FERNET_KEY is not configured")
    try:
        return Fernet(METAAPI_CREDENTIALS_FERNET_KEY.encode("ascii"))
    except Exception as exc:
        raise RuntimeError("METAAPI_CREDENTIALS_FERNET_KEY is invalid") from exc


def _metaapi_encrypt(value):
    return _metaapi_fernet().encrypt(str(value).encode("utf-8")).decode("ascii")


def _metaapi_decrypt(value):
    try:
        return _metaapi_fernet().decrypt(str(value).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise RuntimeError("Stored MetaApi account credentials cannot be decrypted") from exc


def _metaapi_request(method, path, payload=None, transaction_id=None):
    """Call the official MetaApi provisioning REST API with the central token."""
    from urllib.parse import urlsplit

    token = METAAPI_MASTER_TOKEN
    parsed = urlsplit(METAAPI_PROVISIONING_URL)
    if (not token or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise RuntimeError("MetaApi central credentials or provisioning URL are not configured safely")

    body = None if payload is None else json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    headers = {
        "Accept": "application/json",
        "auth-token": token,
        "User-Agent": "GoldScalperAI-WEB/1",
    }
    if body is not None:
        headers["Content-Type"] = "application/json"
    if transaction_id:
        headers["transaction-id"] = str(transaction_id)

    request_obj = urllib.request.Request(
        METAAPI_PROVISIONING_URL + path,
        data=body,
        headers=headers,
        method=method.upper(),
    )
    try:
        with urllib.request.urlopen(request_obj, timeout=25) as response:
            raw = response.read(1024 * 1024)
            status = int(response.status)
            response_headers = response.headers
    except urllib.error.HTTPError as exc:
        raw = exc.read(256 * 1024)
        status = int(exc.code)
        response_headers = exc.headers
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MetaApiProvisioningError(503, "METAAPI_NETWORK_UNAVAILABLE", 30) from exc

    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}

    retry_after = None
    try:
        value = response_headers.get("Retry-After")
        if value:
            retry_after = int(value)
    except (TypeError, ValueError):
        retry_after = None

    if status >= 400:
        # Never relay MetaApi's raw message: error bodies can contain account
        # metadata and are not suitable for client-facing responses.
        details = data.get("details") if isinstance(data, dict) else None
        code = details.get("code") if isinstance(details, dict) else details
        code = str(code or f"HTTP_{status}").upper()
        code = re.sub(r"[^A-Z0-9_.-]", "_", code)[:70]
        raise MetaApiProvisioningError(status, code, retry_after)

    return status, data if isinstance(data, (dict, list)) else {}, retry_after


def _metaapi_terminal_request(path, refresh_terminal_state=True):
    """Read a MetaApi terminal snapshot through the official client REST API.

    This is deliberately read-only. Trade execution is implemented in a later
    proportion and must use the shared provider/ownership authority.
    """
    from urllib.parse import urlsplit

    parsed = urlsplit(METAAPI_CLIENT_API_URL)
    if (not METAAPI_MASTER_TOKEN or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise RuntimeError("MetaApi client API URL or central token is not configured safely")
    if not path.startswith("/users/current/accounts/") or ".." in path:
        raise ValueError("Invalid MetaApi terminal API path")
    separator = "&" if "?" in path else "?"
    url = METAAPI_CLIENT_API_URL + path
    if refresh_terminal_state:
        url += separator + "refreshTerminalState=true"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "auth-token": METAAPI_MASTER_TOKEN,
            "User-Agent": "GoldScalperAI-WEB/1",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            raw = response.read(2 * 1024 * 1024)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read(256 * 1024)
        status = int(exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise MetaApiProvisioningError(503, "METAAPI_TERMINAL_UNAVAILABLE", 30) from exc
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}
    if status >= 400:
        details = data.get("details") if isinstance(data, dict) else None
        code = details.get("code") if isinstance(details, dict) else details
        code = re.sub(r"[^A-Z0-9_.-]", "_", str(code or f"HTTP_{status}").upper())[:70]
        raise MetaApiProvisioningError(status, code, 30 if status == 429 else None)
    return data



    return data


def _metaapi_history_request(account_id, resource, start_time, end_time):
    """Read a bounded MetaApi history window. Read-only; never infers fills."""
    from urllib.parse import quote
    if resource not in ("history-deals", "history-orders"):
        raise ValueError("Unsupported MetaApi history resource")
    if not isinstance(start_time, (int, float)) or not isinstance(end_time, (int, float)):
        raise ValueError("Invalid history time range")
    if end_time <= start_time or end_time - start_time > 86400:
        raise ValueError("History window must be positive and at most 24 hours")
    from datetime import datetime, timezone
    start_iso = datetime.fromtimestamp(start_time, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    end_iso = datetime.fromtimestamp(end_time, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    path = ("/users/current/accounts/" + quote(str(account_id), safe="") + "/" + resource
            + "/time/" + quote(start_iso, safe="") + "/" + quote(end_iso, safe=""))
    data = _metaapi_terminal_request(path, False)
    if not isinstance(data, list) or len(data) > 5000 or any(not isinstance(x, dict) for x in data):
        raise MetaApiProvisioningError(502, "METAAPI_INVALID_HISTORY_RESPONSE")
    return data


def _sanitize_metaapi_records(records, kind):
    """Bound and strip broker records before cross-service handoff."""
    if not isinstance(records, list) or len(records) > 2000:
        raise ValueError("MetaApi %s list is invalid" % kind)
    forbidden = {"password", "passwd", "secret", "credential", "access_token", "worker_token", "token"}
    allowed = {
        "orders": {"id", "ticket", "symbol", "type", "state", "volume", "openPrice", "currentPrice", "stopLoss", "takeProfit", "time", "timeSetup", "timeExpiration", "comment", "magic", "currentVolume", "positionId"},
        "deals": {"id", "ticket", "orderId", "positionId", "symbol", "type", "entryType", "volume", "price", "profit", "commission", "swap", "time", "magic", "comment"},
        "history_orders": {"id", "ticket", "positionId", "symbol", "type", "state", "volume", "openPrice", "currentPrice", "stopLoss", "takeProfit", "time", "timeSetup", "timeDone", "timeExpiration", "comment", "magic"}}
    output=[]
    for record in records:
        if not isinstance(record, dict) or any(str(k).casefold() in forbidden for k in record):
            raise ValueError("MetaApi %s record contains invalid fields" % kind)
        clean={k:v for k,v in record.items() if k in allowed[kind] and isinstance(v,(str,int,float,bool,type(None)))}
        if not (clean.get("id") or clean.get("ticket")):
            raise ValueError("MetaApi %s record has no broker identity" % kind)
        for k,v in clean.items():
            if isinstance(v,float) and not math.isfinite(v):
                raise ValueError("MetaApi %s numeric field is invalid" % kind)
            if isinstance(v,str) and len(v)>256:
                raise ValueError("MetaApi %s text field is too long" % kind)
        output.append(clean)
    return output


def _classify_provider_handover_recovery(handover, control, wave, secret):
    """Classify durable handover state after a process/HTTP interruption.

    Read-only by design: this function never changes provider authority,
    handover rows, dispatch gates, or execution permissions.
    """
    if not all(isinstance(x, dict) for x in (handover, control, wave)):
        return {"state": "INCONSISTENT", "safe_action": "MANUAL_REVIEW",
                "execution_authorized": False, "reason": "RECOVERY_RECORD_MISSING"}
    source, target = str(handover.get("from_provider") or ""), str(handover.get("to_provider") or "")
    try:
        expected = int(handover.get("expected_revision"))
        wave_id, wave_epoch = int(handover.get("wave_id")), int(handover.get("wave_epoch"))
        current_revision = int(control.get("revision"))
        current_provider = str(control.get("selected_provider") or "")
        current_wave, current_epoch = int(wave.get("active_wave")), int(wave.get("epoch"))
    except (TypeError, ValueError, OverflowError):
        return {"state": "INCONSISTENT", "safe_action": "MANUAL_REVIEW",
                "execution_authorized": False, "reason": "RECOVERY_IDENTITY_INVALID"}
    if source not in EXECUTION_PROVIDERS or target not in EXECUTION_PROVIDERS or source == target or expected < 1:
        return {"state": "INCONSISTENT", "safe_action": "MANUAL_REVIEW",
                "execution_authorized": False, "reason": "HANDOVER_PROVIDER_IDENTITY_INVALID"}
    wave_matches = (str(wave.get("state") or "") == "ACTIVE" and current_wave == wave_id
                    and current_epoch == wave_epoch)
    state = str(handover.get("state") or "")
    if state == "COMPLETED":
        receipt = handover.get("commit_receipt_json")
        signature = str(handover.get("commit_receipt_signature") or "")
        if not isinstance(receipt, dict) or not signature or len(str(secret or "").encode("utf-8")) < 32:
            return {"state": "INCONSISTENT", "safe_action": "MANUAL_REVIEW",
                    "execution_authorized": False, "reason": "COMPLETED_RECEIPT_MISSING"}
        wire = json.dumps(receipt, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
        expected_sig = hmac.new(str(secret).encode("utf-8"),
            b"gold-scalper-provider-commit-receipt-v1\n" + wire, hashlib.sha256).hexdigest()
        receipt_identity = (str(receipt.get("handover_id") or ""), str(receipt.get("from_provider") or ""),
                            str(receipt.get("to_provider") or ""), receipt.get("previous_revision"),
                            receipt.get("wave_id"), receipt.get("wave_epoch"), receipt.get("provider_revision"))
        expected_identity = (str(handover.get("id") or ""), source, target, expected, wave_id,
                             wave_epoch, expected + 1)
        receipt_valid = (hmac.compare_digest(expected_sig, signature) and receipt_identity == expected_identity
                         and receipt.get("schema") == 1 and receipt.get("provider_changed") is True
                         and receipt.get("execution_authorized") is False
                         and receipt.get("old_provider_fenced_by_revision") is True
                         and handover.get("committed_revision") == expected + 1)
        authority_matches = current_provider == target and current_revision == expected + 1
        if not receipt_valid or not authority_matches:
            return {"state": "INCONSISTENT", "safe_action": "KEEP_EXECUTION_BLOCKED",
                    "execution_authorized": False, "reason": "COMMIT_RECEIPT_AND_CANONICAL_AUTHORITY_DISAGREE",
                    "receipt_signature_valid": bool(receipt_valid), "canonical_authority_matches": bool(authority_matches)}
        return {"state": "COMMITTED" if wave_matches else "COMMITTED_WAVE_CHANGED",
                "safe_action": "RUN_POST_COMMIT_VERIFICATION" if wave_matches else "RECONCILE_CURRENT_WAVE",
                "execution_authorized": False, "reason": "DURABLE_COMMIT_CONFIRMED",
                "receipt_signature_valid": True, "canonical_authority_matches": True,
                "wave_authority_matches": bool(wave_matches)}
    if state == "AWAITING_BOT_RECONCILIATION":
        source_authority_matches = current_provider == source and current_revision == expected
        if not source_authority_matches:
            return {"state": "INCONSISTENT", "safe_action": "KEEP_EXECUTION_BLOCKED",
                    "execution_authorized": False, "reason": "PENDING_HANDOVER_BUT_CANONICAL_AUTHORITY_MOVED"}
        if not wave_matches:
            return {"state": "STALE_PENDING", "safe_action": "OWNER_REVIEW_REQUIRED",
                    "execution_authorized": False, "reason": "WAVE_AUTHORITY_CHANGED"}
        ack_present = isinstance(handover.get("bot_ack_json"), dict) and bool(handover.get("bot_ack_signature"))
        readiness_present = isinstance(handover.get("destination_readiness_json"), dict) and bool(handover.get("destination_readiness_signature"))
        if not ack_present:
            next_action = "RETRY_BOT_QUIESCENCE_ACK"
        elif not readiness_present:
            next_action = "RETRY_DESTINATION_READINESS"
        else:
            next_action = "REVALIDATE_ATTESTATIONS_THEN_RETRY_COMMIT"
        return {"state": "PENDING_SAFE_TO_RESUME", "safe_action": next_action,
                "execution_authorized": False, "reason": "CANONICAL_SOURCE_AUTHORITY_UNCHANGED",
                "bot_ack_persisted": ack_present, "destination_readiness_persisted": readiness_present,
                "wave_authority_matches": True}
    return {"state": "NOT_COMMITTABLE", "safe_action": "OWNER_REVIEW_REQUIRED",
            "execution_authorized": False, "reason": "HANDOVER_STATE_REQUIRES_OWNER_REVIEW"}


def _provider_handover_connector_readiness(bot_ack):
    """Validate that the signed BOT acknowledgement actually covers connector readiness."""
    required = {
        "ACTIVE_WORKERS_AND_LEASES",
        "FRESH_COMPLETE_POSITION_PENDING_ORDER_DEAL_AND_HISTORY_SNAPSHOTS",
        "NO_UNRESOLVED_EXECUTION_INTENTS",
        "NO_UNRESOLVED_BROKER_ACTIONS",
        "NO_UNRESOLVED_CONNECTOR_COMMANDS",
        "SOURCE_PROVIDER_RUNTIME_DRAINED",
        "DESTINATION_CONNECTOR_HEALTHY_AND_SOURCE_VERIFIED",
    }
    if not isinstance(bot_ack, dict) or bot_ack.get("quiescent") is not True:
        return {"ready": False, "blockers": ["BOT_QUIESCENCE_ACK_MISSING"]}
    checks = bot_ack.get("checks")
    if not isinstance(checks, list) or not required.issubset(set(checks)):
        return {"ready": False, "blockers": ["CONNECTOR_READINESS_CHECKS_INCOMPLETE"]}
    checked = bot_ack.get("checked_accounts")
    if isinstance(checked, bool) or not isinstance(checked, int) or checked < 1:
        return {"ready": False, "blockers": ["NO_ACTIVE_CONNECTOR_ACCOUNTS_VERIFIED"]}
    if any(type(bot_ack.get(k)) is not int or bot_ack.get(k) != 0
           for k in ("unresolved_actions", "unresolved_intents", "unresolved_commands")):
        return {"ready": False, "blockers": ["CONNECTOR_OUTSTANDING_ACTIONS_UNRESOLVED"]}
    source_runtime = bot_ack.get("source_runtime")
    if (not isinstance(source_runtime, dict)
            or source_runtime.get("provider") not in ("connector", "metaapi")
            or source_runtime.get("inflight_broker_sends") != 0
            or source_runtime.get("unresolved_work") != 0
            or source_runtime.get("execution_fenced") is not True
            or source_runtime.get("drain_method") != ("PROCESS_LOCK_AND_DURABLE_REVISION_FENCE" if source_runtime.get("provider") == "metaapi" else "ZERO_UNRESOLVED_BROKER_WORK_AND_FRESH_CONNECTOR_LEASE_EVIDENCE")):
        return {"ready": False, "blockers": ["SOURCE_PROVIDER_RUNTIME_DRAIN_NOT_CONFIRMED"]}
    return {"ready": True, "blockers": [], "checked_accounts": checked,
            "checks": sorted(required), "source": "SIGNED_PAIRED_BOT_ACK"}


def _provider_handover_metaapi_identity_matches(remote, account_information, login, server):
    """Require exact customer broker identity in both MetaApi account and terminal data."""
    if not isinstance(remote, dict) or not isinstance(account_information, dict):
        return False
    expected_login, expected_server = str(login or "").strip(), str(server or "").strip()
    remote_login = str(remote.get("login") or "").strip()
    remote_server = str(remote.get("server") or remote.get("brokerServer") or "").strip()
    terminal_login = str(account_information.get("login") or "").strip()
    terminal_server = str(account_information.get("server") or account_information.get("brokerServer") or "").strip()
    return bool(expected_login and expected_server and remote_login == expected_login
                and remote_server.casefold() == expected_server.casefold()
                and terminal_login == expected_login
                and terminal_server.casefold() == expected_server.casefold())


def _request_bot_provider_handover_ack(handover, authority):
    """Ask the exact active-wave BOT to attest global broker quiescence.

    The WEB request is HMAC-authenticated; the returned acknowledgement is
    independently HMAC-verified before it is persisted. This does not switch
    the selected provider.
    """
    path = "/api/v1/web/provider-handover/acknowledge"
    if not isinstance(handover, dict) or not isinstance(authority, dict):
        return {"ok": False, "blockers": ["HANDOVER_REQUEST_INVALID"]}
    wave_id, epoch = authority.get("active_wave"), authority.get("epoch")
    if (type(wave_id) is not int or wave_id not in (1, 2, 3)
            or type(epoch) is not int or epoch < 0
            or authority.get("state") != "ACTIVE"):
        return {"ok": False, "blockers": ["WAVE_AUTHORITY_INVALID"]}
    secret = os.environ.get("WEB_SHARED_SECRET", "")
    if len(secret.encode("utf-8")) < 32:
        return {"ok": False, "blockers": ["WEB_SHARED_SECRET_NOT_CONFIGURED"]}
    try:
        pair = configured_wave_bot_pair(wave_id)
        body_obj = {
            "handover_id": str(handover["id"]),
            "from_provider": str(handover["from_provider"]),
            "to_provider": str(handover["to_provider"]),
            "expected_revision": int(handover["expected_revision"]),
            "wave_id": wave_id,
            "wave_epoch": epoch,
        }
        body = json.dumps(body_obj, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
        ts, actor, role = str(time.time()), "provider-handover", "admin"
        canon = "\n".join([ts, "POST", path, actor, role, hashlib.sha256(body).hexdigest(), str(wave_id), str(epoch)])
        signature = hmac.new(secret.encode("utf-8"), canon.encode("utf-8"), hashlib.sha256).hexdigest()
        req = urllib.request.Request(pair["base_url"].rstrip("/") + path, data=body, method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json",
            "X-Web-Timestamp": ts, "X-Web-Actor": actor, "X-Web-Role": role,
            "X-Web-Signature": signature, "X-GS-Wave-ID": str(wave_id),
            "X-GS-Wave-Epoch": str(epoch), "User-Agent": "GoldScalperAI-WEB/1"})
        with urllib.request.urlopen(req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
            if int(response.status) != 200:
                return {"ok": False, "blockers": ["BOT_ACK_HTTP_STATUS"]}
            result = json.loads(response.read(65537).decode("utf-8"))
        if not isinstance(result, dict) or result.get("ok") is not True or not isinstance(result.get("ack"), dict):
            return {"ok": False, "blockers": result.get("blockers", ["BOT_ACK_INVALID"])
                    if isinstance(result, dict) else ["BOT_ACK_INVALID"]}
        ack = result["ack"]
        ack_wire = json.dumps(ack, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
        expected_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-handover-ack-v1\n" + ack_wire,
                                hashlib.sha256).hexdigest()
        supplied_sig = str(result.get("ack_signature") or "")
        if not hmac.compare_digest(expected_sig, supplied_sig):
            return {"ok": False, "blockers": ["BOT_ACK_SIGNATURE_INVALID"]}
        expected = (str(handover["id"]), str(handover["from_provider"]), str(handover["to_provider"]),
                    int(handover["expected_revision"]), wave_id, epoch)
        actual = (str(ack.get("handover_id") or ""), str(ack.get("from_provider") or ""),
                  str(ack.get("to_provider") or ""), ack.get("provider_revision"),
                  ack.get("wave_id"), ack.get("wave_epoch"))
        issued_at = ack.get("issued_at")
        if (actual != expected or ack.get("quiescent") is not True
                or ack.get("schema") != 1
                or ack.get("provider_changed") is not False
                or ack.get("execution_authorized") is not False
                or any(ack.get(k) != 0 for k in ("unresolved_actions", "unresolved_intents", "unresolved_commands"))
                or isinstance(issued_at, bool) or not isinstance(issued_at, (int, float))
                or not math.isfinite(float(issued_at)) or abs(time.time() - float(issued_at)) > 60):
            return {"ok": False, "blockers": ["BOT_ACK_IDENTITY_QUIESCENCE_OR_FRESHNESS_MISMATCH"]}
        latest = read_wave_authority()
        if (latest.get("state") != "ACTIVE"
                or latest.get("active_wave") != wave_id
                or latest.get("epoch") != epoch
                or latest.get("selected_provider") != str(handover["from_provider"])
                or latest.get("provider_revision") != int(handover["expected_revision"])):
            return {"ok": False, "blockers": ["SHARED_AUTHORITY_CHANGED_DURING_HANDOVER_ACK"]}
        return {"ok": True, "ack": ack, "signature": supplied_sig}
    except urllib.error.HTTPError as exc:
        return {"ok": False, "blockers": ["BOT_ACK_HTTP_%d" % int(exc.code)]}
    except Exception:
        return {"ok": False, "blockers": ["BOT_ACK_UNAVAILABLE"]}


def _push_metaapi_positions_to_bot(user_id, account_row, positions, observed_at, authority, orders=None, deals=None, history_orders=None):
    """Send a complete, signed MetaApi position observation to the paired BOT.

    The BOT independently resolves the customer/login/server tuple and current
    lease. No BOT account ID, worker ID, or lease ID is accepted from WEB.
    """
    from urllib.parse import urlsplit
    if not isinstance(authority, dict) or authority.get("state") != "ACTIVE" or authority.get("selected_provider") != "metaapi":
        return {"status": "not_sent", "reason": "METAAPI_NOT_AUTHORITATIVE"}
    wave_id = int(authority.get("active_wave") or 0)
    epoch = int(authority.get("epoch") or -1)
    if wave_id not in (1, 2, 3) or epoch < 0:
        return {"status": "not_sent", "reason": "WAVE_AUTHORITY_INVALID"}
    pair = configured_wave_bot_pair(wave_id)
    base = pair["base_url"].rstrip("/")
    path = "/api/v1/web/metaapi/positions"
    secret = os.environ.get("WEB_SHARED_SECRET", "")
    if len(secret) < 32:
        return {"status": "not_sent", "reason": "WEB_SHARED_SECRET_NOT_CONFIGURED"}
    normalized = []
    for raw in positions:
        if not isinstance(raw, dict):
            raise ValueError("MetaApi position record is invalid")
        side_raw = str(raw.get("type") or raw.get("side") or "").upper()
        if "BUY" in side_raw or side_raw in ("0", "POSITION_TYPE_BUY"):
            side = "BUY"
        elif "SELL" in side_raw or side_raw in ("1", "POSITION_TYPE_SELL"):
            side = "SELL"
        else:
            raise ValueError("MetaApi position side is not recognized")
        ticket = str(raw.get("id") or raw.get("ticket") or raw.get("positionId") or "").strip()
        symbol = str(raw.get("symbol") or "").strip()
        identifier = str(raw.get("identifier") or raw.get("id") or raw.get("positionId") or ticket).strip()
        try:
            magic = int(raw.get("magic", 0) or 0)
            volume = float(raw.get("volume", 0) or 0)
            price_open = float(raw.get("openPrice", raw.get("price_open", 0)) or 0)
            price_current = float(raw.get("currentPrice", raw.get("price_current", 0)) or 0)
            sl = float(raw.get("stopLoss", raw.get("sl", 0)) or 0)
            tp = float(raw.get("takeProfit", raw.get("tp", 0)) or 0)
            profit = float(raw.get("profit", 0) or 0)
            swap = float(raw.get("swap", 0) or 0)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("MetaApi position numeric field is invalid")
        values = (volume, price_open, price_current, sl, tp, profit, swap)
        if (not ticket or not symbol or not identifier or len(ticket) > 40 or len(symbol) > 32
                or len(identifier) > 40 or any(not math.isfinite(x) for x in values) or volume <= 0):
            raise ValueError("MetaApi position identity or numeric fields are invalid")
        normalized.append({"ticket": ticket, "identifier": identifier, "symbol": symbol,
                           "side": side, "magic": magic, "volume": volume,
                           "price_open": price_open, "price_current": price_current,
                           "sl": sl, "tp": tp, "profit": profit, "swap": swap})
    body_obj = {"user_id": str(user_id), "mt5_login": str(account_row["mt5_login"]),
                "broker_server": str(account_row["broker_server"]),
                "metaapi_account_id": str(account_row["metaapi_account_id"]),
                "observed_at": float(observed_at), "positions": normalized,
                "orders": _sanitize_metaapi_records(orders or [], "orders"),
                "deals": _sanitize_metaapi_records(deals or [], "deals"),
                "history_orders": _sanitize_metaapi_records(history_orders or [], "history_orders")}
    body = json.dumps(body_obj, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ts = str(time.time())
    actor, role = str(user_id), "customer"
    canon = "\n".join([ts, "POST", path, actor, role, hashlib.sha256(body).hexdigest(), str(wave_id), str(epoch)])
    signature = hmac.new(secret.encode("utf-8"), canon.encode("utf-8"), hashlib.sha256).hexdigest()
    req = urllib.request.Request(base + path, data=body, method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json",
        "X-Web-Timestamp": ts, "X-Web-Actor": actor, "X-Web-Role": role,
        "X-Web-Signature": signature, "X-GS-Wave-ID": str(wave_id),
        "X-GS-Wave-Epoch": str(epoch), "User-Agent": "GoldScalperAI-WEB/1"})
    try:
        with urllib.request.urlopen(req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
            data = json.loads(response.read(256 * 1024).decode("utf-8"))
            if int(response.status) >= 300 or not isinstance(data, dict) or data.get("accepted") is not True:
                return {"status": "rejected", "reason": "BOT_REJECTED_SNAPSHOT"}
            return {"status": "accepted", "bot_account_ref": data.get("account_ref"),
                    "sequence": data.get("sequence"), "observed_at": float(observed_at)}
    except urllib.error.HTTPError as exc:
        return {"status": "rejected", "reason": "BOT_HTTP_%d" % int(exc.code)}
    except (urllib.error.URLError, TimeoutError, OSError, ValueError, json.JSONDecodeError):
        return {"status": "unknown", "reason": "BOT_SNAPSHOT_DELIVERY_UNCERTAIN"}


def _reconcile_metaapi_trade_observation(con, account_row, positions, orders, observed_at):
    """Persist conservative broker evidence for previously journaled trades.

    Exact orderId/positionId equality is required. The helper deliberately does
    not infer a fill from symbol, side, volume, magic, or a generic comment.
    """
    account_id = str(account_row.get("id") or "")
    user_id = str(account_row.get("user_id") or "")
    if not account_id or not user_id or not isinstance(positions, list) or not isinstance(orders, list):
        return {"observed": 0, "unresolved": 0, "ambiguous": 0}
    safe_positions = []
    safe_orders = []
    for item in positions[:2000]:
        if isinstance(item, dict):
            ref = item.get("id", item.get("positionId", item.get("ticket")))
            if ref is not None:
                safe_positions.append(str(ref)[:64])
    for item in orders[:2000]:
        if isinstance(item, dict):
            ref = item.get("id", item.get("orderId", item.get("ticket")))
            if ref is not None:
                safe_orders.append(str(ref)[:64])
    pos_set, order_set = set(safe_positions), set(safe_orders)
    digest_payload = {"positions": sorted(pos_set), "orders": sorted(order_set),
                      "observed_at": int(float(observed_at))}
    observation_sha = hashlib.sha256(json.dumps(digest_payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    rows = con.execute(
        """SELECT id,response_json,status FROM metaapi_trade_requests
             WHERE account_id=%s AND user_id=%s AND status IN ('CONFIRMED','UNKNOWN','SUBMITTING')
             ORDER BY created_at DESC LIMIT 500""", (account_id, user_id)
    ).fetchall()
    counts = {"observed": 0, "unresolved": 0, "ambiguous": 0}
    for row in rows:
        response = row.get("response_json") or {}
        if isinstance(response, str):
            try: response = json.loads(response)
            except Exception: response = {}
        response = response if isinstance(response, dict) else {}
        order_id = str(response.get("order_id") or "")
        position_id = str(response.get("position_id") or "")
        order_match = bool(order_id and order_id in order_set)
        position_match = bool(position_id and position_id in pos_set)
        # If both references are present, they must both be observed. A single
        # match is insufficient to declare a completed position lifecycle.
        refs_present = bool(order_id or position_id)
        if refs_present and ((not order_id or order_match) and (not position_id or position_match)):
            status = "BROKER_REFERENCE_OBSERVED"
            counts["observed"] += 1
        elif refs_present and (order_match or position_match):
            status = "AMBIGUOUS"
            counts["ambiguous"] += 1
        else:
            status = "NOT_YET_OBSERVED"
            counts["unresolved"] += 1
        evidence = {"order_reference_present": bool(order_id), "position_reference_present": bool(position_id),
                    "order_reference_observed": order_match, "position_reference_observed": position_match,
                    "snapshot_complete": True, "status_is_not_fill_confirmation": True}
        con.execute(
            """INSERT INTO metaapi_trade_reconciliations
               (id,trade_id,account_id,user_id,observation_sha256,observation_at,
                reconciliation_status,matched_order_id,matched_position_id,evidence_json,created_at)
               VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
               ON CONFLICT(trade_id,observation_sha256) DO NOTHING""",
            (secrets.token_hex(16), row["id"], account_id, user_id, observation_sha,
             float(observed_at), status, order_id if order_match else None,
             position_id if position_match else None,
             json.dumps(evidence, separators=(",", ":")), time.time()),
        )
    return counts


class MetaApiTradeOutcomeUnknown(RuntimeError):
    """The request may have reached MetaApi; callers must reconcile, never replay."""


def _metaapi_trade_request(metaapi_account_id, payload):
    """Submit exactly one MetaApi trade REST request; never retry an ambiguous outcome."""
    from urllib.parse import quote, urlsplit
    parsed = urlsplit(METAAPI_CLIENT_API_URL)
    if (not METAAPI_MASTER_TOKEN or parsed.scheme != "https" or not parsed.hostname
            or parsed.username or parsed.password or parsed.query or parsed.fragment
            or parsed.path not in ("", "/")):
        raise RuntimeError("MetaApi client API or central token is not configured safely")
    account_id = str(metaapi_account_id or "").strip()
    if not account_id or len(account_id) > 128 or not re.fullmatch(r"[A-Za-z0-9._:-]+", account_id):
        raise ValueError("Invalid MetaApi account identity")
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")
    req = urllib.request.Request(
        METAAPI_CLIENT_API_URL + "/users/current/accounts/" + quote(account_id, safe="") + "/trade",
        data=body,
        headers={"Accept": "application/json", "Content-Type": "application/json",
                 "auth-token": METAAPI_MASTER_TOKEN, "User-Agent": "GoldScalperAI-WEB/1"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            raw = response.read(256 * 1024)
            status = int(response.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read(64 * 1024)
        status = int(exc.code)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        # A timeout does not prove that the broker rejected the trade.
        raise MetaApiTradeOutcomeUnknown("METAAPI_TRADE_OUTCOME_UNKNOWN") from exc
    try:
        data = json.loads(raw.decode("utf-8")) if raw else {}
    except (UnicodeDecodeError, json.JSONDecodeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if status >= 500 or status == 429:
        raise MetaApiTradeOutcomeUnknown("METAAPI_TRADE_OUTCOME_UNKNOWN")
    if status >= 400:
        details = data.get("details") if isinstance(data.get("details"), dict) else {}
        code = str(details.get("code") or "METAAPI_TRADE_REJECTED").upper()
        code = re.sub(r"[^A-Z0-9_.-]", "_", code)[:70]
        raise MetaApiProvisioningError(status, code)
    string_code = str(data.get("stringCode") or "").upper()
    numeric_code = data.get("numericCode")
    accepted = string_code in {"TRADE_RETCODE_DONE", "TRADE_RETCODE_PLACED", "TRADE_RETCODE_DONE_PARTIAL"}
    # Keep only stable, non-sensitive broker result fields.
    safe = {
        "numeric_code": numeric_code if isinstance(numeric_code, (int, float)) else None,
        "string_code": re.sub(r"[^A-Z0-9_]", "_", string_code)[:80],
        "order_id": str(data.get("orderId"))[:64] if data.get("orderId") is not None else None,
        "position_id": str(data.get("positionId"))[:64] if data.get("positionId") is not None else None,
        "accepted": bool(accepted),
    }
    return status, safe


def _metaapi_trade_payload(action_type, source, idempotency_key):
    """Translate BOT's canonical action envelope to MetaApi's documented trade model."""
    if not isinstance(source, dict):
        raise ValueError("Trade payload must be an object")
    action = str(action_type or "").upper()
    symbol = source.get("symbol")
    if symbol is not None and (not isinstance(symbol, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", symbol)):
        raise ValueError("Invalid trade symbol")
    payload = {}
    if action == "OPEN":
        side = str(source.get("side") or "").upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("OPEN requires BUY or SELL")
        payload = {"actionType": "ORDER_TYPE_" + side, "symbol": symbol,
                   "volume": _metaapi_finite_positive(source.get("volume"), "volume")}
        for source_key, target_key in (("sl", "stopLoss"), ("tp", "takeProfit")):
            value = _metaapi_finite_nonnegative(source.get(source_key, 0), source_key)
            if value > 0:
                payload[target_key] = value
    elif action == "MODIFY":
        ticket = str(source.get("ticket") or "")
        if not ticket.isdigit(): raise ValueError("MODIFY requires a numeric position ticket")
        payload = {"actionType": "POSITION_MODIFY", "positionId": ticket}
        for source_key, target_key in (("sl", "stopLoss"), ("tp", "takeProfit")):
            value = _metaapi_finite_nonnegative(source.get(source_key, 0), source_key)
            payload[target_key] = value
    elif action == "CLOSE":
        ticket = str(source.get("ticket") or "")
        if not ticket.isdigit(): raise ValueError("CLOSE requires a numeric position ticket")
        payload = {"actionType": "POSITION_CLOSE_ID", "positionId": ticket}
    elif action == "PARTIAL_CLOSE":
        ticket = str(source.get("ticket") or "")
        if not ticket.isdigit(): raise ValueError("PARTIAL_CLOSE requires a numeric position ticket")
        payload = {"actionType": "POSITION_PARTIAL", "positionId": ticket,
                   "volume": _metaapi_finite_positive(source.get("volume"), "volume")}
    else:
        # CLOSE_ALL and pending-order actions need separate, broker-reconciled
        # semantics and are deliberately not guessed or emulated in this stage.
        raise ValueError("This action type is not enabled in the Proportion 5 adapter")
    payload["clientId"] = "GS" + hashlib.sha256(str(idempotency_key).encode("utf-8")).hexdigest()[:24]
    payload["comment"] = "GoldScalperAI"
    try:
        magic = int(os.environ.get("METAAPI_MAGIC", "731001"))
        if 0 <= magic <= 2147483647: payload["magic"] = magic
    except (TypeError, ValueError):
        pass
    return payload


def _metaapi_finite_positive(value, field):
    try: number = float(value)
    except (TypeError, ValueError, OverflowError) as exc: raise ValueError("Invalid " + field) from exc
    if not (number > 0 and number < float("inf")): raise ValueError("Invalid " + field)
    return number


def _metaapi_finite_nonnegative(value, field):
    try: number = float(value)
    except (TypeError, ValueError, OverflowError) as exc: raise ValueError("Invalid " + field) from exc
    if not (number >= 0 and number < float("inf")): raise ValueError("Invalid " + field)
    return number


def b64u(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def unb64u(value: str) -> bytes:
    return base64.urlsafe_b64decode(
        value + "=" * (-len(value) % 4)
    )


@contextmanager
def db():
    """Open a PostgreSQL connection and manage its transaction."""
    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL is missing. Configure the WEB Neon PostgreSQL connection."
        )

    with psycopg.connect(
        DATABASE_URL,
        sslmode="require",
        connect_timeout=10,
        row_factory=dict_row,
    ) as conn:
        yield conn


def init_db():
    """Create the WEB authentication tables in PostgreSQL."""
    with db() as con:
        con.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'customer',
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                email_verified BOOLEAN NOT NULL DEFAULT FALSE,
                verify_hash TEXT,
                verify_expires DOUBLE PRECISION,
                token_version INTEGER NOT NULL DEFAULT 0,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)

        # Additive migration: existing WEB users remain valid and default to
        # receiving activation notices until an administrator disables eligibility.
        # Central provider registry. One platform-owned MetaApi token is held
        # only in Render environment configuration; per-client MetaApi account
        # IDs are mapped separately and never store or duplicate that token.
        con.execute("""
            CREATE TABLE IF NOT EXISTS execution_provider_control (
                singleton_id SMALLINT PRIMARY KEY CHECK (singleton_id = 1),
                selected_provider TEXT NOT NULL DEFAULT 'connector'
                    CHECK (selected_provider IN ('connector', 'metaapi')),
                revision BIGINT NOT NULL DEFAULT 1,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("""
            INSERT INTO execution_provider_control
                (singleton_id, selected_provider, revision, updated_at)
            VALUES (1, 'connector', 1, %s)
            ON CONFLICT (singleton_id) DO NOTHING
        """, (time.time(),))
        # Proportion 12: durable two-phase provider handover requests. A request
        # is not provider authority: it remains pending until the paired BOT has
        # reconciled the old broker and explicitly acknowledges quiescence.
        con.execute("""
            CREATE TABLE IF NOT EXISTS execution_provider_handover (
                id TEXT PRIMARY KEY,
                from_provider TEXT NOT NULL CHECK (from_provider IN ('connector','metaapi')),
                to_provider TEXT NOT NULL CHECK (to_provider IN ('connector','metaapi')),
                expected_revision BIGINT NOT NULL CHECK (expected_revision >= 1),
                wave_id SMALLINT NOT NULL CHECK (wave_id IN (1,2,3)),
                wave_epoch BIGINT NOT NULL CHECK (wave_epoch >= 0),
                state TEXT NOT NULL CHECK (state IN ('AWAITING_BOT_RECONCILIATION','CANCELLED','SUPERSEDED','COMPLETED')),
                blocker_codes JSONB NOT NULL DEFAULT '[]'::jsonb,
                bot_ack_json JSONB,
                bot_ack_signature TEXT,
                bot_ack_at DOUBLE PRECISION,
                requested_by TEXT NOT NULL,
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS execution_provider_handover_one_pending
            ON execution_provider_handover ((1))
            WHERE state = 'AWAITING_BOT_RECONCILIATION'
        """)
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS bot_ack_json JSONB")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS bot_ack_signature TEXT")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS bot_ack_at DOUBLE PRECISION")
        # Proportion 15: destination readiness is a separate durable attestation.
        # It never mutates selected_provider or the shared execution authority.
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS destination_readiness_json JSONB")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS destination_readiness_signature TEXT")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS destination_readiness_at DOUBLE PRECISION")
        # Proportion 16: durable atomic provider-authority commit receipt. The
        # provider row, wave row, and handover row are locked in one transaction;
        # an uncertain HTTP response can be safely resolved by reading this receipt.
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS committed_revision BIGINT")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS committed_at DOUBLE PRECISION")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS committed_by TEXT")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS commit_receipt_json JSONB")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS commit_receipt_signature TEXT")
        con.execute("""
            CREATE TABLE IF NOT EXISTS execution_provider_accounts (
                id TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                mt5_login TEXT NOT NULL,
                broker_server TEXT NOT NULL,
                metaapi_account_id TEXT UNIQUE,
                provisioning_state TEXT NOT NULL DEFAULT 'NOT_PROVISIONED'
                    CHECK (provisioning_state IN ('NOT_PROVISIONED','PENDING','DEPLOYING','DEPLOYED','FAILED','UNDEPLOYED')),
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL,
                UNIQUE (user_id, mt5_login, broker_server)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_execution_provider_accounts_user ON execution_provider_accounts(user_id)")
        # Proportion 3: durable MetaApi provisioning lifecycle. Broker passwords
        # are encrypted with a stable Render Fernet key; the master API token is
        # never copied into customer rows or returned to browsers.
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_platform TEXT NOT NULL DEFAULT 'mt5'")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_password_enc TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_transaction_id TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_next_poll_at DOUBLE PRECISION")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_last_error TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_last_checked_at DOUBLE PRECISION")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_state TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_connection_status TEXT")
        # Proportion 4: cached, owner-isolated terminal snapshot and health state.
        # Snapshots are read-only observations; they never authorize trading.
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_health_status TEXT NOT NULL DEFAULT 'UNKNOWN'")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_health_error TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_terminal_sync_status TEXT NOT NULL DEFAULT 'NOT_SYNCED'")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_terminal_snapshot_at DOUBLE PRECISION")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_account_information JSONB NOT NULL DEFAULT '{}'::jsonb")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_positions JSONB NOT NULL DEFAULT '[]'::jsonb")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS metaapi_orders JSONB NOT NULL DEFAULT '[]'::jsonb")
        con.execute("""
            CREATE TABLE IF NOT EXISTS execution_provider_account_events (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL REFERENCES execution_provider_accounts(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                event_type TEXT NOT NULL,
                details JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_execution_provider_account_events_user ON execution_provider_account_events(user_id, created_at DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_execution_provider_accounts_provisioning ON execution_provider_accounts(provisioning_state, metaapi_next_poll_at)")
        # Proportion 5: one-shot MetaApi execution journal. A request that may
        # have reached MetaApi is never automatically resent after timeout/restart.
        con.execute("""
            CREATE TABLE IF NOT EXISTS metaapi_trade_requests (
                id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL REFERENCES execution_provider_accounts(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                idempotency_key TEXT NOT NULL,
                payload_sha256 TEXT NOT NULL,
                action_type TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('SUBMITTING','CONFIRMED','REJECTED','UNKNOWN')),
                request_json JSONB NOT NULL,
                response_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                error_code TEXT,
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL,
                UNIQUE(account_id, idempotency_key)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_metaapi_trade_requests_user ON metaapi_trade_requests(user_id, created_at DESC)")
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_metaapi_trade_one_unresolved_per_account ON metaapi_trade_requests(account_id) WHERE status IN ('SUBMITTING','UNKNOWN')")
        # Proportion 7: append-only broker observation/reconciliation evidence.
        # A trade is linked only by an exact broker order/position reference
        # returned by MetaApi; symbol/side/volume similarity is never sufficient.
        con.execute("""
            CREATE TABLE IF NOT EXISTS metaapi_trade_reconciliations (
                id TEXT PRIMARY KEY,
                trade_id TEXT NOT NULL REFERENCES metaapi_trade_requests(id) ON DELETE CASCADE,
                account_id TEXT NOT NULL REFERENCES execution_provider_accounts(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                observation_sha256 TEXT NOT NULL,
                observation_at DOUBLE PRECISION NOT NULL,
                reconciliation_status TEXT NOT NULL CHECK (reconciliation_status IN
                    ('BROKER_REFERENCE_OBSERVED','NOT_YET_OBSERVED','AMBIGUOUS')),
                matched_order_id TEXT,
                matched_position_id TEXT,
                evidence_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at DOUBLE PRECISION NOT NULL,
                UNIQUE(trade_id, observation_sha256)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_metaapi_trade_recon_account ON metaapi_trade_reconciliations(account_id, observation_at DESC)")
        # Proportion 9: idempotent, bounded broker history evidence.
        con.execute("""
            CREATE TABLE IF NOT EXISTS metaapi_broker_history_observations (
                id TEXT PRIMARY KEY, account_id TEXT NOT NULL REFERENCES execution_provider_accounts(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                resource_type TEXT NOT NULL CHECK(resource_type IN ('DEAL','HISTORY_ORDER','PENDING_ORDER')),
                broker_reference TEXT NOT NULL, observed_at DOUBLE PRECISION NOT NULL,
                record_sha256 TEXT NOT NULL, record_json JSONB NOT NULL, created_at DOUBLE PRECISION NOT NULL,
                UNIQUE(account_id,resource_type,broker_reference,record_sha256)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_metaapi_history_account_time ON metaapi_broker_history_observations(account_id,resource_type,observed_at DESC)")
        # Proportion 2: a broker account identity may belong to only one WEB
        # customer. Legacy duplicate claims are retained but quarantined rather
        # than silently assigning an account to an arbitrary customer.
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS ownership_state TEXT NOT NULL DEFAULT 'OWNED'")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS ownership_conflict_reason TEXT")
        con.execute("ALTER TABLE execution_provider_accounts ADD COLUMN IF NOT EXISTS ownership_verified_at DOUBLE PRECISION")
        con.execute("""
            DO $$ BEGIN
                IF NOT EXISTS (
                    SELECT 1 FROM pg_constraint
                     WHERE conname='ck_execution_provider_accounts_ownership_state'
                       AND conrelid='execution_provider_accounts'::regclass
                ) THEN
                    ALTER TABLE execution_provider_accounts
                    ADD CONSTRAINT ck_execution_provider_accounts_ownership_state
                    CHECK (ownership_state IN ('OWNED','CONFLICT','RELEASED'));
                END IF;
            END $$
        """)
        con.execute("""
            UPDATE execution_provider_accounts AS target
               SET ownership_state='CONFLICT',
                   ownership_conflict_reason='DUPLICATE_BROKER_ACCOUNT_IDENTITY',
                   ownership_verified_at=%s
             WHERE EXISTS (
                 SELECT 1 FROM execution_provider_accounts AS other
                  WHERE LOWER(BTRIM(other.mt5_login))=LOWER(BTRIM(target.mt5_login))
                    AND LOWER(BTRIM(other.broker_server))=LOWER(BTRIM(target.broker_server))
                    AND other.id<>target.id
             )
        """, (time.time(),))
        con.execute("""
            CREATE OR REPLACE FUNCTION gs_guard_execution_provider_account_owner()
            RETURNS TRIGGER AS $$
            BEGIN
                IF TG_OP='INSERT' THEN
                    IF EXISTS (
                        SELECT 1 FROM execution_provider_accounts e
                         WHERE LOWER(BTRIM(e.mt5_login))=LOWER(BTRIM(NEW.mt5_login))
                           AND LOWER(BTRIM(e.broker_server))=LOWER(BTRIM(NEW.broker_server))
                           AND e.ownership_state <> 'RELEASED'
                    ) THEN
                        RAISE EXCEPTION 'MT5 broker account is already claimed by another platform customer';
                    END IF;
                ELSE
                    IF (NEW.user_id, LOWER(BTRIM(NEW.mt5_login)), LOWER(BTRIM(NEW.broker_server)))
                       IS DISTINCT FROM
                       (OLD.user_id, LOWER(BTRIM(OLD.mt5_login)), LOWER(BTRIM(OLD.broker_server)))
                       AND OLD.metaapi_account_id IS NOT NULL THEN
                        RAISE EXCEPTION 'A provisioned MetaApi account ownership identity is immutable';
                    END IF;
                    IF NEW.ownership_state='OWNED' AND EXISTS (
                        SELECT 1 FROM execution_provider_accounts e
                         WHERE e.id<>OLD.id
                           AND LOWER(BTRIM(e.mt5_login))=LOWER(BTRIM(NEW.mt5_login))
                           AND LOWER(BTRIM(e.broker_server))=LOWER(BTRIM(NEW.broker_server))
                           AND e.ownership_state <> 'RELEASED'
                    ) THEN
                        RAISE EXCEPTION 'MT5 broker account ownership conflict must be resolved before claiming';
                    END IF;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql
        """)
        con.execute("DROP TRIGGER IF EXISTS trg_gs_guard_execution_provider_account_owner ON execution_provider_accounts")
        con.execute("""
            CREATE TRIGGER trg_gs_guard_execution_provider_account_owner
            BEFORE INSERT OR UPDATE ON execution_provider_accounts
            FOR EACH ROW EXECUTE FUNCTION gs_guard_execution_provider_account_owner()
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_execution_provider_accounts_ownership ON execution_provider_accounts(ownership_state, updated_at DESC)")
        con.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS ux_execution_provider_account_identity_owned
                ON execution_provider_accounts(LOWER(BTRIM(mt5_login)), LOWER(BTRIM(broker_server)))
             WHERE ownership_state='OWNED'
        """)

        con.execute("""
            ALTER TABLE users
            ADD COLUMN IF NOT EXISTS notification_eligible BOOLEAN NOT NULL DEFAULT TRUE
        """)
        # Owner-only authenticator MFA. Secrets are encrypted at rest; recovery
        # codes are stored only as SHA-256 hashes and are single-use.
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_enabled BOOLEAN NOT NULL DEFAULT FALSE")
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_secret_enc TEXT")
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_pending_secret_enc TEXT")
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_last_counter BIGINT NOT NULL DEFAULT -1")
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_enabled_at DOUBLE PRECISION")
        con.execute("""
            CREATE TABLE IF NOT EXISTS owner_mfa_recovery_codes (
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                code_hash TEXT NOT NULL,
                created_at DOUBLE PRECISION NOT NULL,
                used_at DOUBLE PRECISION,
                PRIMARY KEY (user_id, code_hash)
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_owner_mfa_recovery_user ON owner_mfa_recovery_codes(user_id, used_at)")

        con.execute("""
            CREATE TABLE IF NOT EXISTS whatsapp_notification_outbox (
                id BIGSERIAL PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                activation_id TEXT NOT NULL,
                recipient TEXT NOT NULL,
                email TEXT NOT NULL DEFAULT '',
                licence_code TEXT,
                template_name TEXT NOT NULL,
                template_language TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'sending', 'sent', 'failed', 'skipped')),
                attempts INTEGER NOT NULL DEFAULT 0,
                next_attempt_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                locked_at DOUBLE PRECISION,
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL,
                sent_at DOUBLE PRECISION,
                last_error TEXT,
                UNIQUE (user_id, activation_id)
            )
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_whatsapp_outbox_due
            ON whatsapp_notification_outbox(status, next_attempt_at, created_at)
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_whatsapp_outbox_user
            ON whatsapp_notification_outbox(user_id, created_at DESC)
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS refresh_tokens (
                token_hash TEXT PRIMARY KEY,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at DOUBLE PRECISION NOT NULL,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS auth_attempts (
                bucket TEXT NOT NULL,
                attempted_at DOUBLE PRECISION NOT NULL
            )
        """)

        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_auth_attempts
            ON auth_attempts(bucket, attempted_at)
        """)

        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_refresh_tokens_user
            ON refresh_tokens(user_id)
        """)


        # Multi-company administration: additive, non-destructive migration.
        con.execute("""
            CREATE TABLE IF NOT EXISTS companies (
                id TEXT PRIMARY KEY, name TEXT NOT NULL, code TEXT NOT NULL UNIQUE,
                is_active BOOLEAN NOT NULL DEFAULT TRUE, created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS company_members (
                company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                assigned_at DOUBLE PRECISION NOT NULL, assigned_by TEXT NOT NULL,
                PRIMARY KEY(company_id, user_id)
            )
        """)
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_company_members_user ON company_members(user_id)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS company_audit (
                id TEXT PRIMARY KEY, company_id TEXT NOT NULL REFERENCES companies(id) ON DELETE CASCADE,
                actor_user_id TEXT NOT NULL, actor_email TEXT, action TEXT NOT NULL,
                target TEXT, details JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_company_audit_company_time ON company_audit(company_id, created_at DESC)")

        # Owner-admin access controls and immutable administrative audit trail.
        con.execute("""
            CREATE TABLE IF NOT EXISTS admin_user_controls (
                user_id TEXT PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                is_banned BOOLEAN NOT NULL DEFAULT FALSE,
                ban_reason TEXT, banned_at DOUBLE PRECISION, banned_by TEXT,
                is_suspended BOOLEAN NOT NULL DEFAULT FALSE,
                suspension_reason TEXT, suspended_at DOUBLE PRECISION, suspended_by TEXT,
                web_blocked BOOLEAN NOT NULL DEFAULT FALSE,
                web_block_reason TEXT, web_blocked_at DOUBLE PRECISION, web_blocked_by TEXT,
                bot_suspended BOOLEAN NOT NULL DEFAULT FALSE,
                bot_suspend_reason TEXT, bot_suspended_at DOUBLE PRECISION, bot_suspended_by TEXT,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_admin_user_controls_flags ON admin_user_controls(is_banned,is_suspended,web_blocked)")
        con.execute("ALTER TABLE admin_user_controls ADD COLUMN IF NOT EXISTS bot_suspended BOOLEAN NOT NULL DEFAULT FALSE")
        con.execute("ALTER TABLE admin_user_controls ADD COLUMN IF NOT EXISTS bot_suspend_reason TEXT")
        con.execute("ALTER TABLE admin_user_controls ADD COLUMN IF NOT EXISTS bot_suspended_at DOUBLE PRECISION")
        con.execute("ALTER TABLE admin_user_controls ADD COLUMN IF NOT EXISTS bot_suspended_by TEXT")
        con.execute("""
            CREATE TABLE IF NOT EXISTS owner_admin_audit (
                id TEXT PRIMARY KEY, actor_user_id TEXT NOT NULL, actor_email TEXT NOT NULL,
                action TEXT NOT NULL, target_type TEXT NOT NULL, target_id TEXT,
                details JSONB NOT NULL DEFAULT '{}'::jsonb, created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_owner_admin_audit_created ON owner_admin_audit(created_at DESC)")
        # Audit history is append-only. Administrative actions may be added,
        # but existing audit records cannot be edited or deleted through SQL.
        con.execute("""
            CREATE OR REPLACE FUNCTION reject_owner_admin_audit_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'owner_admin_audit is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        con.execute("DROP TRIGGER IF EXISTS trg_owner_admin_audit_append_only ON owner_admin_audit")
        con.execute("""
            CREATE TRIGGER trg_owner_admin_audit_append_only
            BEFORE UPDATE OR DELETE ON owner_admin_audit
            FOR EACH ROW EXECUTE FUNCTION reject_owner_admin_audit_mutation()
        """)


        # WIX Gold Scalper is an independent product namespace. These tables
        # never reference or mutate Gold Scalper AI connector/account records.
        con.execute("""
            CREATE TABLE IF NOT EXISTS wix_license_keys (
                license_id TEXT PRIMARY KEY,
                key_hash TEXT NOT NULL UNIQUE,
                key_prefix TEXT NOT NULL,
                customer_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                customer_email TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active','revoked')),
                expires_at DOUBLE PRECISION,
                max_accounts INTEGER NOT NULL DEFAULT 1 CHECK (max_accounts BETWEEN 1 AND 100),
                notes TEXT NOT NULL DEFAULT '',
                created_at DOUBLE PRECISION NOT NULL,
                created_by TEXT NOT NULL,
                revoked_at DOUBLE PRECISION,
                revoked_by TEXT
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_wix_licenses_status ON wix_license_keys(status, expires_at)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS wix_installations (
                installation_id TEXT PRIMARY KEY,
                license_id TEXT REFERENCES wix_license_keys(license_id) ON DELETE RESTRICT,
                customer_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                customer_email TEXT NOT NULL DEFAULT '',
                mt5_login BIGINT NOT NULL,
                broker_server TEXT NOT NULL,
                broker_company TEXT NOT NULL DEFAULT '',
                symbol TEXT NOT NULL DEFAULT '',
                magic_number BIGINT NOT NULL DEFAULT 9924102,
                terminal_fingerprint TEXT NOT NULL DEFAULT '',
                computer_name TEXT NOT NULL DEFAULT '',
                operating_system TEXT NOT NULL DEFAULT '',
                terminal_path TEXT NOT NULL DEFAULT '',
                ea_version TEXT NOT NULL DEFAULT 'unknown',
                connection_status TEXT NOT NULL DEFAULT 'OFFLINE',
                last_seen DOUBLE PRECISION,
                last_auth_at DOUBLE PRECISION,
                last_auth_reason TEXT NOT NULL DEFAULT '',
                open_positions_count INTEGER,
                blocked BOOLEAN NOT NULL DEFAULT FALSE,
                block_reason TEXT,
                blocked_at DOUBLE PRECISION,
                blocked_by TEXT,
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        # Upgrade installations created by earlier releases. A WIX licence can
        # now identify multiple terminal installations using the same MT5 login.
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS computer_name TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS operating_system TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS terminal_path TEXT NOT NULL DEFAULT ''")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS last_auth_at DOUBLE PRECISION")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS last_auth_reason TEXT NOT NULL DEFAULT ''")
        # Keyless owner-managed WIX installations and versioned remote settings.
        # Existing licence-bound rows remain valid; NULL license_id means automatic owner registration.
        con.execute("ALTER TABLE wix_installations ALTER COLUMN license_id DROP NOT NULL")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS remote_settings JSONB NOT NULL DEFAULT '{\"enable_trading\":true,\"enable_buy\":true,\"enable_sell\":true,\"max_positions\":18,\"cooldown_seconds\":3.0,\"add_position_move_usd\":0.15,\"base_sl_usd\":2.0,\"base_tp_usd\":2.2}'::jsonb")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS settings_version INTEGER NOT NULL DEFAULT 1")
        con.execute("ALTER TABLE wix_installations ADD COLUMN IF NOT EXISTS settings_updated_at DOUBLE PRECISION")
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_wix_auto_installation_identity ON wix_installations(mt5_login, broker_server, terminal_fingerprint) WHERE license_id IS NULL")
        # Remove the old account-only uniqueness constraint so separate machines
        # are not collapsed into one installation record.
        con.execute("ALTER TABLE wix_installations DROP CONSTRAINT IF EXISTS wix_installations_license_id_mt5_login_broker_server_key")
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_wix_installations_machine_account ON wix_installations(license_id, mt5_login, broker_server, terminal_fingerprint)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_wix_installations_seen ON wix_installations(last_seen DESC)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_wix_installations_license ON wix_installations(license_id)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS wix_admin_audit (
                id TEXT PRIMARY KEY,
                actor_user_id TEXT NOT NULL,
                actor_email TEXT NOT NULL,
                installation_id TEXT,
                license_id TEXT,
                action TEXT NOT NULL,
                reason TEXT NOT NULL DEFAULT '',
                details JSONB NOT NULL DEFAULT '{}'::jsonb,
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_wix_admin_audit_created ON wix_admin_audit(created_at DESC)")

        # Shared WEB wave authority. All three WEB deployments point at the
        # same Neon database, so this schema is common to all of them. The
        # initial authority is deliberately BLOCKED with explicit bootstrap
        # provenance. Only the coordinator may clear this initial block after
        # live Render and fresh paired WEB1/BOT1 verification.
        con.execute("""
            CREATE TABLE IF NOT EXISTS gs_wave_control (
                control_id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (control_id = 1),
                active_wave SMALLINT NOT NULL DEFAULT 1
                    CHECK (active_wave BETWEEN 1 AND 3),
                epoch BIGINT NOT NULL DEFAULT 0 CHECK (epoch >= 0),
                state TEXT NOT NULL DEFAULT 'BLOCKED'
                    CHECK (state IN ('ACTIVE', 'BLOCKED')),
                pending_wave SMALLINT
                    CHECK (pending_wave IS NULL OR pending_wave BETWEEN 1 AND 3),
                changed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                changed_by TEXT NOT NULL DEFAULT 'bootstrap',
                last_error TEXT,
                block_source TEXT
            )
        """)
        # Additive migration: preserve existing owner blocks. Only the exact
        # untouched epoch-zero bootstrap row is classified as bootstrap.
        con.execute("ALTER TABLE gs_wave_control ADD COLUMN IF NOT EXISTS block_source TEXT")
        con.execute("""
            UPDATE gs_wave_control
               SET block_source = 'bootstrap'
             WHERE control_id = 1 AND block_source IS NULL
               AND state = 'BLOCKED' AND epoch = 0
               AND changed_by = 'bootstrap'
               AND last_error = 'Awaiting verified paired-service readiness'
        """)
        # Any pre-existing blocked row that does not match the untouched
        # bootstrap signature is treated as owner-imposed. Unknown provenance
        # is never eligible for automatic recovery.
        con.execute("""
            UPDATE gs_wave_control
               SET block_source = 'owner'
             WHERE control_id = 1 AND block_source IS NULL AND state = 'BLOCKED'
        """)
        # Insert only when the singleton does not exist. Never reset an
        # established active wave or epoch during application startup.
        con.execute("""
            INSERT INTO gs_wave_control
                (control_id, active_wave, epoch, state, pending_wave,
                 changed_at, changed_by, last_error, block_source)
            VALUES (1, 1, 0, 'BLOCKED', NULL, NOW(), 'bootstrap',
                    'Awaiting verified paired-service readiness', 'bootstrap')
            ON CONFLICT (control_id) DO NOTHING
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS gs_wave_readiness (
                wave_id SMALLINT PRIMARY KEY CHECK (wave_id BETWEEN 1 AND 3),
                web_service_id TEXT NOT NULL,
                bot_service_id TEXT NOT NULL,
                web_ready BOOLEAN NOT NULL DEFAULT FALSE,
                bot_ready BOOLEAN NOT NULL DEFAULT FALSE,
                observed_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                expires_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                web_revision TEXT,
                bot_revision TEXT,
                detail TEXT,
                CHECK (expires_at >= observed_at)
            )
        """)
        # Seed identities, not readiness. Fresh readiness must be explicitly
        # observed later; these rows expire immediately and cannot activate a
        # wave by themselves.
        con.execute("""
            INSERT INTO gs_wave_readiness
                (wave_id, web_service_id, bot_service_id, web_ready, bot_ready,
                 observed_at, expires_at, detail)
            VALUES
                (1, 'WEB1', 'BOT1', FALSE, FALSE, NOW(), NOW(),
                 'Not yet health-checked'),
                (2, 'WEB2', 'BOT2', FALSE, FALSE, NOW(), NOW(),
                 'Not yet health-checked'),
                (3, 'WEB3', 'BOT3', FALSE, FALSE, NOW(), NOW(),
                 'Not yet health-checked')
            ON CONFLICT (wave_id) DO NOTHING
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_gs_wave_readiness_expiry
            ON gs_wave_readiness(expires_at)
        """)

        con.execute("""
            CREATE TABLE IF NOT EXISTS gs_wave_switch_audit (
                event_id UUID PRIMARY KEY,
                from_wave SMALLINT CHECK (from_wave IS NULL OR from_wave BETWEEN 1 AND 3),
                to_wave SMALLINT CHECK (to_wave IS NULL OR to_wave BETWEEN 1 AND 3),
                previous_epoch BIGINT CHECK (previous_epoch IS NULL OR previous_epoch >= 0),
                new_epoch BIGINT CHECK (new_epoch IS NULL OR new_epoch >= 0),
                actor TEXT NOT NULL,
                result TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                reason TEXT
            )
        """)
        con.execute("""
            CREATE INDEX IF NOT EXISTS ix_gs_wave_switch_audit_created
            ON gs_wave_switch_audit(created_at DESC)
        """)
        # Keep the switch audit append-only at the database layer. The later
        # switch implementation will insert events but cannot rewrite history.
        con.execute("""
            CREATE OR REPLACE FUNCTION reject_gs_wave_audit_mutation()
            RETURNS TRIGGER AS $$
            BEGIN
                RAISE EXCEPTION 'gs_wave_switch_audit is append-only';
            END;
            $$ LANGUAGE plpgsql
        """)
        con.execute("DROP TRIGGER IF EXISTS trg_gs_wave_audit_append_only ON gs_wave_switch_audit")
        con.execute("""
            CREATE TRIGGER trg_gs_wave_audit_append_only
            BEFORE UPDATE OR DELETE ON gs_wave_switch_audit
            FOR EACH ROW EXECUTE FUNCTION reject_gs_wave_audit_mutation()
        """)
        # Cross-process coordinator lease and last-known status. The lease is
        # database-backed so Gunicorn workers and all three WEB deployments
        # cannot run competing automatic wave transitions.
        con.execute("""
            CREATE TABLE IF NOT EXISTS gs_wave_coordinator_lock (
                lock_id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (lock_id = 1),
                lease_owner TEXT,
                lease_until TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        con.execute("""
            INSERT INTO gs_wave_coordinator_lock(lock_id, lease_owner, lease_until)
            VALUES (1, NULL, NOW()) ON CONFLICT (lock_id) DO NOTHING
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS gs_wave_coordinator_status (
                control_id SMALLINT PRIMARY KEY DEFAULT 1 CHECK (control_id = 1),
                enabled BOOLEAN NOT NULL DEFAULT FALSE,
                last_check_at TIMESTAMPTZ,
                last_signal TEXT,
                last_action TEXT,
                last_error TEXT,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)



class WaveAuthorityError(RuntimeError):
    """Base exception for safe wave-authority operations."""


class WaveAuthorityConflict(WaveAuthorityError):
    """Raised when a caller's expected authority epoch is stale."""


def _wave_row_dict(row):
    """Return a detached dict from a psycopg row or mapping."""
    if row is None:
        return None
    return dict(row)


def read_wave_authority():
    """Read the singleton WEB wave authority; never infer a fallback wave.

    A missing row, database failure, or invalid state is an error. Callers must
    fail closed rather than choose a WEB/BOT pair independently.
    """
    with db() as con:
        row = con.execute(
            """SELECT w.control_id, w.active_wave, w.epoch, w.state, w.pending_wave,
                      w.changed_at, w.changed_by, w.last_error, w.block_source,
                      p.selected_provider, p.revision AS provider_revision
                 FROM gs_wave_control AS w
                 CROSS JOIN execution_provider_control AS p
                WHERE w.control_id = 1 AND p.singleton_id = 1"""
        ).fetchone()
    authority = _wave_row_dict(row)
    if not authority:
        raise WaveAuthorityError("Wave authority row is missing")
    if authority.get("state") not in ("ACTIVE", "BLOCKED"):
        raise WaveAuthorityError("Wave authority state is invalid")
    wave = authority.get("active_wave")
    epoch = authority.get("epoch")
    if wave not in (1, 2, 3) or not isinstance(epoch, int) or epoch < 0:
        raise WaveAuthorityError("Wave authority values are invalid")
    provider = authority.get("selected_provider")
    provider_revision = authority.get("provider_revision")
    if (provider not in EXECUTION_PROVIDERS
            or isinstance(provider_revision, bool)
            or not isinstance(provider_revision, int) or provider_revision < 1):
        raise WaveAuthorityError("Execution provider authority is missing or invalid")
    return authority


def transition_wave_authority(target_wave, expected_epoch, actor, reason=""):
    """Atomically activate only the next sequential, freshly verified wave.

    Same-wave recovery is permitted only for coordinator-owned blocks or the
    untouched bootstrap block. Owner-imposed blocks cannot be cleared by the
    background coordinator. The one deliberate sequence exception is the
    scheduled monthly return to Wave 1.
    """
    if isinstance(target_wave, bool) or target_wave not in (1, 2, 3):
        raise ValueError("target_wave must be 1, 2, or 3")
    if isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int) or expected_epoch < 0:
        raise ValueError("expected_epoch must be a non-negative integer")
    actor = str(actor or "").strip()[:200]
    if not actor:
        raise ValueError("actor is required")
    reason = str(reason or "").strip()[:1000]

    with db() as con:
        current = con.execute(
            """SELECT control_id, active_wave, epoch, state, pending_wave,
                      changed_by, last_error, block_source
                 FROM gs_wave_control WHERE control_id = 1 FOR UPDATE"""
        ).fetchone()
        current = _wave_row_dict(current)
        if not current:
            raise WaveAuthorityError("Wave authority row is missing")
        if current.get("epoch") != expected_epoch:
            raise WaveAuthorityConflict("Wave authority epoch changed; reload before retrying")

        current_wave = int(current["active_wave"])
        state = current.get("state")
        source = current.get("block_source")
        is_coordinator = actor == "render-wave-coordinator"
        monthly_return = target_wave == 1 and current_wave in (2, 3) and (
            reason.startswith("AUTO_MONTHLY_RETURN:") or reason.startswith("MONTHLY_RETURN:")
        )

        if state == "ACTIVE":
            if target_wave == current_wave:
                return {"changed": False, "active_wave": current_wave,
                        "epoch": expected_epoch, "state": "ACTIVE"}
            if target_wave != current_wave + 1 and not monthly_return:
                raise WaveAuthorityError("Wave transitions must follow Wave 1 to Wave 2 to Wave 3; skipping is forbidden")
        elif state == "BLOCKED":
            if target_wave == current_wave:
                recoverable = (
                    (is_coordinator and (
                        (source == "bootstrap" and reason == f"AUTO_BOOTSTRAP_RECOVERY:WAVE{current_wave}")
                        or (source == "coordinator" and reason == f"AUTO_RENDER_RESUMED:WAVE{current_wave}")
                    ))
                    or (not is_coordinator and source == "owner")
                )
                if not recoverable:
                    raise WaveAuthorityError("Routing is owner-blocked or the block is not eligible for automatic recovery")
            elif target_wave == current_wave + 1:
                owner_override = (not is_coordinator and source == "owner")
                coordinator_failover = (is_coordinator and source == "coordinator"
                                        and reason.startswith("AUTO_RENDER_SUSPENSION:"))
                # Bootstrap normally starts at Wave 1. If its WEB1/BOT1 pair
                # is confirmed suspended, allow exactly one sequential recovery
                # transition to Wave 2, but only after the normal Render and
                # fresh paired-readiness checks below succeed. Never skip Wave 2.
                bootstrap_failover = (
                    is_coordinator
                    and source == "bootstrap"
                    and current_wave == 1
                    and target_wave == 2
                    and reason == "AUTO_BOOTSTRAP_FAILOVER:WAVE1_TO_WAVE2"
                )
                if not (owner_override or coordinator_failover or bootstrap_failover):
                    raise WaveAuthorityError("A blocked wave cannot be skipped or overridden without an explicit owner action or verified sequential coordinator failover")
            else:
                raise WaveAuthorityError("Blocked wave transition is not sequential")
        else:
            raise WaveAuthorityError("Wave authority state is invalid")

        readiness = con.execute(
            """SELECT wave_id, web_service_id, bot_service_id,
                      web_ready, bot_ready, observed_at, expires_at
                 FROM gs_wave_readiness WHERE wave_id = %s FOR SHARE""",
            (target_wave,),
        ).fetchone()
        readiness = _wave_row_dict(readiness)
        expected_web, expected_bot = f"WEB{target_wave}", f"BOT{target_wave}"
        ready = bool(
            readiness
            and readiness.get("web_service_id") == expected_web
            and readiness.get("bot_service_id") == expected_bot
            and readiness.get("web_ready") is True
            and readiness.get("bot_ready") is True
        )
        if not ready:
            raise WaveAuthorityError("Target WEB/BOT pair is not verified ready")
        fresh_row = con.execute(
            """SELECT (expires_at > NOW() AND observed_at <= NOW()) AS fresh
                 FROM gs_wave_readiness WHERE wave_id = %s""",
            (target_wave,),
        ).fetchone()
        fresh = _wave_row_dict(fresh_row)
        if not fresh or fresh.get("fresh") is not True:
            raise WaveAuthorityError("Target WEB/BOT readiness is stale or expired")

        previous_epoch = current["epoch"]
        new_epoch = previous_epoch + 1
        con.execute(
            """UPDATE gs_wave_control
                  SET active_wave = %s, epoch = %s, state = 'ACTIVE',
                      pending_wave = NULL, changed_at = NOW(), changed_by = %s,
                      last_error = NULL, block_source = NULL
                WHERE control_id = 1""",
            (target_wave, new_epoch, actor),
        )
        con.execute(
            """INSERT INTO gs_wave_switch_audit
                 (event_id, from_wave, to_wave, previous_epoch, new_epoch,
                  actor, result, reason)
               VALUES (%s, %s, %s, %s, %s, %s, 'COMMITTED', %s)""",
            (uuid.uuid4(), current_wave, target_wave, previous_epoch,
             new_epoch, actor, reason),
        )
        return {"changed": True, "active_wave": target_wave,
                "epoch": new_epoch, "state": "ACTIVE"}


def block_wave_authority(expected_epoch, actor, reason):
    """Atomically revoke routing authority and advance the epoch.

    Blocking does not depend on target readiness. Advancing the epoch makes
    previously cached authority snapshots distinguishable from the new
    fail-closed state.
    """
    if not isinstance(expected_epoch, int) or expected_epoch < 0:
        raise ValueError("expected_epoch must be a non-negative integer")
    actor = str(actor or "").strip()[:200]
    reason = str(reason or "").strip()[:1000]
    if not actor or not reason:
        raise ValueError("actor and reason are required")

    with db() as con:
        current = con.execute(
            """SELECT active_wave, epoch, state, block_source
                 FROM gs_wave_control WHERE control_id = 1 FOR UPDATE"""
        ).fetchone()
        current = _wave_row_dict(current)
        if not current:
            raise WaveAuthorityError("Wave authority row is missing")
        if current.get("epoch") != expected_epoch:
            raise WaveAuthorityConflict("Wave authority epoch changed; reload before retrying")
        previous_wave = current["active_wave"]
        previous_epoch = current["epoch"]
        if current.get("state") == "BLOCKED":
            return {
                "changed": False,
                "active_wave": previous_wave,
                "epoch": previous_epoch,
                "state": "BLOCKED",
            }
        new_epoch = previous_epoch + 1
        con.execute(
            """UPDATE gs_wave_control
                  SET epoch = %s, state = 'BLOCKED', pending_wave = NULL,
                      changed_at = NOW(), changed_by = %s, last_error = %s,
                      block_source = %s
                WHERE control_id = 1""",
            (new_epoch, actor, reason,
             "coordinator" if actor == "render-wave-coordinator" and reason.startswith("AUTO_RENDER_SUSPENSION:") else "owner"),
        )
        con.execute(
            """INSERT INTO gs_wave_switch_audit
                 (event_id, from_wave, to_wave, previous_epoch, new_epoch,
                  actor, result, reason)
               VALUES (%s, %s, NULL, %s, %s, %s, 'BLOCKED', %s)""",
            (uuid.uuid4(), previous_wave, previous_epoch, new_epoch,
             actor, reason),
        )
        return {
            "changed": True,
            "active_wave": previous_wave,
            "epoch": new_epoch,
            "state": "BLOCKED",
        }

def _whatsapp_is_configured() -> bool:
    return bool(
        WHATSAPP_ENABLED
        and WHATSAPP_ACCESS_TOKEN
        and WHATSAPP_PHONE_NUMBER_ID
        and WHATSAPP_TEMPLATE_NAME
        and WHATSAPP_TEMPLATE_LANGUAGE
        and WHATSAPP_RECIPIENT
    )


def enqueue_licence_activation_notification(
    user_id: str,
    code: str,
    activation_id: str,
    result: dict,
) -> None:
    """Persist one notification after the BOT has confirmed activation.

    This function performs no network request. The unique (user_id,
    activation_id) key makes retries of the same BOT activation idempotent.
    """
    del result  # The BOT response is intentionally not persisted.
    now = time.time()
    with db() as con:
        user = con.execute(
            """
            SELECT email, notification_eligible
            FROM users
            WHERE id = %s AND is_active = TRUE
            """,
            (str(user_id),),
        ).fetchone()

        if not user or not bool(user["notification_eligible"]):
            return

        if not WHATSAPP_RECIPIENT:
            return

        con.execute(
            """
            INSERT INTO whatsapp_notification_outbox
                (user_id, activation_id, recipient, email, licence_code,
                 template_name, template_language, status,
                 attempts, next_attempt_at, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'pending', 0, %s, %s, %s)
            ON CONFLICT (user_id, activation_id) DO NOTHING
            """,
            (
                str(user_id),
                str(activation_id),
                WHATSAPP_RECIPIENT,
                str(user["email"] or ""),
                str(code),
                WHATSAPP_TEMPLATE_NAME,
                WHATSAPP_TEMPLATE_LANGUAGE,
                now,
                now,
                now,
            ),
        )


def _send_whatsapp_template(row: dict) -> None:
    """Send a single approved WhatsApp Cloud API template message."""
    if not _whatsapp_is_configured():
        raise RuntimeError(
            "WhatsApp is not enabled or its Cloud API credentials are incomplete."
        )

    recipient = re.sub(r"[^0-9]", "", str(row["recipient"] or ""))
    if not recipient:
        raise RuntimeError("WhatsApp recipient number is invalid.")

    version = WHATSAPP_GRAPH_VERSION.strip()
    if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+)?", version):
        raise RuntimeError("WHATSAPP_GRAPH_VERSION is invalid.")

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": recipient,
        "type": "template",
        "template": {
            "name": str(row["template_name"]),
            "language": {"code": str(row["template_language"])},
            "components": [{
                "type": "body",
                "parameters": [
                    {"type": "text", "text": str(row["email"] or "-")[:320]},
                    {"type": "text", "text": str(row["licence_code"] or "-")[:100]},
                ],
            }],
        },
    }
    raw = json.dumps(
        payload, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    url = (
        f"https://graph.facebook.com/{version}/"
        f"{WHATSAPP_PHONE_NUMBER_ID}/messages"
    )
    req = urllib.request.Request(
        url,
        data=raw,
        method="POST",
        headers={
            "Authorization": f"Bearer {WHATSAPP_ACCESS_TOKEN}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as response:
            body = response.read(65536)
            if response.status < 200 or response.status >= 300:
                raise RuntimeError(
                    f"WhatsApp Cloud API returned HTTP {response.status}."
                )
            if body:
                parsed = json.loads(body.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise RuntimeError("WhatsApp returned an invalid response.")
    except urllib.error.HTTPError as exc:
        # Do not log or expose the access token or request payload.
        try:
            body = exc.read(4096).decode("utf-8", "replace")
            parsed = json.loads(body)
            detail = (
                parsed.get("error", {}).get("message")
                if isinstance(parsed, dict)
                and isinstance(parsed.get("error"), dict)
                else ""
            )
        except Exception:
            detail = ""
        raise RuntimeError(
            f"WhatsApp Cloud API HTTP {exc.code}: {str(detail)[:300]}"
        ) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError(
            f"WhatsApp Cloud API connection failed: {type(exc).__name__}"
        ) from exc


def _claim_whatsapp_notification():
    """Atomically claim one due row; safe when multiple WEB workers are running."""
    now = time.time()
    stale_before = now - 300
    with db() as con:
        row = con.execute(
            """
            SELECT n.*, u.notification_eligible
            FROM whatsapp_notification_outbox n
            JOIN users u ON u.id = n.user_id
            WHERE (
                (n.status = 'pending' AND n.next_attempt_at <= %s)
                OR (n.status = 'sending' AND n.locked_at IS NOT NULL AND n.locked_at <= %s)
            )
            ORDER BY n.created_at ASC
            LIMIT 1
            FOR UPDATE OF n SKIP LOCKED
            """,
            (now, stale_before),
        ).fetchone()

        if not row:
            return None

        if not bool(row["notification_eligible"]):
            con.execute(
                """
                UPDATE whatsapp_notification_outbox
                SET status = 'skipped', licence_code = NULL,
                    locked_at = NULL, updated_at = %s,
                    last_error = 'Notification eligibility disabled by administrator.'
                WHERE id = %s
                """,
                (now, row["id"]),
            )
            return {"_skipped": True}

        con.execute(
            """
            UPDATE whatsapp_notification_outbox
            SET status = 'sending',
                attempts = attempts + 1,
                locked_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (now, now, row["id"]),
        )
        claimed = dict(row)
        claimed["attempts"] = int(row["attempts"]) + 1
        return claimed


def _process_whatsapp_notification(app) -> bool:
    row = _claim_whatsapp_notification()
    if not row:
        return False
    if row.get("_skipped"):
        app.logger.info(
            "WHATSAPP_NOTIFICATION_SKIPPED notification_id=%s eligibility_disabled=true",
            row.get("id"),
        )
        return True

    try:
        _send_whatsapp_template(row)
    except Exception as exc:
        attempts = int(row["attempts"])
        failed = attempts >= WHATSAPP_MAX_ATTEMPTS
        delay = min(3600, 15 * (2 ** min(max(attempts - 1, 0), 8)))
        now = time.time()
        with db() as con:
            con.execute(
                """
                UPDATE whatsapp_notification_outbox
                SET status = %s,
                    next_attempt_at = %s,
                    locked_at = NULL,
                    updated_at = %s,
                    last_error = %s,
                    licence_code = CASE WHEN %s THEN NULL ELSE licence_code END
                WHERE id = %s
                """,
                (
                    "failed" if failed else "pending",
                    now + delay,
                    now,
                    f"{type(exc).__name__}: {str(exc)[:500]}",
                    failed,
                    row["id"],
                ),
            )
        app.logger.warning(
            "WHATSAPP_NOTIFICATION_FAILED notification_id=%s attempt=%s terminal=%s error_type=%s",
            row["id"], attempts, failed, type(exc).__name__,
        )
        return True

    now = time.time()
    with db() as con:
        con.execute(
            """
            UPDATE whatsapp_notification_outbox
            SET status = 'sent',
                sent_at = %s,
                updated_at = %s,
                locked_at = NULL,
                last_error = NULL,
                licence_code = NULL
            WHERE id = %s
            """,
            (now, now, row["id"]),
        )
    app.logger.info(
        "WHATSAPP_NOTIFICATION_SENT notification_id=%s user_id=%s",
        row["id"], row["user_id"],
    )
    return True


def _whatsapp_worker_loop(app):
    while True:
        try:
            if _whatsapp_is_configured():
                worked = _process_whatsapp_notification(app)
            else:
                worked = False
        except Exception:
            app.logger.exception("WHATSAPP_WORKER_CYCLE_FAILED")
            worked = False

        if not worked:
            time.sleep(WHATSAPP_POLL_SECONDS)


def _start_whatsapp_worker(app):
    """Start one daemon worker per WEB process; DB row locks prevent duplicates."""
    global _whatsapp_worker_started
    if not _whatsapp_is_configured():
        app.logger.info(
            "WHATSAPP_WORKER_DISABLED; activation notices will remain queued "
            "until valid Cloud API settings are supplied."
        )
        return

    with _whatsapp_worker_lock:
        if _whatsapp_worker_started:
            return
        worker = threading.Thread(
            target=_whatsapp_worker_loop,
            args=(app,),
            name="gold-scalper-whatsapp-outbox",
            daemon=True,
        )
        worker.start()
        _whatsapp_worker_started = True
        app.logger.info("WHATSAPP_WORKER_STARTED")



# ---------------------------------------------------------------------------
# Automatic Render wave coordinator
# ---------------------------------------------------------------------------
# Render's service API exposes an authoritative `suspended` field. We use only
# that exact platform signal for automatic failover. HTTP health failures,
# timeouts, CPU, memory, and guessed quota calculations never trigger a switch.
# Render does not expose remaining free instance-hours in the documented
# service object, so this coordinator cannot predict exhaustion in advance.

_WAVE_COORDINATOR_LEASE_SECONDS = 180
_WAVE_COORDINATOR_DEFAULT_POLL_SECONDS = 45
_RENDER_API_BASE = "https://api.render.com/v1"


def _wave_coordinator_local_wave():
    raw = (os.environ.get("GS_WEB_WAVE_ID") or os.environ.get("GS_WAVE_ID") or "").strip()
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value in (1, 2, 3) else None


def _wave_coordinator_refresh_local_readiness(wave_id):
    """Refresh only this WEB deployment's exact paired BOT attestation."""
    if wave_id not in (1, 2, 3) or _wave_coordinator_local_wave() != wave_id:
        raise WaveAuthorityError("This WEB process cannot attest another wave")
    service_id = os.environ.get("GS_WEB_SERVICE_ID", "").strip().upper()
    if not service_id:
        service_id = f"WEB{wave_id}"
    if service_id != f"WEB{wave_id}":
        raise WaveAuthorityError("Local WEB service identity does not match configured wave")
    pair = configured_wave_bot_pair(wave_id)
    expected_bot = f"BOT{wave_id}"
    req = urllib.request.Request(
        pair["base_url"].rstrip("/") + "/api/v1/wave/identity",
        headers={"Accept": "application/json", "Cache-Control": "no-cache"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
            if int(getattr(response, "status", 200)) != 200:
                raise WaveAuthorityError("Paired BOT readiness probe returned a non-200 status")
            raw = response.read(65537)
        if len(raw) > 65536:
            raise WaveAuthorityError("Paired BOT readiness response exceeded the size limit")
        payload = json.loads(raw.decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WaveAuthorityError("Paired BOT is unavailable or returned invalid readiness data") from exc
    bot_ready = bool(
        isinstance(payload, dict) and payload.get("ok") is True
        and payload.get("service") == "BOT" and payload.get("service_id") == expected_bot
        and payload.get("configured_wave") == wave_id
        and payload.get("expected_service_id") == expected_bot
        and payload.get("identity_ok") is True and payload.get("database_ready") is True
        and payload.get("ready") is True
        and payload.get("readiness_scope") == "BOT_API_AND_DATABASE_ONLY"
    )
    if not bot_ready:
        raise WaveAuthorityError("Paired BOT identity or database readiness check failed")
    ttl = payload.get("readiness_ttl_seconds", 45)
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
        ttl = 45
    ttl = max(10, min(int(ttl), 90))
    detail = {
        "web_probe": "identity_and_database",
        "bot_probe": "identity_and_database",
        "bot_version": str(payload.get("bot_version") or "")[:80],
        "bot_readiness_scope": "BOT_API_AND_DATABASE_ONLY",
    }
    with db() as con:
        con.execute(
            """INSERT INTO gs_wave_readiness
                   (wave_id, web_service_id, bot_service_id, web_ready, bot_ready,
                    observed_at, expires_at, web_revision, bot_revision, detail)
               VALUES (%s, %s, %s, TRUE, TRUE, NOW(),
                       NOW() + (%s * INTERVAL '1 second'), %s, %s, %s)
               ON CONFLICT (wave_id) DO UPDATE SET
                   web_service_id = EXCLUDED.web_service_id,
                   bot_service_id = EXCLUDED.bot_service_id,
                   web_ready = TRUE, bot_ready = TRUE, observed_at = NOW(),
                   expires_at = EXCLUDED.expires_at,
                   web_revision = EXCLUDED.web_revision,
                   bot_revision = EXCLUDED.bot_revision, detail = EXCLUDED.detail""",
            (wave_id, f"WEB{wave_id}", expected_bot, ttl,
             os.environ.get("RENDER_GIT_COMMIT", "")[:120],
             str(payload.get("bot_version") or "")[:80],
             json.dumps(detail, separators=(",", ":"))),
        )
    return {"wave_id": wave_id, "web_service_id": f"WEB{wave_id}",
            "bot_service_id": expected_bot, "web_ready": True, "bot_ready": True,
            "readiness_ttl_seconds": ttl, "bot_version": detail["bot_version"]}


def _wave_coordinator_service_ids():
    """Load explicit Render service IDs; infer only this process's own WEB ID."""
    local_wave = _wave_coordinator_local_wave()
    result = {"web": {}, "bot": {}}
    for wave_id in (1, 2, 3):
        web_id = (os.environ.get(f"GS_RENDER_WEB_SERVICE_ID_WAVE_{wave_id}") or
                  os.environ.get(f"RENDER_WEB_SERVICE_ID_WAVE_{wave_id}") or "").strip()
        if not web_id and local_wave == wave_id:
            web_id = os.environ.get("RENDER_SERVICE_ID", "").strip()
        bot_id = (os.environ.get(f"GS_RENDER_BOT_SERVICE_ID_WAVE_{wave_id}") or
                 os.environ.get(f"RENDER_BOT_SERVICE_ID_WAVE_{wave_id}") or "").strip()
        for kind, service_id in (("web", web_id), ("bot", bot_id)):
            if service_id and not re.fullmatch(r"[A-Za-z0-9_-]{5,100}", service_id):
                raise RuntimeError(f"Invalid Render {kind.upper()}{wave_id} service ID configuration")
            if service_id:
                result[kind][wave_id] = service_id
    return result


def _render_api_key_for_wave(wave_id):
    """Return the API key for the Render workspace that owns this wave."""
    if isinstance(wave_id, bool) or wave_id not in (1, 2, 3):
        raise ValueError("Invalid Render wave ID")
    api_key = os.environ.get(f"RENDER_API_KEY_WAVE_{wave_id}", "").strip()
    if not api_key:
        raise RuntimeError(f"RENDER_API_KEY_WAVE_{wave_id}_missing")
    return api_key


def _wave_coordinator_configuration_report():
    """Return complete non-secret configuration diagnostics; never return key values."""
    enabled_raw = os.environ.get("GS_WAVE_COORDINATOR_ENABLED", "true").strip().lower()
    enabled = enabled_raw in ("1", "true", "yes", "on")
    missing, invalid = [], []
    if not enabled:
        return {"enabled": False, "ready": False, "missing": [], "invalid": [],
                "checks": {"coordinator_enabled": False}}

    for wave in (1, 2, 3):
        if not os.environ.get(f"RENDER_API_KEY_WAVE_{wave}", "").strip():
            missing.append(f"RENDER_API_KEY_WAVE_{wave}")

    local_wave = _wave_coordinator_local_wave()
    ids = {"web": {}, "bot": {}}
    for wave in (1, 2, 3):
        web_name = f"GS_RENDER_WEB_SERVICE_ID_WAVE_{wave}"
        bot_name = f"GS_RENDER_BOT_SERVICE_ID_WAVE_{wave}"
        web_id = (os.environ.get(web_name) or
                  os.environ.get(f"RENDER_WEB_SERVICE_ID_WAVE_{wave}") or "").strip()
        if not web_id and local_wave == wave:
            web_id = os.environ.get("RENDER_SERVICE_ID", "").strip()
        bot_id = (os.environ.get(bot_name) or
                  os.environ.get(f"RENDER_BOT_SERVICE_ID_WAVE_{wave}") or "").strip()
        for kind, env_name, service_id in (("web", web_name, web_id),
                                            ("bot", bot_name, bot_id)):
            if not service_id:
                missing.append(env_name)
            elif not re.fullmatch(r"[A-Za-z0-9_-]{5,100}", service_id):
                invalid.append(f"{env_name} has an invalid Render service ID format")
            else:
                ids[kind][wave] = service_id

    configured_ids = [ids[k][w] for k in ("web", "bot") for w in (1, 2, 3) if w in ids[k]]
    if len(configured_ids) != len(set(configured_ids)):
        invalid.append("Render service IDs must identify six distinct services")

    if local_wave is None:
        invalid.append("GS_WEB_WAVE_ID must identify this deployment as 1, 2, or 3")
    local_service = os.environ.get("GS_WEB_SERVICE_ID", "").strip().upper()
    if local_wave in (1, 2, 3) and local_service and local_service != f"WEB{local_wave}":
        invalid.append(f"GS_WEB_SERVICE_ID must be WEB{local_wave}")

    checks = {
        "coordinator_enabled": True,
        "render_api_keys_present": all(bool(os.environ.get(f"RENDER_API_KEY_WAVE_{w}", "").strip()) for w in (1, 2, 3)),
        "six_render_service_ids_present": all(w in ids[k] for k in ("web", "bot") for w in (1, 2, 3)),
        "six_render_service_ids_distinct": len(configured_ids) == 6 and len(set(configured_ids)) == 6,
        "local_web_identity_valid": local_wave in (1, 2, 3) and not any(x.startswith("GS_WEB_SERVICE_ID") for x in invalid),
    }
    return {"enabled": True, "ready": not missing and not invalid,
            "missing": sorted(set(missing)), "invalid": invalid, "checks": checks}


def _wave_coordinator_is_configured():
    report = _wave_coordinator_configuration_report()
    if not report["enabled"]:
        return False, "disabled_by_configuration"
    if not report["ready"]:
        # Names and validation outcomes only. Secret values are never included.
        details = []
        if report["missing"]:
            details.append("missing=" + ",".join(report["missing"]))
        if report["invalid"]:
            details.append("invalid=" + ",".join(report["invalid"]))
        return False, "; ".join(details)[:800]
    return True, "configured"


def _render_service_snapshot(service_id, wave_id):
    """Retrieve a service state using the API key for its owning wave.

    Unknown/malformed API responses raise and never become an availability
    guess. The returned service ID must exactly match the requested ID.
    """
    from urllib.parse import quote
    api_key = _render_api_key_for_wave(wave_id)
    if not isinstance(service_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{5,100}", service_id):
        raise RuntimeError("Render service ID is invalid")
    url = _RENDER_API_BASE + "/services/" + quote(service_id, safe="")
    req = urllib.request.Request(url, headers={
        "Accept": "application/json",
        "Authorization": "Bearer " + api_key,
        "User-Agent": "GoldScalperAI-WaveCoordinator/1",
    }, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=8) as response:
            if int(getattr(response, "status", 200)) != 200:
                raise RuntimeError("Render service lookup returned a non-200 response")
            raw = response.read(131073)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"Render service lookup failed with HTTP {exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("Render service status could not be verified") from exc
    if len(raw) > 131072:
        raise RuntimeError("Render service response exceeded the safety limit")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError("Render service response was not valid JSON") from exc
    if not isinstance(payload, dict) or payload.get("id") != service_id:
        raise RuntimeError("Render service response identity did not match the requested service")
    if payload.get("type") != "web_service":
        raise RuntimeError("Configured Render service is not a web service")
    suspended = payload.get("suspended")
    if suspended not in ("suspended", "not_suspended"):
        raise RuntimeError("Render service response omitted a recognized suspension state")
    return {
        "service_id": service_id,
        "suspended": suspended == "suspended",
        "suspension_state": suspended,
        "suspenders": [str(x)[:80] for x in payload.get("suspenders", [])[:10]]
            if isinstance(payload.get("suspenders", []), list) else [],
        "service_type": str(payload.get("type") or "")[:40],
    }


def _render_wave_pair_state(wave_id, service_ids=None):
    """Verify the exact WEBn/BOTn pair via Render's authenticated service API."""
    if wave_id not in (1, 2, 3):
        raise ValueError("Invalid wave ID")
    service_ids = service_ids or _wave_coordinator_service_ids()
    web_id = service_ids["web"].get(wave_id)
    bot_id = service_ids["bot"].get(wave_id)
    if not web_id or not bot_id:
        raise RuntimeError(f"Render IDs for WEB{wave_id}/BOT{wave_id} are not configured")
    web = _render_service_snapshot(web_id, wave_id)
    bot = _render_service_snapshot(bot_id, wave_id)
    return {
        "wave_id": wave_id,
        "web": web,
        "bot": bot,
        "pair_suspended": bool(web["suspended"] or bot["suspended"]),
        "pair_available": bool(not web["suspended"] and not bot["suspended"]),
    }


def _wave_readiness_is_fresh(wave_id):
    with db() as con:
        row = con.execute(
            """SELECT wave_id, web_service_id, bot_service_id, web_ready, bot_ready,
                      (observed_at <= NOW() AND expires_at > NOW()) AS fresh
                 FROM gs_wave_readiness WHERE wave_id = %s""",
            (wave_id,),
        ).fetchone()
    readiness = _wave_row_dict(row)
    return bool(
        readiness
        and readiness.get("web_service_id") == f"WEB{wave_id}"
        and readiness.get("bot_service_id") == f"BOT{wave_id}"
        and readiness.get("web_ready") is True
        and readiness.get("bot_ready") is True
        and readiness.get("fresh") is True
    )


def _wave_coordinator_acquire_lease(owner_token):
    with db() as con:
        row = con.execute(
            """UPDATE gs_wave_coordinator_lock
                  SET lease_owner = %s,
                      lease_until = NOW() + (%s * INTERVAL '1 second'),
                      updated_at = NOW()
                WHERE lock_id = 1 AND lease_until <= NOW()
                RETURNING lease_owner""",
            (owner_token, _WAVE_COORDINATOR_LEASE_SECONDS),
        ).fetchone()
    return bool(row and _wave_row_dict(row).get("lease_owner") == owner_token)


def _wave_coordinator_release_lease(owner_token):
    with db() as con:
        con.execute(
            """UPDATE gs_wave_coordinator_lock
                  SET lease_owner = NULL, lease_until = NOW(), updated_at = NOW()
                WHERE lock_id = 1 AND lease_owner = %s""",
            (owner_token,),
        )


def _wave_coordinator_record_status(enabled, signal, action=None, error=None):
    with db() as con:
        con.execute(
            """INSERT INTO gs_wave_coordinator_status
                   (control_id, enabled, last_check_at, last_signal, last_action, last_error, updated_at)
               VALUES (1, %s, NOW(), %s, %s, %s, NOW())
               ON CONFLICT (control_id) DO UPDATE SET
                   enabled = EXCLUDED.enabled,
                   last_check_at = NOW(),
                   last_signal = EXCLUDED.last_signal,
                   last_action = EXCLUDED.last_action,
                   last_error = EXCLUDED.last_error,
                   updated_at = NOW()""",
            (bool(enabled), str(signal or "")[:300],
             str(action or "")[:300] if action else None,
             str(error or "")[:500] if error else None),
        )


def _wave_coordinator_try_monthly_return(authority):
    """Return to Wave 1 once per database month, only after Render+pair readiness."""
    if authority.get("state") != "ACTIVE":
        return None
    if authority.get("active_wave") == 1:
        return None
    try:
        window_hours = int(os.environ.get("GS_WAVE_MONTHLY_RETURN_WINDOW_HOURS", "36"))
    except (TypeError, ValueError):
        window_hours = 36
    window_hours = max(1, min(window_hours, 72))
    with db() as con:
        row = con.execute(
            """SELECT to_char(date_trunc('month', NOW()), 'YYYY-MM') AS month_key,
                      (NOW() < date_trunc('month', NOW()) + (%s * INTERVAL '1 hour')) AS window_open""",
            (window_hours,),
        ).fetchone()
        month_data = _wave_row_dict(row)
        month_key = month_data.get("month_key") if month_data else None
        if not month_key:
            raise WaveAuthorityError("Database month could not be established")
        if month_data.get("window_open") is not True:
            return None
        marker = f"AUTO_MONTHLY_RETURN:{month_key}"
        prior = con.execute(
            "SELECT event_id FROM gs_wave_switch_audit WHERE reason = %s AND result = 'COMMITTED' LIMIT 1",
            (marker,),
        ).fetchone()
    if prior:
        return None
    wave_one = _render_wave_pair_state(1)
    if not wave_one["pair_available"] or not _wave_readiness_is_fresh(1):
        return {"action": "monthly_return_waiting_for_wave1", "marker": marker}
    result = transition_wave_authority(
        target_wave=1, expected_epoch=int(authority["epoch"]),
        actor="render-wave-coordinator", reason=marker,
    )
    return {"action": "monthly_return_to_wave1", **result}


def _wave_coordinator_cycle(app):
    """Fail-closed coordinator pass with explicit bootstrap/owner block semantics."""
    enabled, config_detail = _wave_coordinator_is_configured()
    if not enabled:
        _wave_coordinator_record_status(False, config_detail, action="configuration_incomplete")
        return

    owner_token = uuid.uuid4().hex
    if not _wave_coordinator_acquire_lease(owner_token):
        return
    try:
        authority = read_wave_authority()
        active_wave = int(authority["active_wave"])
        active_pair = _render_wave_pair_state(active_wave)
        signal = "render_suspended" if active_pair["pair_suspended"] else "render_not_suspended"
        action = "no_transition_required"
        state = authority.get("state")
        source = authority.get("block_source")

        # Never reinterpret an owner-imposed block as bootstrap or automation.
        if state == "BLOCKED" and source == "owner":
            action = "owner_block_preserved"
        elif state == "BLOCKED" and source == "bootstrap":
            # Prefer the original Wave 1 pair when it is genuinely available.
            # If WEB1/BOT1 are confirmed suspended, bootstrap may recover
            # sequentially onto Wave 2, provided BOTH Wave 2 Render services
            # are unsuspended and WEB2 has freshly attested its exact BOT2 pair.
            # Owner blocks are handled above and can never enter this branch.
            if active_wave != 1:
                raise WaveAuthorityError("Bootstrap authority is not on Wave 1")
            if active_pair["pair_available"] and _wave_readiness_is_fresh(1):
                result = transition_wave_authority(
                    target_wave=1, expected_epoch=int(authority["epoch"]),
                    actor="render-wave-coordinator",
                    reason="AUTO_BOOTSTRAP_RECOVERY:WAVE1",
                )
                action = "bootstrap_recovered_wave1" if result.get("changed") else "bootstrap_already_recovered"
            elif active_pair["pair_suspended"]:
                target_wave = 2
                target_pair = _render_wave_pair_state(target_wave)
                if target_pair["pair_available"] and _wave_readiness_is_fresh(target_wave):
                    result = transition_wave_authority(
                        target_wave=target_wave,
                        expected_epoch=int(authority["epoch"]),
                        actor="render-wave-coordinator",
                        reason="AUTO_BOOTSTRAP_FAILOVER:WAVE1_TO_WAVE2",
                    )
                    action = "bootstrap_failover_to_wave_2" if result.get("changed") else "bootstrap_wave_2_already_active"
                else:
                    action = "bootstrap_waiting_for_verified_wave_2_pair"
            else:
                # A merely stale/missing Wave 1 readiness record is not proof
                # that Wave 1 is down. Keep routing blocked rather than guess.
                action = "bootstrap_waiting_for_verified_wave1_pair"
        elif state == "BLOCKED" and source == "coordinator":
            if not active_pair["pair_suspended"] and _wave_readiness_is_fresh(active_wave):
                result = transition_wave_authority(
                    target_wave=active_wave, expected_epoch=int(authority["epoch"]),
                    actor="render-wave-coordinator",
                    reason=f"AUTO_RENDER_RESUMED:WAVE{active_wave}",
                )
                action = f"restored_wave_{active_wave}"
            else:
                next_wave = active_wave + 1
                if active_pair["pair_suspended"] and next_wave <= 3:
                    target_pair = _render_wave_pair_state(next_wave)
                    if target_pair["pair_available"] and _wave_readiness_is_fresh(next_wave):
                        result = transition_wave_authority(
                            target_wave=next_wave, expected_epoch=int(authority["epoch"]),
                            actor="render-wave-coordinator",
                            reason=f"AUTO_RENDER_SUSPENSION:WAVE{active_wave}_TO_WAVE{next_wave}",
                        )
                        action = f"failover_to_wave_{next_wave}"
                    else:
                        action = f"blocked_waiting_for_verified_wave_{next_wave}"
                elif active_pair["pair_suspended"]:
                    action = "blocked_no_next_wave_available"
                else:
                    action = "coordinator_block_waiting_for_fresh_readiness"
        elif state == "ACTIVE":
            if active_pair["pair_suspended"]:
                next_wave = active_wave + 1
                if next_wave <= 3:
                    # Render status is checked for BOTH services of the exact
                    # next pair before readiness can authorize the transition.
                    target_pair = _render_wave_pair_state(next_wave)
                    if target_pair["pair_available"] and _wave_readiness_is_fresh(next_wave):
                        result = transition_wave_authority(
                            target_wave=next_wave, expected_epoch=int(authority["epoch"]),
                            actor="render-wave-coordinator",
                            reason=f"AUTO_RENDER_SUSPENSION:WAVE{active_wave}_TO_WAVE{next_wave}",
                        )
                        action = f"failover_to_wave_{next_wave}"
                    else:
                        reason = (f"AUTO_RENDER_SUSPENSION:WAVE{active_wave}; "
                                  f"WAVE{next_wave}_NOT_VERIFIED_READY")
                        block_wave_authority(expected_epoch=int(authority["epoch"]),
                                             actor="render-wave-coordinator", reason=reason)
                        action = f"routing_blocked_waiting_for_wave_{next_wave}"
                else:
                    reason = f"AUTO_RENDER_SUSPENSION:WAVE{active_wave}; NO_NEXT_WAVE_CONFIGURED"
                    block_wave_authority(expected_epoch=int(authority["epoch"]),
                                         actor="render-wave-coordinator", reason=reason)
                    action = "routing_blocked_no_next_wave"
            else:
                monthly = _wave_coordinator_try_monthly_return(authority)
                if monthly:
                    action = monthly.get("action", action)
        else:
            raise WaveAuthorityError("Wave authority state is invalid")

        _wave_coordinator_record_status(True, signal, action=action)
    except WaveAuthorityConflict as exc:
        app.logger.warning("WAVE_COORDINATOR_EPOCH_CONFLICT: %s", str(exc)[:200])
        _wave_coordinator_record_status(True, "authority_epoch_conflict", error="authority_epoch_conflict")
    except Exception as exc:
        # An API timeout, unknown Render state, identity mismatch, DB error,
        # or stale readiness is never converted into a failover guess.
        app.logger.exception("WAVE_COORDINATOR_CYCLE_FAILED")
        try:
            _wave_coordinator_record_status(True, "signal_unverified",
                                            error="verification_failed:" + type(exc).__name__)
        except Exception:
            app.logger.exception("WAVE_COORDINATOR_STATUS_WRITE_FAILED")
    finally:
        try:
            _wave_coordinator_release_lease(owner_token)
        except Exception:
            app.logger.exception("WAVE_COORDINATOR_LEASE_RELEASE_FAILED")


def _wave_coordinator_worker_loop(app):
    poll_seconds = os.environ.get("GS_WAVE_COORDINATOR_POLL_SECONDS", "45")
    try:
        poll_seconds = max(20, min(300, int(poll_seconds)))
    except (TypeError, ValueError):
        poll_seconds = _WAVE_COORDINATOR_DEFAULT_POLL_SECONDS
    local_wave = _wave_coordinator_local_wave()
    while True:
        # Each WEB process attests only its own exact WEBn/BOTn pair. This is
        # what allows a surviving target WEB to refresh its own readiness.
        if local_wave in (1, 2, 3):
            try:
                _wave_coordinator_refresh_local_readiness(local_wave)
            except Exception as exc:
                app.logger.warning("WAVE_LOCAL_READINESS_REFRESH_FAILED wave=%s error_type=%s",
                                   local_wave, type(exc).__name__)
        try:
            _wave_coordinator_cycle(app)
        except Exception:
            app.logger.exception("WAVE_COORDINATOR_WORKER_UNHANDLED")
        time.sleep(poll_seconds)


def _start_wave_coordinator_worker(app):
    """Start one coordinator/readiness thread per process; DB lease is global."""
    global _wave_coordinator_worker_started
    with _wave_coordinator_worker_lock:
        if _wave_coordinator_worker_started:
            return
        worker = threading.Thread(
            target=_wave_coordinator_worker_loop,
            args=(app,),
            name="gold-scalper-wave-coordinator",
            daemon=True,
        )
        worker.start()
        _wave_coordinator_worker_started = True
        app.logger.info("WAVE_COORDINATOR_WORKER_STARTED")

def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def owner_mfa_cipher() -> Fernet:
    """Derive a stable Fernet key from the existing high-entropy JWT secret."""
    if len(JWT_SECRET) < 32:
        raise RuntimeError("WEB_JWT_SECRET is not strong enough to protect owner MFA secrets.")
    raw = hmac.new(JWT_SECRET.encode(), b"gold-scalper-owner-mfa-encryption-v1", hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def encrypt_owner_mfa_secret(secret: str) -> str:
    return owner_mfa_cipher().encrypt(secret.encode("ascii")).decode("ascii")


def decrypt_owner_mfa_secret(ciphertext: str) -> str:
    try:
        return owner_mfa_cipher().decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, ValueError, UnicodeError) as exc:
        raise ValueError("Stored owner MFA secret cannot be decrypted. Check that WEB_JWT_SECRET has not changed.") from exc


def generate_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _totp_code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8), casefold=True)
    digest = hmac.new(key, counter.to_bytes(8, "big"), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = int.from_bytes(digest[offset:offset + 4], "big") & 0x7FFFFFFF
    return f"{binary % 1000000:06d}"


def verify_totp(secret: str, supplied: str, now: float | None = None) -> int | None:
    code = re.sub(r"\s+", "", str(supplied or ""))
    if not re.fullmatch(r"\d{6}", code):
        return None
    current = int((time.time() if now is None else now) // 30)
    for counter in (current - 1, current, current + 1):
        if counter >= 0 and hmac.compare_digest(_totp_code(secret, counter), code):
            return counter
    return None


def generate_owner_recovery_codes(count: int = 10) -> list[str]:
    return [secrets.token_hex(4).upper() + "-" + secrets.token_hex(4).upper() for _ in range(count)]


def owner_is_configured_admin(user) -> bool:
    owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    return bool(user and user.get("role") == "admin" and owner_email
                and str(user.get("email", "")).strip().lower() == owner_email)


def make_token(user, kind: str, ttl: int, csrf: str = "") -> str:
    now = int(time.time())

    payload = {
        "sub": user["id"],
        "role": user["role"],
        "ver": user["token_version"],
        "typ": kind,
        "iat": now,
        "exp": now + ttl,
    }

    if kind == "access":
        payload["csrf"] = csrf

    head = b64u(
        json.dumps(
            {"alg": "HS256", "typ": "JWT"},
            separators=(",", ":"),
        ).encode()
    )

    body = b64u(
        json.dumps(payload, separators=(",", ":")).encode()
    )

    signing = f"{head}.{body}".encode()

    sig = hmac.new(
        JWT_SECRET.encode(),
        signing,
        hashlib.sha256,
    ).digest()

    return f"{head}.{body}.{b64u(sig)}"


def decode_token(token: str, expected: str):
    try:
        head, body, signature = token.split(".")
        signing = f"{head}.{body}".encode()

        expected_sig = b64u(
            hmac.new(
                JWT_SECRET.encode(),
                signing,
                hashlib.sha256,
            ).digest()
        )

        if not hmac.compare_digest(signature, expected_sig):
            raise ValueError("bad signature")

        header = json.loads(unb64u(head))

        if header.get("alg") != "HS256":
            raise ValueError("unsupported algorithm")

        payload = json.loads(unb64u(body))

        if (
            payload.get("typ") != expected
            or int(payload.get("exp", 0)) <= time.time()
        ):
            raise ValueError("expired or wrong token")

        return payload

    except Exception as exc:
        raise ValueError("Invalid or expired token") from exc


def send_verification(email: str, code: str):
    """Send an optional email verification code."""
    host = os.environ.get("SMTP_HOST", "").strip()

    if not host:
        raise RuntimeError(
            "Email verification is not configured: "
            "set SMTP_HOST and SMTP credentials."
        )

    msg = EmailMessage()
    msg["Subject"] = "Your Gold Scalper verification code"
    msg["From"] = os.environ.get(
        "SMTP_FROM",
        os.environ.get("SMTP_USER", ""),
    )
    msg["To"] = email

    msg.set_content(
        f"Your Gold Scalper verification code is {code}. "
        "It expires in 15 minutes."
    )

    port = int(os.environ.get("SMTP_PORT", "587"))

    with smtplib.SMTP(host, port, timeout=20) as smtp:
        if os.environ.get("SMTP_STARTTLS", "true").lower() == "true":
            smtp.starttls()

        user = os.environ.get("SMTP_USER", "")
        password = os.environ.get("SMTP_PASSWORD", "")

        if user:
            smtp.login(user, password)

        smtp.send_message(msg)


def issue_session(user):
    """Issue a signed access token and a persisted refresh token."""
    csrf = secrets.token_urlsafe(24)

    access = make_token(
        user,
        "access",
        ACCESS_TTL,
        csrf,
    )

    refresh = secrets.token_urlsafe(48)

    with db() as con:
        con.execute(
            """
            INSERT INTO refresh_tokens
                (token_hash, user_id, expires_at, created_at)
            VALUES (%s, %s, %s, %s)
            """,
            (
                token_hash(refresh),
                user["id"],
                time.time() + REFRESH_TTL,
                time.time(),
            ),
        )

    return {
        "access_token": access,
        "refresh_token": refresh,
        "token_type": "Bearer",
        "expires_in": ACCESS_TTL,
        "user": {
            "id": user["id"],
            "email": user["email"],
            "role": user["role"],
        },
    }


def rate_limit(bucket: str, max_hits=12, window=900):
    now = time.time()

    with db() as con:
        con.execute(
            "DELETE FROM auth_attempts WHERE attempted_at < %s",
            (now - window,),
        )

        result = con.execute(
            """
            SELECT COUNT(*) AS hit_count
            FROM auth_attempts
            WHERE bucket = %s AND attempted_at >= %s
            """,
            (bucket, now - window),
        ).fetchone()

        if result["hit_count"] >= max_hits:
            return False

        con.execute(
            """
            INSERT INTO auth_attempts(bucket, attempted_at)
            VALUES (%s, %s)
            """,
            (bucket, now),
        )

    return True


def create_app():
    if len(JWT_SECRET) < 32:
        raise RuntimeError(
            "WEB_JWT_SECRET must be a random secret of at least 32 characters."
        )

    if len(os.environ.get("WEB_SHARED_SECRET", "")) < 32:
        raise RuntimeError(
            "WEB_SHARED_SECRET must be at least 32 characters and match the BOT."
        )

    configured_bot_urls = [
        value.strip() for value in os.environ.get("BOT_API_URLS", "").split(",")
        if value.strip()
    ]
    legacy_bot_url = os.environ.get("BOT_API_URL", "").strip()
    configured_bot_urls = ([legacy_bot_url] if legacy_bot_url else []) + configured_bot_urls + list(DEFAULT_BOT_API_URLS)
    # Validate the same complete pool that the bridge will use. Do not silently
    # accept malformed URLs or fall back to a single primary service.
    from urllib.parse import urlsplit
    normalized_bot_urls = []
    for value in configured_bot_urls:
        parsed = urlsplit(value)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ("", "/")):
            raise RuntimeError("BOT_API_URLS must contain valid HTTPS BOT base URLs.")
        normalized = parsed.scheme + "://" + parsed.netloc
        if normalized not in normalized_bot_urls:
            normalized_bot_urls.append(normalized)
    os.environ["BOT_API_URLS"] = ",".join(normalized_bot_urls)
    os.environ.setdefault("BOT_FAILOVER_COOLDOWN_SECONDS", "20")

    if not DATABASE_URL:
        raise RuntimeError(
            "DATABASE_URL must contain the WEB Neon PostgreSQL connection string."
        )

    init_db()

    app = Flask(__name__)

    configured_cors_origins = [
        value.strip().rstrip("/")
        for value in os.environ.get("CORS_ORIGINS", "").split(",")
        if value.strip()
    ]

    if not configured_cors_origins:
        app.logger.warning(
            "WEB_CORS_CONFIG_MISSING: CORS_ORIGINS is empty; "
            "browser calls from a separate frontend will be blocked."
        )
    else:
        app.logger.info(
            "WEB_CORS_CONFIG_LOADED count=%s",
            len(configured_cors_origins),
        )

    app.wsgi_app = ProxyFix(
        app.wsgi_app,
        x_for=1,
        x_proto=1,
        x_host=1,
    )

    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024
    app.config["JSON_SORT_KEYS"] = False

    # Optional bootstrap administrator.
    admin_email = os.environ.get(
        "BOOTSTRAP_ADMIN_EMAIL", ""
    ).strip().lower()

    admin_password = os.environ.get(
        "BOOTSTRAP_ADMIN_PASSWORD", ""
    )

    if admin_email and admin_password:
        if len(admin_password) < 12:
            raise RuntimeError(
                "BOOTSTRAP_ADMIN_PASSWORD must contain at least 12 characters."
            )

        with db() as con:
            existing = con.execute(
                "SELECT id FROM users WHERE email = %s",
                (admin_email,),
            ).fetchone()

            if not existing:
                try:
                    con.execute(
                        """
                        INSERT INTO users
                            (id, email, password_hash, role,
                             is_active, email_verified, created_at)
                        VALUES (%s, %s, %s, 'admin', TRUE, TRUE, %s)
                        """,
                        (
                            secrets.token_hex(16),
                            admin_email,
                            generate_password_hash(admin_password),
                            time.time(),
                        ),
                    )
                except pg_errors.UniqueViolation:
                    app.logger.warning(
                        "Bootstrap administrator already exists."
                    )
            else:
                con.execute(
                    """
                    UPDATE users
                    SET role = 'admin',
                        is_active = TRUE,
                        email_verified = TRUE
                    WHERE email = %s
                    """,
                    (admin_email,),
                )

    @app.before_request
    def log_incoming_request():
        # Never log request bodies, credentials, authorization headers,
        # cookies, or query-string values.
        if request.path.startswith("/api/") or request.path == "/":
            g.web_request_id = secrets.token_hex(8)
            g.web_request_started = time.monotonic()
            origin = request.headers.get("Origin", "-")

            app.logger.info(
                "WEB_HTTP_IN request_id=%s method=%s path=%s origin=%s content_length=%s",
                g.web_request_id,
                request.method,
                request.path,
                origin,
                request.content_length if request.content_length is not None else 0,
            )

    @app.after_request
    def security_headers(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = (
            "strict-origin-when-cross-origin"
        )

        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"

        origin = request.headers.get("Origin")

        allowed = {
            x.strip().rstrip("/")
            for x in os.environ.get("CORS_ORIGINS", "").split(",")
            if x.strip()
        }

        if origin and origin.rstrip("/") in allowed:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Vary"] = "Origin"

            response.headers["Access-Control-Allow-Headers"] = (
                "Authorization, Content-Type, X-CSRF-Token, Idempotency-Key"
            )

            response.headers["Access-Control-Allow-Methods"] = (
                "GET, POST, PUT, PATCH, DELETE, OPTIONS"
            )

        request_id = getattr(g, "web_request_id", None)

        if (request.path.startswith("/api/admin/")
                and request.method in ("POST", "PUT", "PATCH", "DELETE")
                and response.status_code < 400
                and getattr(g, "current_user", None)
                and not getattr(g, "owner_audit_recorded", False)):
            try:
                actor = g.current_user
                with db() as con:
                    con.execute(
                        "INSERT INTO owner_admin_audit(id,actor_user_id,actor_email,action,target_type,target_id,details,created_at) "
                        "VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s)",
                        (secrets.token_hex(16), str(actor.id), str(actor.email),
                         "admin_api_" + request.method.lower(), "api_route",
                         request.path[:200], json.dumps({"status": response.status_code}, separators=(",", ":")), time.time()),
                    )
            except Exception:
                app.logger.exception("OWNER_ADMIN_AUDIT_WRITE_FAILED path=%s", request.path)

        if request_id:
            started = getattr(
                g,
                "web_request_started",
                time.monotonic(),
            )

            elapsed_ms = round(
                (time.monotonic() - started) * 1000,
                2,
            )

            response.headers["X-Request-ID"] = request_id

            app.logger.info(
                "WEB_HTTP_OUT request_id=%s method=%s path=%s status=%s elapsed_ms=%s origin=%s",
                request_id,
                request.method,
                request.path,
                response.status_code,
                elapsed_ms,
                request.headers.get("Origin", "-"),
            )

        return response

    @app.before_request
    def authenticate_and_csrf():
        if request.method == "OPTIONS":
            return ("", 204)

        public_paths = {
            "/",
            "/api/health",
            # Public, read-only wave-control endpoints. They expose no secrets
            # and must remain reachable by the dashboard, connector and EA.
            "/api/wave/current",
            "/api/wave/readiness",
            # Temporary public access to non-mutating coordinator diagnostics.
            # This endpoint must never expose credentials or allow state changes.
            "/api/wave/coordinator/status",
            "/api/auth/register",
            "/api/auth/login",
            "/api/auth/verify-email",
            "/api/auth/verification/resend",
            "/api/auth/refresh",
            # The EA authenticates with its provisioned WIX license key, not a WEB JWT.
            "/api/wix/ea/authorize",
        }

        if (
            not request.path.startswith("/api/")
            or request.path in public_paths
        ):
            return None

        auth = request.headers.get("Authorization", "")

        if not auth.startswith("Bearer "):
            return jsonify({
                "error": "Sign in is required."
            }), 401

        try:
            claims = decode_token(
                auth[7:].strip(),
                "access",
            )
        except ValueError:
            return jsonify({
                "error": "Your session has expired. Please sign in again."
            }), 401

        with db() as con:
            row = con.execute(
                "SELECT * FROM users WHERE id = %s",
                (claims["sub"],),
            ).fetchone()

        if (
            not row
            or not row["is_active"]
            or int(row["token_version"]) != int(claims.get("ver", -1))
        ):
            return jsonify({
                "error": "Your account or session is no longer active."
            }), 401

        # The database is authoritative for identity and role.
        # Never trust role or user ID supplied in a request body.
        g.current_user = SimpleNamespace(
            id=row["id"],
            email=row["email"],
            role=row["role"],
            is_active=bool(row["is_active"]),
        )

        g.token_claims = claims

        # Every /api/admin route is owner-only. A database admin role alone is
        # insufficient: the authenticated email must also match the configured
        # BOOTSTRAP_ADMIN_EMAIL. This protects routes registered by blueprints too.
        if request.path.startswith("/api/admin/"):
            configured_owner = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
            if (not configured_owner or row["role"] != "admin"
                    or str(row["email"]).strip().lower() != configured_owner):
                return jsonify({"error": "Owner administrator access is required."}), 403

        if row["role"] == "customer":
            with db() as con:
                controls = con.execute(
                    "SELECT is_banned,is_suspended,web_blocked,ban_reason,suspension_reason,web_block_reason "
                    "FROM admin_user_controls WHERE user_id=%s", (row["id"],)
                ).fetchone()
            if controls:
                if controls["is_banned"]:
                    return jsonify({"error": "This customer account is permanently banned.", "reason": controls["ban_reason"]}), 403
                if controls["is_suspended"]:
                    return jsonify({"error": "This customer account is suspended.", "reason": controls["suspension_reason"]}), 403
                if controls["web_blocked"]:
                    return jsonify({"error": "WEB access has been blocked for this customer.", "reason": controls["web_block_reason"]}), 403

        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            supplied = request.headers.get("X-CSRF-Token", "")

            if not supplied or not hmac.compare_digest(
                supplied,
                str(claims.get("csrf", "")),
            ):
                return jsonify({
                    "error": (
                        "CSRF validation failed. "
                        "Refresh your session and retry."
                    )
                }), 403

        return None

    def public_endpoint(fn):
        @wraps(fn)
        def wrapped(*args, **kwargs):
            try:
                return fn(*args, **kwargs)

            except ValueError as exc:
                return jsonify({"error": str(exc)}), 400

            except Exception:
                app.logger.exception(
                    "Authentication endpoint failed"
                )

                return jsonify({
                    "error": "The request could not be completed."
                }), 500

        return wrapped

    @app.get("/")
    def index():
        return jsonify({
            "service": APP_NAME,
            "status": "running",
            "health": "/api/health",
            "instance": os.environ.get("RENDER_SERVICE_ID", "web"),
        })

    @app.get("/api/health")
    def health():
        try:
            with db() as con:
                con.execute("SELECT 1").fetchone()

            return jsonify({
                "status": "ok",
                "service": APP_NAME,
                "database": "connected",
                "instance": os.environ.get("RENDER_SERVICE_ID", "web"),
            }), 200

        except Exception:
            app.logger.exception("Health check database failure")

            return jsonify({
                "status": "degraded",
                "service": APP_NAME,
                "database": "unavailable",
                "instance": os.environ.get("RENDER_SERVICE_ID", "web"),
            }), 503

    # Shared wave-control read APIs. All WEB deployments use the same Neon
    # database; these endpoints never choose a fallback wave and never mutate
    # authority. A blocked or unreadable authority must be visible to callers.
    def _configured_web_wave():
        raw = (os.environ.get("GS_WEB_WAVE_ID") or os.environ.get("GS_WAVE_ID") or "").strip()
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return None
        return value if value in (1, 2, 3) else None

    def _web_service_identity():
        configured_wave = _configured_web_wave()
        configured_id = os.environ.get("GS_WEB_SERVICE_ID", "").strip().upper()
        if configured_id:
            return configured_id
        if configured_wave in (1, 2, 3):
            return f"WEB{configured_wave}"
        return "UNKNOWN"

    def _wave_response_headers(response):
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.get("/api/wave/current")
    def wave_current():
        """Return the one shared authority snapshot; never infer a default wave."""
        try:
            authority = read_wave_authority()
            local_wave = _configured_web_wave()
            active_bot_pair = configured_wave_bot_pair(int(authority["active_wave"]))
            payload = {
                "ok": True,
                "bot_route": {
                    "service_id": active_bot_pair["service_id"],
                    "base_url": active_bot_pair["base_url"],
                },
                "authority": {
                    "active_wave": int(authority["active_wave"]),
                    "epoch": int(authority["epoch"]),
                    "state": str(authority["state"]),
                    "selected_provider": str(authority["selected_provider"]),
                    "provider_revision": int(authority["provider_revision"]),
                    "pending_wave": authority.get("pending_wave"),
                    "changed_at": authority.get("changed_at").isoformat()
                        if authority.get("changed_at") else None,
                },
                "routing_allowed": authority["state"] == "ACTIVE",
                "local_web": {
                    "service_id": _web_service_identity(),
                    "configured_wave": local_wave,
                    "is_active_wave_instance": (
                        local_wave is not None
                        and local_wave == int(authority["active_wave"])
                    ),
                },
            }
            return _wave_response_headers(jsonify(payload)), 200
        except Exception:
            app.logger.exception("WAVE_AUTHORITY_READ_FAILED endpoint=current")
            response = jsonify({
                "ok": False,
                "error": "Wave authority is unavailable; routing must remain blocked.",
                "routing_allowed": False,
                "authority": None,
            })
            return _wave_response_headers(response), 503

    @app.get("/api/wave/readiness")
    def wave_readiness():
        """Report this WEB instance and the stored paired readiness snapshot.

        This endpoint does not mark a BOT ready. BOT readiness must be written
        only by a later authenticated health-observation workflow.
        """
        local_wave = _configured_web_wave()
        service_id = _web_service_identity()
        try:
            authority = read_wave_authority()
            with db() as con:
                con.execute("SELECT 1").fetchone()
                stored = None
                if local_wave in (1, 2, 3):
                    stored = con.execute(
                        """SELECT wave_id, web_service_id, bot_service_id,
                                  web_ready, bot_ready, observed_at, expires_at,
                                  web_revision, bot_revision, detail,
                                  (expires_at > NOW() AND observed_at <= NOW()) AS fresh
                             FROM gs_wave_readiness WHERE wave_id = %s""",
                        (local_wave,),
                    ).fetchone()
            stored = _wave_row_dict(stored)
            identity_ok = (
                local_wave in (1, 2, 3)
                and service_id == f"WEB{local_wave}"
            )
            web_ready = bool(identity_ok)
            bot_ready = bool(
                stored
                and stored.get("bot_service_id") == f"BOT{local_wave}"
                and stored.get("bot_ready") is True
                and stored.get("fresh") is True
            )
            stored_web_ready = bool(
                stored
                and stored.get("web_service_id") == f"WEB{local_wave}"
                and stored.get("web_ready") is True
                and stored.get("fresh") is True
            )
            pair = configured_wave_bot_pair(local_wave) if local_wave in (1, 2, 3) else None
            payload = {
                "ok": True,
                "service": "WEB",
                "service_id": service_id,
                "configured_wave": local_wave,
                "paired_bot_service_id": pair["service_id"] if pair else None,
                "paired_bot_endpoint_configured": bool(pair and pair.get("base_url")),
                "identity_configured": identity_ok,
                "database_ready": True,
                "authority_state": authority["state"],
                "authority_epoch": int(authority["epoch"]),
                "local_web_ready": web_ready,
                "recorded_web_ready": stored_web_ready,
                "paired_bot_ready": bot_ready,
                "pair_ready": bool(stored_web_ready and bot_ready),
                "readiness_expires_at": stored.get("expires_at").isoformat()
                    if stored and stored.get("expires_at") else None,
            }
            status = 200 if identity_ok else 503
            return _wave_response_headers(jsonify(payload)), status
        except Exception:
            app.logger.exception("WAVE_READINESS_CHECK_FAILED")
            response = jsonify({
                "ok": False,
                "service": "WEB",
                "service_id": service_id,
                "configured_wave": local_wave,
                "paired_bot_service_id": WAVE_BOT_SERVICE_IDS.get(local_wave),
                "paired_bot_endpoint_configured": False,
                "database_ready": False,
                "local_web_ready": False,
                "paired_bot_ready": False,
                "pair_ready": False,
                "routing_allowed": False,
            })
            return _wave_response_headers(response), 503

    def _probe_and_record_wave_pair_readiness(wave_id):
        """Probe this WEB instance and its exact paired BOT, then persist a short-lived attestation."""
        if wave_id not in (1, 2, 3):
            raise WaveAuthorityError("A valid target wave is required")
        local_wave = _configured_web_wave()
        local_service = _web_service_identity()
        expected_web = f"WEB{wave_id}"
        expected_bot = f"BOT{wave_id}"
        if local_wave != wave_id or local_service != expected_web:
            raise WaveAuthorityError(
                f"Readiness must be refreshed by the paired {expected_web} deployment"
            )

        pair = configured_wave_bot_pair(wave_id)
        probe_url = pair["base_url"].rstrip("/") + "/api/v1/wave/identity"
        req = urllib.request.Request(
            probe_url,
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
                if int(getattr(response, "status", 200)) != 200:
                    raise WaveAuthorityError("Paired BOT readiness probe returned a non-200 status")
                raw = response.read(65537)
            if len(raw) > 65536:
                raise WaveAuthorityError("Paired BOT readiness response exceeded the size limit")
            payload = json.loads(raw.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise WaveAuthorityError("Paired BOT is unavailable or returned invalid readiness data") from exc

        bot_ready = bool(
            isinstance(payload, dict)
            and payload.get("ok") is True
            and payload.get("service") == "BOT"
            and payload.get("service_id") == expected_bot
            and payload.get("configured_wave") == wave_id
            and payload.get("expected_service_id") == expected_bot
            and payload.get("identity_ok") is True
            and payload.get("database_ready") is True
            and payload.get("ready") is True
            and payload.get("readiness_scope") == "BOT_API_AND_DATABASE_ONLY"
        )
        if not bot_ready:
            raise WaveAuthorityError("Paired BOT identity or database readiness check failed")

        ttl = payload.get("readiness_ttl_seconds", 45)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)):
            ttl = 45
        ttl = max(10, min(int(ttl), 90))
        detail = {
            "web_probe": "identity_and_database",
            "bot_probe": "identity_and_database",
            "bot_version": str(payload.get("bot_version") or "")[:80],
            "bot_readiness_scope": "BOT_API_AND_DATABASE_ONLY",
        }
        with db() as con:
            con.execute(
                """INSERT INTO gs_wave_readiness
                       (wave_id, web_service_id, bot_service_id,
                        web_ready, bot_ready, observed_at, expires_at,
                        web_revision, bot_revision, detail)
                   VALUES (%s, %s, %s, TRUE, TRUE, NOW(),
                           NOW() + (%s * INTERVAL '1 second'),
                           %s, %s, %s)
                   ON CONFLICT (wave_id) DO UPDATE SET
                       web_service_id = EXCLUDED.web_service_id,
                       bot_service_id = EXCLUDED.bot_service_id,
                       web_ready = TRUE,
                       bot_ready = TRUE,
                       observed_at = NOW(),
                       expires_at = EXCLUDED.expires_at,
                       web_revision = EXCLUDED.web_revision,
                       bot_revision = EXCLUDED.bot_revision,
                       detail = EXCLUDED.detail""",
                (wave_id, expected_web, expected_bot, ttl,
                 os.environ.get("RENDER_GIT_COMMIT", "")[:120],
                 str(payload.get("bot_version") or "")[:80],
                 json.dumps(detail, separators=(",", ":"))),
            )
        return {
            "wave_id": wave_id,
            "web_service_id": expected_web,
            "bot_service_id": expected_bot,
            "web_ready": True,
            "bot_ready": True,
            "readiness_ttl_seconds": ttl,
            "bot_version": detail["bot_version"],
        }

    @app.get("/api/wave/coordinator/status")
    def wave_coordinator_status():
        """Read-only operational diagnostics; never expose credentials or raw exceptions."""
        try:
            config = _wave_coordinator_configuration_report()
            with db() as con:
                row = con.execute(
                    """SELECT enabled, last_check_at, last_signal, last_action, last_error
                         FROM gs_wave_coordinator_status WHERE control_id = 1"""
                ).fetchone()
                authority_row = con.execute(
                    """SELECT active_wave, epoch, state, changed_by, block_source
                         FROM gs_wave_control WHERE control_id = 1"""
                ).fetchone()
            state = _wave_row_dict(row) or {}
            authority = _wave_row_dict(authority_row) or {}
            checked = state.get("last_check_at")
            payload = {
                "ok": True,
                "configured": bool(config["ready"]),
                "configuration": config,
                "status": "running" if state.get("enabled") else ("configuration_incomplete" if config["enabled"] else "disabled"),
                "last_check_at": checked.isoformat() if checked else None,
                "last_signal": state.get("last_signal"),
                "last_action": state.get("last_action"),
                # Stored diagnostic strings are intentionally not echoed.
                "last_error": ("verification_failed" if state.get("last_error") else None),
                "authority": {
                    "active_wave": authority.get("active_wave"),
                    "epoch": authority.get("epoch"),
                    "state": authority.get("state"),
                    "block_source": authority.get("block_source"),
                },
            }
            return _wave_response_headers(jsonify(payload)), 200
        except Exception:
            app.logger.exception("WAVE_COORDINATOR_STATUS_READ_FAILED")
            return jsonify({"ok": False, "status": "unavailable"}), 503


    # Owner-only wave authority controls. The global authentication middleware
    # requires a valid access JWT, verifies the DB-backed owner identity for all
    # /api/admin routes, and enforces the JWT-bound CSRF token for POST requests.
    # The transition helper performs readiness validation and the epoch check
    # inside the same PostgreSQL transaction as the authority update.
    @app.post("/api/admin/wave/activate")
    def admin_wave_activate():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        target_wave = data.get("target_wave")
        expected_epoch = data.get("expected_epoch")
        reason = str(data.get("reason", "")).strip()[:1000]
        if (isinstance(target_wave, bool) or not isinstance(target_wave, int)
                or target_wave not in (1, 2, 3)):
            return jsonify({"ok": False, "error": "target_wave must be 1, 2, or 3."}), 400
        if (isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int)
                or expected_epoch < 0):
            return jsonify({"ok": False, "error": "expected_epoch must be a non-negative integer."}), 400
        actor_id = str(actor.id)
        actor_label = f"{actor.email} ({actor_id})"
        try:
            current_authority = read_wave_authority()
            current_wave = int(current_authority["active_wave"])
            if target_wave < current_wave:
                return jsonify({
                    "ok": False,
                    "error": "Backward transitions are reserved for the dedicated monthly-return operation.",
                    "active_wave": current_wave,
                }), 409
            if target_wave > current_wave + 1:
                return jsonify({
                    "ok": False,
                    "error": "Wave activation must be sequential; skipping a wave is forbidden.",
                    "active_wave": current_wave,
                }), 409
            readiness_result = _probe_and_record_wave_pair_readiness(target_wave)
            result = transition_wave_authority(
                target_wave=target_wave, expected_epoch=expected_epoch,
                actor=actor_label, reason=reason,
            )
            result["readiness"] = readiness_result
            return jsonify({"ok": True, **result}), 200
        except WaveAuthorityConflict as exc:
            return jsonify({"ok": False, "error": str(exc), "reload_required": True}), 409
        except (WaveAuthorityError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc), "routing_allowed": False}), 409
        except Exception:
            app.logger.exception("OWNER_WAVE_ACTIVATION_FAILED actor_id=%s target_wave=%s", actor_id, target_wave)
            return jsonify({"ok": False, "error": "Wave activation could not be completed; authority must remain unchanged."}), 503

    @app.post("/api/admin/wave/monthly-return")
    def admin_wave_monthly_return():
        """Scheduler-compatible, owner-authenticated monthly return to Wave 1.

        The caller must use the existing owner JWT/CSRF protection. No switch
        occurs unless WEB1 probes its exact BOT1 and the atomic helper confirms
        fresh readiness and the current epoch.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        expected_epoch = data.get("expected_epoch")
        if (isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int)
                or expected_epoch < 0):
            return jsonify({"ok": False, "error": "expected_epoch must be a non-negative integer."}), 400

        actor_id = str(actor.id)
        actor_label = f"{actor.email} ({actor_id})"
        try:
            # Month marker comes from the database clock, not the caller's device.
            with db() as con:
                marker_row = con.execute(
                    "SELECT to_char(date_trunc('month', NOW()), 'YYYY-MM') AS month_key"
                ).fetchone()
                marker_data = _wave_row_dict(marker_row)
                month_key = marker_data.get("month_key") if marker_data else None
                if not month_key:
                    raise WaveAuthorityError("Database month could not be established")
                marker = f"MONTHLY_RETURN:{month_key}"
                prior = con.execute(
                    """SELECT event_id FROM gs_wave_switch_audit
                        WHERE reason = %s AND result IN ('COMMITTED', 'NOOP')
                        LIMIT 1""",
                    (marker,),
                ).fetchone()
                if prior:
                    authority_row = con.execute(
                        """SELECT active_wave, epoch, state
                             FROM gs_wave_control WHERE control_id = 1"""
                    ).fetchone()
                    authority = _wave_row_dict(authority_row)
                    if (not authority or authority.get("active_wave") not in (1, 2, 3)
                            or authority.get("state") not in ("ACTIVE", "BLOCKED")):
                        raise WaveAuthorityError("Wave authority could not be verified")
                    return jsonify({
                        "ok": True, "already_processed": True,
                        "active_wave": authority["active_wave"],
                        "epoch": authority["epoch"], "state": authority["state"],
                    }), 200

            # WEB1 alone can attest to the WEB1/BOT1 pair. If it is unavailable,
            # mismatched, or unhealthy, this raises and authority is untouched.
            readiness_result = _probe_and_record_wave_pair_readiness(1)
            result = transition_wave_authority(
                target_wave=1, expected_epoch=expected_epoch,
                actor=actor_label, reason=marker,
            )
            if not result.get("changed"):
                with db() as con:
                    con.execute(
                        """INSERT INTO gs_wave_switch_audit
                             (event_id, from_wave, to_wave, previous_epoch, new_epoch,
                              actor, result, reason)
                           VALUES (%s, 1, 1, %s, %s, %s, 'NOOP', %s)""",
                        (uuid.uuid4(), result["epoch"], result["epoch"],
                         actor_label, marker),
                    )
            result["readiness"] = readiness_result
            result["monthly_marker"] = marker
            return jsonify({"ok": True, **result}), 200
        except WaveAuthorityConflict as exc:
            return jsonify({"ok": False, "error": str(exc), "reload_required": True}), 409
        except (WaveAuthorityError, ValueError) as exc:
            return jsonify({
                "ok": False, "error": str(exc),
                "routing_allowed": False,
                "authority_unchanged": True,
            }), 409
        except Exception:
            app.logger.exception("OWNER_MONTHLY_WAVE_RETURN_FAILED actor_id=%s", actor_id)
            return jsonify({
                "ok": False,
                "error": "Monthly return could not be verified; no alternate wave was selected.",
                "routing_allowed": False,
            }), 503

    @app.post("/api/admin/wave/block")
    def admin_wave_block():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        expected_epoch = data.get("expected_epoch")
        reason = str(data.get("reason", "")).strip()[:1000]
        if (isinstance(expected_epoch, bool) or not isinstance(expected_epoch, int)
                or expected_epoch < 0):
            return jsonify({"ok": False, "error": "expected_epoch must be a non-negative integer."}), 400
        if not reason:
            return jsonify({"ok": False, "error": "A reason is required to block wave routing."}), 400
        actor_id = str(actor.id)
        actor_label = f"{actor.email} ({actor_id})"
        try:
            result = block_wave_authority(
                expected_epoch=expected_epoch, actor=actor_label, reason=reason,
            )
            return jsonify({"ok": True, **result, "routing_allowed": False}), 200
        except WaveAuthorityConflict as exc:
            return jsonify({"ok": False, "error": str(exc), "reload_required": True}), 409
        except (WaveAuthorityError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc), "routing_allowed": False}), 409
        except Exception:
            app.logger.exception("OWNER_WAVE_BLOCK_FAILED actor_id=%s", actor_id)
            return jsonify({"ok": False, "error": "Wave blocking could not be confirmed; treat routing authority as unavailable."}), 503

    # CUSTOMER REGISTRATION
    # No SMTP or email verification prerequisite.
    @app.post("/api/auth/register")
    @public_endpoint
    def register():
        data = request.get_json(silent=True) or {}

        email = str(
            data.get("email", "")
        ).strip().lower()

        password = data.get("password")

        if (
            len(email) > 254
            or "@" not in email
            or not isinstance(password, str)
            or len(password) < 8
            or len(password) > 128
        ):
            return jsonify({
                "error": (
                    "Enter a valid email and a password "
                    "of at least 8 characters."
                )
            }), 400

        if not rate_limit(
            "register:" + (request.remote_addr or "unknown"),
            8,
            3600,
        ):
            return jsonify({
                "error": "Too many registration attempts. Try again later."
            }), 429

        uid = secrets.token_hex(16)

        try:
            with db() as con:
                existing = con.execute(
                    "SELECT * FROM users WHERE email = %s",
                    (email,),
                ).fetchone()

                if existing:
                    # A previous registration may have committed while its HTTP
                    # response was lost. Recover the existing account only when
                    # the supplied password proves ownership; never create a
                    # second user or disclose whether an email exists.
                    if (
                        bool(existing.get("is_active"))
                        and check_password_hash(existing["password_hash"], password)
                    ):
                        return jsonify({
                            **issue_session(existing),
                            "registered": True,
                            "recovered": True,
                            "verification_required": False,
                            "email_verification_available": True,
                            "message": "Your existing account has been recovered successfully.",
                        }), 200
                    return jsonify({
                        "error": "An account with this email already exists. Sign in instead."
                    }), 409

                con.execute(
                    """
                    INSERT INTO users
                        (id, email, password_hash, role,
                         is_active, email_verified,
                         verify_hash, verify_expires, created_at)
                    VALUES (%s, %s, %s, 'customer',
                            TRUE, FALSE, NULL, NULL, %s)
                    """,
                    (
                        uid,
                        email,
                        generate_password_hash(password),
                        time.time(),
                    ),
                )

        except pg_errors.UniqueViolation:
            # Concurrent retry: the first request may have inserted the account
            # after this request's initial lookup. Recover only with the correct
            # password, matching the normal duplicate-email path above.
            with db() as con:
                existing = con.execute(
                    "SELECT * FROM users WHERE email = %s",
                    (email,),
                ).fetchone()
            if (
                existing
                and bool(existing.get("is_active"))
                and check_password_hash(existing["password_hash"], password)
            ):
                return jsonify({
                    **issue_session(existing),
                    "registered": True,
                    "recovered": True,
                    "verification_required": False,
                    "email_verification_available": True,
                    "message": "Your existing account has been recovered successfully.",
                }), 200
            return jsonify({
                "error": "An account with this email already exists. Sign in instead."
            }), 409

        # Do not send email here.
        # Do not delete the account because SMTP is unavailable.
        with db() as con:
            user = con.execute(
                "SELECT * FROM users WHERE id = %s",
                (uid,),
            ).fetchone()

        if not user:
            raise RuntimeError(
                "The new customer account could not be loaded."
            )

        session = issue_session(user)

        return jsonify({
            **session,
            "registered": True,
            "verification_required": False,
            "email_verification_available": True,
            "message": "Your account has been created successfully.",
        }), 201

    # OPTIONAL EMAIL VERIFICATION
    @app.post("/api/auth/verify-email")
    @public_endpoint
    def verify_email():
        data = request.get_json(silent=True) or {}

        email = str(
            data.get("email", "")
        ).strip().lower()

        code = str(
            data.get("code", "")
        ).strip()

        with db() as con:
            row = con.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,),
            ).fetchone()

            if (
                not row
                or row["email_verified"]
                or not row["verify_hash"]
                or float(row["verify_expires"] or 0) < time.time()
                or not hmac.compare_digest(
                    row["verify_hash"],
                    token_hash(code),
                )
            ):
                return jsonify({
                    "error": "The verification code is invalid or expired."
                }), 400

            con.execute(
                """
                UPDATE users
                SET email_verified = TRUE,
                    verify_hash = NULL,
                    verify_expires = NULL
                WHERE id = %s
                """,
                (row["id"],),
            )

            user = con.execute(
                "SELECT * FROM users WHERE id = %s",
                (row["id"],),
            ).fetchone()

        return jsonify(issue_session(user))

    # OPTIONAL VERIFICATION RESEND
    @app.post("/api/auth/verification/resend")
    @public_endpoint
    def resend_verification():
        email = str(
            (request.get_json(silent=True) or {}).get("email", "")
        ).strip().lower()

        with db() as con:
            row = con.execute(
                """
                SELECT * FROM users
                WHERE email = %s AND email_verified = FALSE
                """,
                (email,),
            ).fetchone()

            if not row:
                return jsonify({
                    "ok": True,
                    "message": (
                        "If verification is pending, "
                        "a new code will be sent."
                    ),
                })

            code = f"{secrets.randbelow(1000000):06d}"

            con.execute(
                """
                UPDATE users
                SET verify_hash = %s,
                    verify_expires = %s
                WHERE id = %s
                """,
                (
                    token_hash(code),
                    time.time() + VERIFY_TTL,
                    row["id"],
                ),
            )

        send_verification(email, code)

        return jsonify({"ok": True})

    # CUSTOMER AND ADMIN LOGIN
    # email_verified is deliberately not a login requirement.
    @app.post("/api/auth/login")
    @public_endpoint
    def login():
        data = request.get_json(silent=True) or {}

        email = str(
            data.get("email", "")
        ).strip().lower()

        password = data.get("password")

        bucket = (
            "login:"
            + (request.remote_addr or "unknown")
            + ":"
            + email
        )

        if not rate_limit(bucket, 10, 900):
            return jsonify({
                "error": "Too many sign-in attempts. Try again later."
            }), 429

        with db() as con:
            row = con.execute(
                "SELECT * FROM users WHERE email = %s",
                (email,),
            ).fetchone()

        if (
            not row
            or not isinstance(password, str)
            or not check_password_hash(
                row["password_hash"],
                password,
            )
        ):
            return jsonify({
                "error": "Email or password is incorrect."
            }), 401

        if not row["is_active"]:
            return jsonify({"error": "This account is disabled."}), 403

        # Enforce MFA only for the configured owner administrator. Existing
        # customer and non-owner admin sign-in behavior remains unchanged.
        if owner_is_configured_admin(row) and bool(row.get("owner_mfa_enabled")):
            supplied_mfa = str(data.get("mfa_code", "")).strip()
            if not supplied_mfa:
                return jsonify({"error": "Owner multi-factor authentication is enabled. Enter your 6-digit authenticator code or an unused recovery code."}), 401
            accepted = False
            if re.fullmatch(r"\d{6}", supplied_mfa):
                encrypted = row.get("owner_mfa_secret_enc")
                if encrypted:
                    try:
                        secret = decrypt_owner_mfa_secret(encrypted)
                        counter = verify_totp(secret, supplied_mfa)
                    except ValueError:
                        counter = None
                    if counter is not None:
                        with db() as con:
                            cur = con.execute(
                                "UPDATE users SET owner_mfa_last_counter=%s WHERE id=%s AND owner_mfa_last_counter < %s AND owner_mfa_enabled=TRUE",
                                (counter, row["id"], counter),
                            )
                            accepted = cur.rowcount == 1
            if not accepted:
                normalized_recovery = supplied_mfa.upper().replace(" ", "")
                recovery_hash = token_hash(normalized_recovery)
                with db() as con:
                    cur = con.execute(
                        "UPDATE owner_mfa_recovery_codes SET used_at=%s WHERE user_id=%s AND code_hash=%s AND used_at IS NULL",
                        (time.time(), row["id"], recovery_hash),
                    )
                    accepted = cur.rowcount == 1
            if not accepted:
                return jsonify({"error": "The authenticator or recovery code is invalid or has already been used."}), 401

        if row["role"] == "customer":
            with db() as con:
                controls = con.execute(
                    "SELECT is_banned,is_suspended,web_blocked,ban_reason,suspension_reason,web_block_reason "
                    "FROM admin_user_controls WHERE user_id=%s", (row["id"],)
                ).fetchone()
            if controls:
                if controls["is_banned"]:
                    return jsonify({"error": "This customer account is permanently banned.", "reason": controls["ban_reason"]}), 403
                if controls["is_suspended"]:
                    return jsonify({"error": "This customer account is suspended.", "reason": controls["suspension_reason"]}), 403
                if controls["web_blocked"]:
                    return jsonify({"error": "WEB access has been blocked for this customer.", "reason": controls["web_block_reason"]}), 403

        # No email_verified check here.
        return jsonify(issue_session(row))

    # REFRESH TOKEN
    # Email verification is not required.
    @app.post("/api/auth/refresh")
    @public_endpoint
    def refresh():
        data = request.get_json(silent=True) or {}

        old = str(
            data.get("refresh_token", "")
        )

        if len(old) < 32:
            return jsonify({
                "error": "A valid refresh token is required."
            }), 401

        old_hash = token_hash(old)

        with db() as con:
            token = con.execute(
                """
                SELECT * FROM refresh_tokens
                WHERE token_hash = %s AND expires_at > %s
                FOR UPDATE
                """,
                (old_hash, time.time()),
            ).fetchone()

            if not token:
                return jsonify({
                    "error": "Refresh session expired. Sign in again."
                }), 401

            user = con.execute(
                "SELECT * FROM users WHERE id = %s",
                (token["user_id"],),
            ).fetchone()

            if not user or not user["is_active"]:
                con.execute("DELETE FROM refresh_tokens WHERE token_hash = %s", (old_hash,))
                return jsonify({"error": "Account is not active."}), 401

            if user["role"] == "customer":
                controls = con.execute(
                    "SELECT is_banned,is_suspended,web_blocked FROM admin_user_controls WHERE user_id=%s",
                    (user["id"],),
                ).fetchone()
                if controls and (controls["is_banned"] or controls["is_suspended"] or controls["web_blocked"]):
                    con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (user["id"],))
                    return jsonify({"error": "This customer account is restricted. Contact support."}), 403

            # Rotate only after validating the account.
            con.execute(
                "DELETE FROM refresh_tokens WHERE token_hash = %s",
                (old_hash,),
            )

        return jsonify(issue_session(user))

    @app.post("/api/auth/logout")
    def auth_logout():
        data = request.get_json(silent=True) or {}

        refresh = str(
            data.get("refresh_token", "")
        )

        if refresh:
            with db() as con:
                con.execute(
                    """
                    DELETE FROM refresh_tokens
                    WHERE token_hash = %s
                    """,
                    (token_hash(refresh),),
                )

        return jsonify({"ok": True})

    @app.get("/api/auth/me")
    def auth_me():
        user = g.current_user

        return jsonify({
            "id": user.id,
            "email": user.email,
            "role": user.role,
        })

    @app.post("/api/auth/password/change")
    def password_change():
        data = request.get_json(silent=True) or {}

        current = data.get("current_password")
        new = data.get("new_password")

        with db() as con:
            row = con.execute(
                "SELECT * FROM users WHERE id = %s",
                (g.current_user.id,),
            ).fetchone()

            if (
                not row
                or not isinstance(current, str)
                or not check_password_hash(
                    row["password_hash"],
                    current,
                )
            ):
                return jsonify({
                    "error": "Current password is incorrect."
                }), 400

            if (
                not isinstance(new, str)
                or len(new) < 8
                or len(new) > 128
                or new == current
            ):
                return jsonify({
                    "error": (
                        "New password must be 8-128 characters "
                        "and differ from the current password."
                    )
                }), 400

            con.execute(
                """
                UPDATE users
                SET password_hash = %s,
                    token_version = token_version + 1
                WHERE id = %s
                """,
                (
                    generate_password_hash(new),
                    g.current_user.id,
                ),
            )

            con.execute(
                "DELETE FROM refresh_tokens WHERE user_id = %s",
                (g.current_user.id,),
            )

        return jsonify({
            "ok": True,
            "session_invalidated": True,
        })

    def get_current_authenticated_user():
        return getattr(g, "current_user", None)

    def get_bridge_identity():
        user = get_current_authenticated_user()

        if not user:
            return None

        return {
            "user_id": str(user.id),
            "role": user.role,
            "is_active": bool(user.is_active),
            "email": str(user.email),
        }

    # This callback is invoked only after the BOT confirms an active licence.
    # It only writes an idempotent outbox row; it never calls WhatsApp inline.
    def on_licence_activated(actor, code, activation_id, result):
        try:
            enqueue_licence_activation_notification(
                actor, code, activation_id, result
            )
        except Exception:
            # Notification persistence must not reverse a successful BOT activation.
            app.logger.exception(
                "LICENCE_ACTIVATION_NOTIFICATION_ENQUEUE_FAILED user_id=%s",
                str(actor)[:128],
            )

    # Resolve every BOT request from the single shared Neon wave authority.
    # There is deliberately no cross-wave fallback: if authority is blocked,
    # missing, or invalid, BOT traffic fails closed.
    def resolve_active_bot_route():
        authority = read_wave_authority()
        if authority.get("state") != "ACTIVE":
            raise WaveAuthorityError("BOT routing is blocked by the shared wave authority")
        wave_id = authority.get("active_wave")
        pair = configured_wave_bot_pair(wave_id)
        expected_service_id = WAVE_BOT_SERVICE_IDS.get(wave_id)
        if pair.get("service_id") != expected_service_id:
            raise WaveAuthorityError("Active wave BOT service identity does not match its pairing")
        return {
            "active_wave": wave_id,
            "epoch": authority.get("epoch"),
            "state": authority.get("state"),
            "service_id": pair.get("service_id"),
            "base_url": pair.get("base_url"),
        }

    # Preserve signed WEB/BOT authentication, licence callback, and admin
    # behavior while making both customer and admin BOT calls wave-authoritative.
    active_bot_route = resolve_active_bot_route
    app.register_blueprint(
        create_blueprint(
            get_bridge_identity,
            bridge=BotBridge(timeout=BOT_REQUEST_TIMEOUT_SECONDS,
                             route_resolver=active_bot_route),
            on_licence_activated=on_licence_activated,
        )
    )
    # Reuse the exact same active-wave route resolver for owner-only controls.
    bot_admin_client = BotBridge(timeout=BOT_REQUEST_TIMEOUT_SECONDS,
                                 route_resolver=active_bot_route)

    # Admin-only notification controls. The global auth/CSRF middleware above
    # protects these routes; authorization is checked against the DB-backed role.
    def require_admin_user():
        user = getattr(g, "current_user", None)
        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        if (not user or user.role != "admin" or not owner_email
                or str(user.email).strip().lower() != owner_email):
            return jsonify({"error": "Owner administrator access is required."}), 403
        return None


    # Customer-owned MetaApi account provisioning. The platform uses one
    # Render-held master token, while each customer receives a separate MetaApi
    # account ID. Broker passwords are encrypted at rest and never returned.
    def metaapi_account_public_row(row):
        return {
            "id": str(row["id"]),
            "mt5_login": str(row["mt5_login"]),
            "broker_server": str(row["broker_server"]),
            "platform": str(row.get("metaapi_platform") or "mt5"),
            "metaapi_account_id": row.get("metaapi_account_id"),
            "provisioning_state": str(row["provisioning_state"]),
            "metaapi_state": row.get("metaapi_state"),
            "connection_status": row.get("metaapi_connection_status"),
            "last_error": row.get("metaapi_last_error"),
            "next_poll_at": row.get("metaapi_next_poll_at"),
            "last_checked_at": row.get("metaapi_last_checked_at"),
            "health_status": row.get("metaapi_health_status") or "UNKNOWN",
            "health_error": row.get("metaapi_health_error"),
            "terminal_sync_status": row.get("metaapi_terminal_sync_status") or "NOT_SYNCED",
            "terminal_snapshot_at": row.get("metaapi_terminal_snapshot_at"),
            "created_at": row.get("created_at"),
            "updated_at": row.get("updated_at"),
        }

    def run_metaapi_provisioning(account_row):
        """Create or poll a MetaApi account using its persisted transaction ID."""
        account_id = str(account_row["id"])
        tx_id = str(account_row.get("metaapi_transaction_id") or "")
        if not tx_id:
            raise RuntimeError("MetaApi provisioning transaction identity is missing")
        password = _metaapi_decrypt(account_row["metaapi_password_enc"])
        payload = {
            "name": f"GoldScalper-{str(account_row['user_id'])[:8]}-{str(account_row['mt5_login'])[-6:]}",
            "type": "cloud-g2",
            "login": str(account_row["mt5_login"]),
            "password": password,
            "server": str(account_row["broker_server"]),
            "platform": "mt5",
            "magic": int(os.environ.get("METAAPI_MAGIC", "731001")),
            "quoteStreamingIntervalInSeconds": 2.5,
        }
        if METAAPI_REGION:
            payload["region"] = METAAPI_REGION

        try:
            status, result, retry_after = _metaapi_request(
                "POST", "/users/current/accounts", payload, tx_id
            )
            remote_id = result.get("id")
            remote_state = str(result.get("state") or "").upper() or None
            now = time.time()
            if status == 201 and remote_id:
                provisioning_state = (
                    "DEPLOYED" if remote_state == "DEPLOYED"
                    else "DEPLOYING" if remote_state in ("DEPLOYING", "CREATED")
                    else "PENDING"
                )
                with db() as con:
                    con.execute(
                        """UPDATE execution_provider_accounts
                              SET metaapi_account_id=%s, provisioning_state=%s,
                                  metaapi_state=%s, metaapi_connection_status=NULL,
                                  metaapi_next_poll_at=NULL,
                                  metaapi_last_error=NULL, metaapi_last_checked_at=%s,
                                  updated_at=%s
                            WHERE id=%s AND user_id=%s""",
                        (str(remote_id), provisioning_state, remote_state, now, now,
                         account_id, str(account_row["user_id"])),
                    )
                    con.execute(
                        """INSERT INTO execution_provider_account_events
                           (id,account_id,user_id,event_type,details,created_at)
                           VALUES(%s,%s,%s,%s,%s::jsonb,%s)""",
                        (secrets.token_hex(16), account_id, str(account_row["user_id"]),
                         "METAAPI_ACCOUNT_CREATED",
                         json.dumps({"remote_state": remote_state, "http_status": status}),
                         now),
                    )
                return provisioning_state, remote_state, None, 200

            # MetaApi uses 202 while automatic broker/server detection is
            # processing. Re-submit the same transaction-id after Retry-After.
            delay = max(10, min(int(retry_after or 60), 900))
            with db() as con:
                con.execute(
                    """UPDATE execution_provider_accounts
                          SET provisioning_state='PENDING', metaapi_state=%s,
                              metaapi_next_poll_at=%s, metaapi_last_error=NULL,
                              metaapi_last_checked_at=%s, updated_at=%s
                        WHERE id=%s AND user_id=%s""",
                    (remote_state or "PROCESSING", now + delay, now, now,
                     account_id, str(account_row["user_id"])),
                )
                con.execute(
                    """INSERT INTO execution_provider_account_events
                       (id,account_id,user_id,event_type,details,created_at)
                       VALUES(%s,%s,%s,%s,%s::jsonb,%s)""",
                    (secrets.token_hex(16), account_id, str(account_row["user_id"]),
                     "METAAPI_PROVISIONING_PENDING",
                     json.dumps({"http_status": status, "retry_after_seconds": delay}),
                     now),
                )
            return "PENDING", remote_state or "PROCESSING", None, 202

        except MetaApiProvisioningError as exc:
            now = time.time()
            if exc.status_code in (429, 500, 502, 503, 504):
                delay = max(15, min(int(exc.retry_after or 60), 900))
                state = "PENDING"
                next_poll = now + delay
            else:
                state = "FAILED"
                next_poll = None
                delay = None
            with db() as con:
                con.execute(
                    """UPDATE execution_provider_accounts
                          SET provisioning_state=%s, metaapi_state=%s,
                              metaapi_next_poll_at=%s, metaapi_last_error=%s,
                              metaapi_last_checked_at=%s, updated_at=%s
                        WHERE id=%s AND user_id=%s""",
                    (state, exc.code, next_poll, exc.code, now, now,
                     account_id, str(account_row["user_id"])),
                )
                con.execute(
                    """INSERT INTO execution_provider_account_events
                       (id,account_id,user_id,event_type,details,created_at)
                       VALUES(%s,%s,%s,%s,%s::jsonb,%s)""",
                    (secrets.token_hex(16), account_id, str(account_row["user_id"]),
                     "METAAPI_PROVISIONING_ERROR",
                     json.dumps({"error_code": exc.code, "http_status": exc.status_code}),
                     now),
                )
            return state, exc.code, exc.code, 202 if state == "PENDING" else 422

    @app.get("/api/metaapi/accounts")
    def customer_metaapi_accounts():
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        with db() as con:
            rows = con.execute(
                """SELECT id,user_id,mt5_login,broker_server,metaapi_platform,
                          metaapi_account_id,provisioning_state,metaapi_state,
                          metaapi_connection_status,metaapi_last_error,metaapi_next_poll_at,
                          metaapi_last_checked_at,metaapi_health_status,metaapi_health_error,
                          metaapi_terminal_sync_status,metaapi_terminal_snapshot_at,
                          created_at,updated_at
                     FROM execution_provider_accounts
                    WHERE user_id=%s AND ownership_state='OWNED'
                    ORDER BY created_at DESC LIMIT 100""",
                (str(user.id),),
            ).fetchall()
        return jsonify({"ok": True, "accounts": [metaapi_account_public_row(row) for row in rows]})

    @app.post("/api/metaapi/accounts")
    def customer_metaapi_account_create():
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        if not METAAPI_MASTER_TOKEN:
            return jsonify({"ok": False, "error": "The platform MetaApi master token is not configured in Render."}), 503
        try:
            _metaapi_fernet()
        except RuntimeError:
            return jsonify({"ok": False, "error": "Secure MetaApi credential storage is not configured in Render."}), 503

        if not rate_limit("metaapi-create:" + str(user.id), 5, 3600):
            return jsonify({"ok": False, "error": "Too many MetaApi account provisioning attempts. Try again later."}), 429
        data = request.get_json(silent=True) or {}
        login = str(data.get("login") or "").strip()
        server = str(data.get("server") or "").strip()
        password = data.get("password")
        if (not login.isdigit() or len(login) > 32 or not server
                or len(server) > 160 or not isinstance(password, str)
                or not password or len(password) > 256):
            return jsonify({"ok": False, "error": "Provide a numeric MT5 login, broker server name and valid MT5 password."}), 400

        now = time.time()
        account_row = None
        try:
            with db() as con:
                row = con.execute(
                    """SELECT * FROM execution_provider_accounts
                        WHERE user_id=%s AND LOWER(BTRIM(mt5_login))=LOWER(BTRIM(%s))
                          AND LOWER(BTRIM(broker_server))=LOWER(BTRIM(%s))
                        FOR UPDATE""",
                    (str(user.id), login, server),
                ).fetchone()
                if row:
                    if row["ownership_state"] != "OWNED":
                        return jsonify({"ok": False, "error": "This MT5 account is quarantined for ownership review."}), 409
                    if row.get("metaapi_account_id"):
                        return jsonify({"ok": True, "already_provisioned": True,
                                        "account": metaapi_account_public_row(row)}), 200
                    if row["provisioning_state"] == "PENDING":
                        if row.get("metaapi_next_poll_at") and float(row["metaapi_next_poll_at"]) > now:
                            return jsonify({"ok": True, "pending": True,
                                            "retry_after": max(1, int(row["metaapi_next_poll_at"] - now)),
                                            "account": metaapi_account_public_row(row)}), 202
                        account_row = dict(row)
                    else:
                        # A terminal provisioning failure can be retried by
                        # the same owner with a fresh transaction ID.
                        con.execute(
                            """UPDATE execution_provider_accounts
                                  SET metaapi_password_enc=%s, metaapi_transaction_id=%s,
                                      provisioning_state='PENDING', metaapi_state='QUEUED',
                                      metaapi_next_poll_at=NULL, metaapi_last_error=NULL,
                                      updated_at=%s
                                WHERE id=%s AND user_id=%s""",
                            (_metaapi_encrypt(password), uuid.uuid4().hex, now,
                             str(row["id"]), str(user.id)),
                        )
                        account_row = dict(row)
                        account_row.update({
                            "metaapi_password_enc": _metaapi_encrypt(password),
                            "metaapi_transaction_id": None,
                        })
                        account_row["metaapi_transaction_id"] = con.execute(
                            "SELECT metaapi_transaction_id FROM execution_provider_accounts WHERE id=%s",
                            (str(row["id"]),),
                        ).fetchone()["metaapi_transaction_id"]
                else:
                    account_id = secrets.token_hex(16)
                    transaction_id = uuid.uuid4().hex
                    con.execute(
                        """INSERT INTO execution_provider_accounts
                           (id,user_id,mt5_login,broker_server,metaapi_platform,
                            provisioning_state,metaapi_state,metaapi_password_enc,
                            metaapi_transaction_id,created_at,updated_at,
                            ownership_state,ownership_verified_at)
                           VALUES(%s,%s,%s,%s,'mt5','PENDING','QUEUED',%s,%s,%s,%s,'OWNED',%s)""",
                        (account_id, str(user.id), login, server,
                         _metaapi_encrypt(password), transaction_id, now, now, now),
                    )
                    account_row = {
                        "id": account_id, "user_id": str(user.id),
                        "mt5_login": login, "broker_server": server,
                        "metaapi_platform": "mt5", "metaapi_password_enc": _metaapi_encrypt(password),
                        "metaapi_transaction_id": transaction_id,
                        "provisioning_state": "PENDING",
                    }
                    con.execute(
                        """INSERT INTO execution_provider_account_events
                           (id,account_id,user_id,event_type,details,created_at)
                           VALUES(%s,%s,%s,'METAAPI_PROVISIONING_REQUESTED','{}'::jsonb,%s)""",
                        (secrets.token_hex(16), account_id, str(user.id), now),
                    )
        except pg_errors.UniqueViolation:
            return jsonify({"ok": False, "error": "This MT5 broker account is already registered to another platform customer."}), 409
        except Exception:
            app.logger.exception("METAAPI_ACCOUNT_REGISTRATION_FAILED user_id=%s", str(user.id))
            return jsonify({"ok": False, "error": "The MetaApi account registration could not be safely prepared."}), 503

        # Creating a MetaApi account starts its cloud API server and can incur
        # usage charges. Keep credentials encrypted and queued while Connector
        # remains the authoritative provider; only provision when MetaApi is
        # selected by the shared wave/provider authority.
        try:
            current_authority = read_wave_authority()
        except Exception:
            current_authority = None
        if (not current_authority
                or current_authority.get("state") != "ACTIVE"
                or current_authority.get("selected_provider") != "metaapi"):
            with db() as con:
                con.execute(
                    """UPDATE execution_provider_accounts
                          SET provisioning_state='NOT_PROVISIONED',
                              metaapi_state='QUEUED_PROVIDER_INACTIVE',
                              metaapi_next_poll_at=NULL, updated_at=%s
                        WHERE id=%s AND user_id=%s AND metaapi_account_id IS NULL""",
                    (time.time(), str(account_row["id"]), str(user.id)),
                )
                queued = con.execute(
                    """SELECT id,user_id,mt5_login,broker_server,metaapi_platform,
                              metaapi_account_id,provisioning_state,metaapi_state,
                              metaapi_last_error,metaapi_next_poll_at,
                              metaapi_last_checked_at,created_at,updated_at
                         FROM execution_provider_accounts WHERE id=%s AND user_id=%s""",
                    (str(account_row["id"]), str(user.id)),
                ).fetchone()
            return jsonify({
                "ok": True, "pending": True, "queued": True,
                "message": "Account details are securely queued. MetaApi provisioning starts only when MetaApi is the active provider.",
                "account": metaapi_account_public_row(queued),
            }), 202

        try:
            state, remote_state, error_code, http_status = run_metaapi_provisioning(account_row)
            with db() as con:
                refreshed = con.execute(
                    """SELECT id,user_id,mt5_login,broker_server,metaapi_platform,
                              metaapi_account_id,provisioning_state,metaapi_state,
                              metaapi_last_error,metaapi_next_poll_at,
                              metaapi_last_checked_at,created_at,updated_at
                         FROM execution_provider_accounts WHERE id=%s AND user_id=%s""",
                    (str(account_row["id"]), str(user.id)),
                ).fetchone()
            return jsonify({"ok": state != "FAILED", "pending": state in ("PENDING", "DEPLOYING"),
                            "error_code": error_code,
                            "account": metaapi_account_public_row(refreshed)}), http_status
        except Exception:
            app.logger.exception("METAAPI_ACCOUNT_PROVISIONING_UNEXPECTED user_id=%s", str(user.id))
            return jsonify({"ok": False, "error": "MetaApi provisioning could not be confirmed. The same transaction will be safely reconciled on retry."}), 503


    @app.post("/api/metaapi/accounts/<account_id>/refresh")
    def customer_metaapi_account_refresh(account_id):
        """Refresh one customer's MetaApi status and terminal snapshot on demand."""
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        with db() as con:
            row = con.execute(
                """SELECT * FROM execution_provider_accounts
                    WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                (str(account_id), str(user.id)),
            ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "The requested customer account was not found."}), 404
        if not rate_limit("metaapi-terminal-refresh:" + str(user.id), 6, 3600):
            return jsonify({"ok": False, "error": "Terminal refresh limit reached. Try again later to protect MetaApi API credits."}), 429
        if not row.get("metaapi_account_id"):
            return jsonify({"ok": True, "account": metaapi_account_public_row(row),
                            "message": "No MetaApi account ID has been assigned yet."}), 200
        if not METAAPI_MASTER_TOKEN:
            return jsonify({"ok": False, "error": "The platform MetaApi master token is not configured in Render."}), 503
        try:
            remote_path = "/users/current/accounts/" + __import__("urllib.parse", fromlist=["quote"]).quote(str(row["metaapi_account_id"]), safe="")
            status, remote, _ = _metaapi_request("GET", remote_path)
            if status != 200 or not isinstance(remote, dict):
                return jsonify({"ok": False, "error": "MetaApi returned an invalid account status response."}), 502
            remote_state = str(remote.get("state") or "UNKNOWN").upper()
            connection_status = str(remote.get("connectionStatus") or "UNKNOWN").upper()
            state_map = {"DEPLOYED": "DEPLOYED", "DEPLOYING": "DEPLOYING", "UNDEPLOYED": "UNDEPLOYED", "DRAFT": "PENDING", "FAILED": "FAILED"}
            local_state = state_map.get(remote_state, "PENDING")
            now = time.time()
            health_status = "NOT_READY"
            sync_status = "NOT_SYNCED"
            health_error = None
            account_information = row.get("metaapi_account_information") or {}
            positions = row.get("metaapi_positions") or []
            orders = row.get("metaapi_orders") or []
            history_deals = []
            history_orders = []
            terminal_error_code = None

            # A terminal snapshot is only queried when MetaApi is actually the
            # shared provider and the account's API server is connected. This
            # avoids spending CPU credits for inactive provider accounts.
            try:
                authority = read_wave_authority()
            except Exception:
                authority = None
            provider_active = bool(
                authority and authority.get("state") == "ACTIVE"
                and authority.get("selected_provider") == "metaapi"
            )
            if remote_state == "DEPLOYED" and connection_status == "CONNECTED" and provider_active:
                from urllib.parse import quote
                encoded_id = quote(str(row["metaapi_account_id"]), safe="")
                try:
                    account_information = _metaapi_terminal_request(
                        f"/users/current/accounts/{encoded_id}/account-information", True
                    )
                    positions = _metaapi_terminal_request(
                        f"/users/current/accounts/{encoded_id}/positions", False
                    )
                    orders = _metaapi_terminal_request(
                        f"/users/current/accounts/{encoded_id}/orders", False
                    )
                    # Keep the historical query bounded to the preceding 24h.
                    # This is evidence collection, not trade-fill inference.
                    history_deals = _metaapi_history_request(row["metaapi_account_id"], "history-deals", now - 86400, now)
                    history_orders = _metaapi_history_request(row["metaapi_account_id"], "history-orders", now - 86400, now)
                    if not isinstance(account_information, dict) or not isinstance(positions, list) or not isinstance(orders, list):
                        raise MetaApiProvisioningError(502, "METAAPI_INVALID_TERMINAL_SNAPSHOT")
                    health_status = "HEALTHY"
                    sync_status = "SYNCHRONIZED"
                except MetaApiProvisioningError as exc:
                    terminal_error_code = exc.code
                    health_status = "DEGRADED"
                    sync_status = "SYNC_FAILED"
                    health_error = exc.code
                except Exception:
                    terminal_error_code = "METAAPI_TERMINAL_UNAVAILABLE"
                    health_status = "DEGRADED"
                    sync_status = "SYNC_FAILED"
                    health_error = terminal_error_code
            elif remote_state == "DEPLOYED" and connection_status == "CONNECTED":
                health_status = "CONNECTED_NOT_SELECTED"
                sync_status = "NOT_REFRESHED_INACTIVE_PROVIDER"
            elif remote_state == "DEPLOYED":
                health_status = "BROKER_DISCONNECTED"
                sync_status = "NOT_SYNCHRONIZED"
                health_error = "BROKER_CONNECTION_NOT_CONNECTED"
            elif remote_state in ("DEPLOYING", "CREATED"):
                health_status = "DEPLOYING"
                sync_status = "WAITING_FOR_DEPLOYMENT"
            elif remote_state == "UNDEPLOYED":
                health_status = "UNDEPLOYED"
                sync_status = "NOT_DEPLOYED"
            else:
                health_status = "UNAVAILABLE"
                sync_status = "NOT_SYNCHRONIZED"

            with db() as con:
                con.execute(
                    """UPDATE execution_provider_accounts
                          SET provisioning_state=%s, metaapi_state=%s,
                              metaapi_connection_status=%s, metaapi_last_error=%s,
                              metaapi_health_status=%s, metaapi_health_error=%s,
                              metaapi_terminal_sync_status=%s,
                              metaapi_terminal_snapshot_at=%s,
                              metaapi_account_information=%s::jsonb,
                              metaapi_positions=%s::jsonb, metaapi_orders=%s::jsonb,
                              metaapi_last_checked_at=%s, updated_at=%s
                        WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                    (local_state, remote_state, connection_status,
                     terminal_error_code, health_status, health_error, sync_status,
                     now if sync_status == "SYNCHRONIZED" else row.get("metaapi_terminal_snapshot_at"),
                     json.dumps(account_information, separators=(",", ":")),
                     json.dumps(positions, separators=(",", ":")),
                     json.dumps(orders, separators=(",", ":")),
                     now, now, str(account_id), str(user.id)),
                )
                reconciliation_summary = {"observed": 0, "unresolved": 0, "ambiguous": 0}
                if sync_status == "SYNCHRONIZED":
                    reconciliation_summary = _reconcile_metaapi_trade_observation(
                        con, {"id": str(account_id), "user_id": str(user.id)},
                        positions, orders, now)
                    for resource_type, records in (("PENDING_ORDER", orders), ("DEAL", history_deals), ("HISTORY_ORDER", history_orders)):
                        for record in records:
                            reference = str(record.get("id") or record.get("ticket") or "")[:128]
                            if not reference:
                                continue
                            canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
                            digest = hashlib.sha256(canonical.encode()).hexdigest()
                            con.execute("""INSERT INTO metaapi_broker_history_observations
                                (id,account_id,user_id,resource_type,broker_reference,observed_at,record_sha256,record_json,created_at)
                                VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) ON CONFLICT DO NOTHING""",
                                (secrets.token_hex(16), str(account_id), str(user.id), resource_type,
                                 reference, now, digest, canonical, now))
                refreshed = con.execute(
                    """SELECT * FROM execution_provider_accounts
                         WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                    (str(account_id), str(user.id)),
                ).fetchone()
                con.execute(
                    """INSERT INTO execution_provider_account_events
                       (id,account_id,user_id,event_type,details,created_at)
                       VALUES(%s,%s,%s,'METAAPI_TERMINAL_HEALTH_REFRESHED',%s::jsonb,%s)""",
                    (secrets.token_hex(16), str(account_id), str(user.id),
                     json.dumps({"state": remote_state, "connection_status": connection_status,
                                 "health_status": health_status, "terminal_sync_status": sync_status,
                                 "positions_count": len(positions), "orders_count": len(orders),
                                 "error_code": terminal_error_code}), now),
                )
            bot_snapshot_handoff = {"status": "not_sent", "reason": "METAAPI_NOT_SELECTED"}
            if sync_status == "SYNCHRONIZED" and provider_active:
                try:
                    bot_snapshot_handoff = _push_metaapi_positions_to_bot(
                        str(user.id), {"mt5_login": row["mt5_login"],
                                       "broker_server": row["broker_server"],
                                       "metaapi_account_id": row["metaapi_account_id"]},
                        positions, now, authority, orders=orders, deals=history_deals,
                        history_orders=history_orders)
                except Exception:
                    app.logger.exception("METAAPI_BOT_SNAPSHOT_HANDOFF_FAILED user_id=%s", str(user.id))
                    bot_snapshot_handoff = {"status": "failed", "reason": "SNAPSHOT_NORMALIZATION_OR_HANDOFF_FAILED"}
            return jsonify({"ok": True, "account": metaapi_account_public_row(refreshed),
                            "bot_snapshot_handoff": bot_snapshot_handoff,
                            "terminal": {"account_information": account_information,
                                         "positions": positions, "orders": orders,
                                         "history_deals": history_deals, "history_orders": history_orders,
                                         "health_status": health_status,
                                         "sync_status": sync_status,
                                         "snapshot_at": now if sync_status == "SYNCHRONIZED" else None,
                                         "trade_reconciliation": reconciliation_summary},
                            "terminal_error_code": terminal_error_code}), 200
        except MetaApiProvisioningError as exc:
            return jsonify({"ok": False, "error_code": exc.code,
                            "error": "MetaApi account status could not be refreshed."}), 502
        except Exception:
            app.logger.exception("METAAPI_ACCOUNT_STATUS_REFRESH_FAILED user_id=%s", str(user.id))
            return jsonify({"ok": False, "error": "MetaApi account status could not be refreshed."}), 503

    @app.get("/api/metaapi/accounts/<account_id>/terminal")
    def customer_metaapi_account_terminal(account_id):
        """Return only the authenticated customer's last cached terminal snapshot."""
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        with db() as con:
            row = con.execute(
                """SELECT metaapi_account_information, metaapi_positions, metaapi_orders,
                          metaapi_health_status, metaapi_health_error,
                          metaapi_terminal_sync_status, metaapi_terminal_snapshot_at,
                          metaapi_state, metaapi_connection_status
                     FROM execution_provider_accounts
                    WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                (str(account_id), str(user.id)),
            ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "The requested customer account was not found."}), 404
        with db() as con:
            recon_rows = con.execute(
                """SELECT r.trade_id,r.observation_at,r.reconciliation_status,
                          r.matched_order_id,r.matched_position_id,r.evidence_json
                     FROM metaapi_trade_reconciliations r
                    WHERE r.account_id=%s AND r.user_id=%s
                    ORDER BY r.observation_at DESC LIMIT 100""",
                (str(account_id), str(user.id)),
            ).fetchall()
        return jsonify({
            "ok": True,
            "terminal": {
                "account_information": row.get("metaapi_account_information") or {},
                "positions": row.get("metaapi_positions") or [],
                "orders": row.get("metaapi_orders") or [],
                "health_status": row.get("metaapi_health_status") or "UNKNOWN",
                "health_error": row.get("metaapi_health_error"),
                "sync_status": row.get("metaapi_terminal_sync_status") or "NOT_SYNCED",
                "snapshot_at": row.get("metaapi_terminal_snapshot_at"),
                "account_state": row.get("metaapi_state"),
                "connection_status": row.get("metaapi_connection_status"),
                "trade_reconciliations": [
                    {"trade_id": item["trade_id"], "observed_at": item["observation_at"],
                     "status": item["reconciliation_status"],
                     "matched_order_id": item.get("matched_order_id"),
                     "matched_position_id": item.get("matched_position_id"),
                     "evidence": item.get("evidence_json") or {}}
                    for item in recon_rows
                ],
            }
        }), 200

    @app.post("/api/metaapi/accounts/<account_id>/trade")
    def customer_metaapi_trade(account_id):
        """One-shot customer-owned MetaApi execution adapter.

        This adapter is intentionally gated off by default until BOT dispatch,
        provider ownership handover and broker reconciliation are accepted.
        Ambiguous submissions are journaled UNKNOWN and are never resent.
        """
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        if not METAAPI_TRADE_EXECUTION_ENABLED:
            return jsonify({"ok": False, "error": "MetaApi execution adapter is installed but disabled pending end-to-end provider acceptance."}), 423
        if not rate_limit("metaapi-trade:" + str(user.id), 30, 60):
            return jsonify({"ok": False, "error": "MetaApi trade request rate limit reached."}), 429
        from urllib.parse import urlsplit
        client_api = urlsplit(METAAPI_CLIENT_API_URL)
        if (not METAAPI_MASTER_TOKEN or client_api.scheme != "https" or not client_api.hostname
                or client_api.username or client_api.password or client_api.query or client_api.fragment
                or client_api.path not in ("", "/")):
            return jsonify({"ok": False, "error": "Central MetaApi client API configuration is incomplete or invalid."}), 503
        try:
            authority = read_wave_authority()
        except Exception:
            return jsonify({"ok": False, "error": "Shared execution authority is unavailable; trading is blocked."}), 503
        if authority.get("state") != "ACTIVE" or authority.get("selected_provider") != "metaapi":
            return jsonify({"ok": False, "error": "MetaApi is not the active authoritative provider."}), 423
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "error": "A JSON trade request is required."}), 400
        idem = str(request.headers.get("Idempotency-Key") or body.get("idempotency_key") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._:-]{16,200}", idem):
            return jsonify({"ok": False, "error": "A unique Idempotency-Key of at least 16 characters is required."}), 400
        action_type = str(body.get("action_type") or "").upper()
        source_payload = body.get("payload")
        try:
            trade_payload = _metaapi_trade_payload(action_type, source_payload, idem)
        except (TypeError, ValueError) as exc:
            return jsonify({"ok": False, "error": str(exc)}), 400
        try:
            volume = trade_payload.get("volume")
            if volume is not None and volume > METAAPI_TRADE_MAX_VOLUME:
                return jsonify({"ok": False, "error": "Requested volume exceeds the configured platform safety ceiling."}), 400
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "Invalid configured trade-volume ceiling."}), 503
        now = time.time()
        payload_wire = json.dumps(trade_payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        payload_hash = hashlib.sha256(payload_wire.encode("utf-8")).hexdigest()
        with db() as con:
            account = con.execute(
                """SELECT * FROM execution_provider_accounts
                     WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                (str(account_id), str(user.id)),
            ).fetchone()
            if not account:
                return jsonify({"ok": False, "error": "The MetaApi account was not found for this customer."}), 404
            if (not account.get("metaapi_account_id") or account.get("provisioning_state") != "DEPLOYED"
                    or account.get("metaapi_state") != "DEPLOYED"
                    or account.get("metaapi_connection_status") != "CONNECTED"
                    or account.get("metaapi_health_status") != "HEALTHY"
                    or account.get("metaapi_terminal_sync_status") != "SYNCHRONIZED"
                    or not account.get("metaapi_terminal_snapshot_at")
                    or now - float(account.get("metaapi_terminal_snapshot_at") or 0) > METAAPI_TRADE_MAX_AGE_SECONDS):
                return jsonify({"ok": False, "error": "The customer MetaApi terminal is not freshly synchronized and healthy."}), 409
            prior = con.execute(
                "SELECT * FROM metaapi_trade_requests WHERE account_id=%s AND idempotency_key=%s",
                (str(account_id), idem),
            ).fetchone()
            if prior:
                if not hmac.compare_digest(str(prior.get("payload_sha256") or ""), payload_hash):
                    return jsonify({"ok": False, "error": "Idempotency key was already used for a different trade."}), 409
                return jsonify({"ok": True, "trade": {"id": prior["id"], "status": prior["status"],
                    "result": prior.get("response_json") or {}, "error_code": prior.get("error_code"),
                    "replayed": True}}), 200 if prior["status"] in ("CONFIRMED", "REJECTED") else 202
            unresolved = con.execute(
                "SELECT id,status FROM metaapi_trade_requests WHERE account_id=%s AND status IN ('SUBMITTING','UNKNOWN') ORDER BY created_at LIMIT 1",
                (str(account_id),),
            ).fetchone()
            if unresolved:
                return jsonify({"ok": False, "error": "This account has an unresolved MetaApi trade outcome; new trades are blocked until broker reconciliation.",
                                "unresolved_trade_id": unresolved["id"], "status": unresolved["status"]}), 409
            if not METAAPI_MASTER_TOKEN:
                return jsonify({"ok": False, "error": "The central MetaApi token is not configured in Render."}), 503
            journal_id = secrets.token_hex(16)
            inserted = con.execute(
                """INSERT INTO metaapi_trade_requests
                   (id,account_id,user_id,idempotency_key,payload_sha256,action_type,status,
                    request_json,response_json,error_code,created_at,updated_at)
                   VALUES(%s,%s,%s,%s,%s,%s,'SUBMITTING',%s::jsonb,'{}'::jsonb,NULL,%s,%s)
                   ON CONFLICT (account_id,idempotency_key) DO NOTHING RETURNING id""",
                (journal_id, str(account_id), str(user.id), idem, payload_hash, action_type,
                 payload_wire, now, now),
            ).fetchone()
            if not inserted:
                raced = con.execute(
                    "SELECT * FROM metaapi_trade_requests WHERE account_id=%s AND idempotency_key=%s",
                    (str(account_id), idem),
                ).fetchone()
                if raced and not hmac.compare_digest(str(raced.get("payload_sha256") or ""), payload_hash):
                    return jsonify({"ok": False, "error": "Idempotency key was concurrently used for a different trade."}), 409
                if not raced:
                    active = con.execute(
                        "SELECT id,status FROM metaapi_trade_requests WHERE account_id=%s AND status IN ('SUBMITTING','UNKNOWN') ORDER BY created_at LIMIT 1",
                        (str(account_id),),
                    ).fetchone()
                    return jsonify({"ok": False, "error": "Another unresolved trade already fences this account.",
                                    "unresolved_trade_id": active["id"] if active else None,
                                    "status": active["status"] if active else "UNKNOWN"}), 409
                return jsonify({"ok": True, "trade": {"id": raced["id"], "status": raced["status"],
                    "result": raced.get("response_json") or {}, "error_code": raced.get("error_code"),
                    "replayed": True}}), 200 if raced["status"] in ("CONFIRMED", "REJECTED") else 202
        # Re-read authority immediately before the irreversible broker request.
        try:
            latest = read_wave_authority()
            if (latest.get("state") != "ACTIVE" or latest.get("selected_provider") != "metaapi"
                    or latest.get("epoch") != authority.get("epoch")
                    or latest.get("provider_revision") != authority.get("provider_revision")):
                raise RuntimeError("EXECUTION_AUTHORITY_CHANGED")
            status, result = _metaapi_trade_request(account["metaapi_account_id"], trade_payload)
            trade_status = "CONFIRMED" if result.get("accepted") else "REJECTED"
            error_code = None if result.get("accepted") else "BROKER_REJECTED"
        except MetaApiTradeOutcomeUnknown:
            trade_status, result, error_code = "UNKNOWN", {}, "METAAPI_TRADE_OUTCOME_UNKNOWN"
        except MetaApiProvisioningError as exc:
            trade_status, result, error_code = "REJECTED", {}, exc.code
        except Exception as exc:
            # If no request was sent because authority changed, it is safe to
            # mark rejected. Other unexpected failures after submission are
            # conservatively UNKNOWN and must be reconciled, not retried.
            code = str(exc) if str(exc) == "EXECUTION_AUTHORITY_CHANGED" else "METAAPI_TRADE_ADAPTER_ERROR"
            trade_status, result, error_code = ("REJECTED" if code == "EXECUTION_AUTHORITY_CHANGED" else "UNKNOWN"), {}, code
        with db() as con:
            con.execute(
                """UPDATE metaapi_trade_requests SET status=%s,response_json=%s::jsonb,
                          error_code=%s,updated_at=%s WHERE id=%s AND status='SUBMITTING'""",
                (trade_status, json.dumps(result, separators=(",", ":")), error_code, time.time(), journal_id),
            )
            con.execute(
                """INSERT INTO execution_provider_account_events
                   (id,account_id,user_id,event_type,details,created_at)
                   VALUES(%s,%s,%s,%s,%s::jsonb,%s)""",
                (secrets.token_hex(16), str(account_id), str(user.id), "METAAPI_TRADE_" + trade_status,
                 json.dumps({"trade_id": journal_id, "action_type": action_type,
                             "error_code": error_code, "result": result}, separators=(",", ":")), time.time()),
            )
        http_status = 200 if trade_status == "CONFIRMED" else 409 if trade_status == "REJECTED" else 202
        return jsonify({"ok": trade_status == "CONFIRMED", "trade": {
            "id": journal_id, "status": trade_status, "result": result,
            "error_code": error_code, "replayed": False}}), http_status

    @app.post("/api/internal/metaapi/dispatch")
    def internal_metaapi_dispatch():
        """Accept a signed central-BOT action and dispatch it once to MetaApi.

        This endpoint is service-to-service only. It does not accept browser
        sessions, and it resolves the customer account by the BOT account's
        immutable user/login/server identity rather than trusting a WEB row ID.
        """
        if not (METAAPI_BOT_DISPATCH_ENABLED and METAAPI_TRADE_EXECUTION_ENABLED):
            return jsonify({"ok": False, "safe_to_retry": True,
                            "error": "MetaApi BOT dispatch is disabled by the Render safety gates."}), 423
        if len(CENTRAL_BRIDGE_AUTH_SECRET.encode("utf-8")) < 32:
            return jsonify({"ok": False, "safe_to_retry": True,
                            "error": "Central BOT dispatch authentication is not configured."}), 503
        raw = request.get_data(cache=True, as_text=False) or b""
        ts = str(request.headers.get("X-GS-Internal-Timestamp") or "")
        actor = str(request.headers.get("X-GS-Internal-Actor") or "")
        sig = str(request.headers.get("X-GS-Internal-Signature") or "")
        wave_id = str(request.headers.get("X-GS-Wave-ID") or "")
        wave_epoch = str(request.headers.get("X-GS-Wave-Epoch") or "")
        try:
            stamp = float(ts)
            if not math.isfinite(stamp) or abs(time.time() - stamp) > 60:
                raise ValueError("stale timestamp")
        except (TypeError, ValueError, OverflowError):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Invalid service timestamp."}), 401
        if (not re.fullmatch(r"BOT[123]", actor) or wave_id not in ("1", "2", "3") or actor != "BOT" + wave_id
                or not wave_epoch.isdigit() or len(wave_epoch) > 19
                or not re.fullmatch(r"[0-9a-f]{64}", sig)):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Invalid service identity headers."}), 401
        canonical = "\n".join((ts, "POST", "/api/internal/metaapi/dispatch", actor,
                                hashlib.sha256(raw).hexdigest(), wave_id, wave_epoch))
        expected = hmac.new(CENTRAL_BRIDGE_AUTH_SECRET.encode("utf-8"),
                            canonical.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Invalid service signature."}), 401
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Invalid dispatch body."}), 400
        if (type(body.get("wave_id")) is not int or type(body.get("wave_epoch")) is not int
                or body.get("wave_id") != int(wave_id) or body.get("wave_epoch") != int(wave_epoch)):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Signed wave identity does not match the request."}), 409
        user_id = str(body.get("user_id") or "").strip()
        bot_account_id = str(body.get("bot_account_id") or "").strip()
        login = str(body.get("mt5_login") or "").strip()
        server = str(body.get("broker_server") or "").strip()
        idem = str(body.get("idempotency_key") or "").strip()
        action_type = str(body.get("action_type") or "").upper()
        source_payload = body.get("payload")
        if (not user_id or len(user_id) > 256 or not bot_account_id or len(bot_account_id) > 256
                or not login or len(login) > 64 or not server or len(server) > 200
                or not re.fullmatch(r"[A-Za-z0-9._:-]{16,200}", idem)):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Dispatch account identity or idempotency key is invalid."}), 400
        try:
            trade_payload = _metaapi_trade_payload(action_type, source_payload, idem)
            volume = trade_payload.get("volume")
            if volume is not None and (METAAPI_TRADE_MAX_VOLUME <= 0 or volume > METAAPI_TRADE_MAX_VOLUME):
                raise ValueError("Requested volume exceeds the configured platform safety ceiling.")
        except (TypeError, ValueError) as exc:
            return jsonify({"ok": False, "safe_to_retry": False, "error": str(exc)}), 400
        try:
            authority = read_wave_authority()
        except Exception:
            return jsonify({"ok": False, "safe_to_retry": True, "error": "Shared execution authority is unavailable."}), 503
        if (authority.get("state") != "ACTIVE" or authority.get("selected_provider") != "metaapi"
                or authority.get("active_wave") != int(wave_id) or authority.get("epoch") != int(wave_epoch)):
            return jsonify({"ok": False, "safe_to_retry": True, "error": "MetaApi provider or wave authority changed before dispatch."}), 409
        now_ts = time.time()
        payload_wire = json.dumps(trade_payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        payload_hash = hashlib.sha256(payload_wire.encode("utf-8")).hexdigest()
        try:
            with db() as con:
                account = con.execute(
                    """SELECT * FROM execution_provider_accounts
                         WHERE user_id=%s AND mt5_login=%s AND lower(broker_server)=lower(%s)
                           AND ownership_state='OWNED'""",
                    (user_id, login, server),
                ).fetchone()
                if not account:
                    return jsonify({"ok": False, "safe_to_retry": False,
                                    "error": "No owned MetaApi mapping matches this BOT customer account."}), 404
                account_id = str(account["id"])
                if (not account.get("metaapi_account_id") or account.get("provisioning_state") != "DEPLOYED"
                        or account.get("metaapi_state") != "DEPLOYED"
                        or account.get("metaapi_connection_status") != "CONNECTED"
                        or account.get("metaapi_health_status") != "HEALTHY"
                        or account.get("metaapi_terminal_sync_status") != "SYNCHRONIZED"
                        or not account.get("metaapi_terminal_snapshot_at")
                        or now_ts - float(account.get("metaapi_terminal_snapshot_at") or 0) > METAAPI_TRADE_MAX_AGE_SECONDS):
                    return jsonify({"ok": False, "safe_to_retry": True,
                                    "error": "Customer MetaApi terminal is not freshly synchronized and healthy."}), 409
                prior = con.execute(
                    "SELECT * FROM metaapi_trade_requests WHERE account_id=%s AND idempotency_key=%s",
                    (account_id, idem),
                ).fetchone()
                if prior:
                    if not hmac.compare_digest(str(prior.get("payload_sha256") or ""), payload_hash):
                        return jsonify({"ok": False, "safe_to_retry": False,
                                        "error": "Idempotency key is already bound to a different payload."}), 409
                    prior_status = str(prior.get("status") or "UNKNOWN")
                    dispatch_status = "SUBMITTED" if prior_status == "CONFIRMED" else ("UNKNOWN" if prior_status == "SUBMITTING" else prior_status)
                    return jsonify({"ok": True, "dispatch": {"status": dispatch_status,
                        "trade_id": prior["id"], "error_code": prior.get("error_code"), "replayed": True}}), 200
                unresolved = con.execute(
                    "SELECT id,status FROM metaapi_trade_requests WHERE account_id=%s AND status IN ('SUBMITTING','UNKNOWN') ORDER BY created_at LIMIT 1",
                    (account_id,),
                ).fetchone()
                if unresolved:
                    return jsonify({"ok": False, "safe_to_retry": True,
                                    "error": "An earlier MetaApi trade outcome remains unresolved.",
                                    "unresolved_trade_id": unresolved["id"]}), 409
                journal_id = secrets.token_hex(16)
                inserted = con.execute(
                    """INSERT INTO metaapi_trade_requests
                       (id,account_id,user_id,idempotency_key,payload_sha256,action_type,status,
                        request_json,response_json,error_code,created_at,updated_at)
                       VALUES(%s,%s,%s,%s,%s,%s,'SUBMITTING',%s::jsonb,'{}'::jsonb,NULL,%s,%s)
                       ON CONFLICT (account_id,idempotency_key) DO NOTHING RETURNING id""",
                    (journal_id, account_id, user_id, idem, payload_hash, action_type, payload_wire, now_ts, now_ts),
                ).fetchone()
                if not inserted:
                    return jsonify({"ok": False, "safe_to_retry": True,
                                    "error": "Concurrent dispatch claim; retry the same immutable action."}), 409
        except Exception:
            app.logger.exception("METAAPI_INTERNAL_DISPATCH_PREPARE_FAILED bot_account_id=%s", bot_account_id[:80])
            return jsonify({"ok": False, "safe_to_retry": True, "error": "MetaApi dispatch preparation failed."}), 503
        # The final authority read is immediately before the irreversible call.
        try:
            latest = read_wave_authority()
            if (latest.get("state") != "ACTIVE" or latest.get("selected_provider") != "metaapi"
                    or latest.get("active_wave") != int(wave_id) or latest.get("epoch") != int(wave_epoch)
                    or latest.get("provider_revision") != authority.get("provider_revision")):
                raise RuntimeError("EXECUTION_AUTHORITY_CHANGED")
            _http_status, result = _metaapi_trade_request(account["metaapi_account_id"], trade_payload)
            trade_status = "CONFIRMED" if result.get("accepted") else "REJECTED"
            error_code = None if result.get("accepted") else "BROKER_REJECTED"
        except MetaApiTradeOutcomeUnknown:
            trade_status, result, error_code = "UNKNOWN", {}, "METAAPI_TRADE_OUTCOME_UNKNOWN"
        except MetaApiProvisioningError as exc:
            trade_status, result, error_code = "REJECTED", {}, exc.code
        except Exception as exc:
            code = str(exc) if str(exc) == "EXECUTION_AUTHORITY_CHANGED" else "METAAPI_DISPATCH_UNEXPECTED"
            trade_status, result, error_code = ("REJECTED" if code == "EXECUTION_AUTHORITY_CHANGED" else "UNKNOWN"), {}, code
        with db() as con:
            con.execute(
                "UPDATE metaapi_trade_requests SET status=%s,response_json=%s::jsonb,error_code=%s,updated_at=%s WHERE id=%s",
                (trade_status, json.dumps(result, separators=(",", ":")), error_code, time.time(), journal_id),
            )
            con.execute(
                """INSERT INTO execution_provider_account_events
                   (id,account_id,user_id,event_type,details,created_at)
                   VALUES(%s,%s,%s,%s,%s::jsonb,%s)""",
                (secrets.token_hex(16), account_id, user_id, "METAAPI_BOT_DISPATCH_" + trade_status,
                 json.dumps({"bot_account_id": bot_account_id, "action_type": action_type,
                             "trade_id": journal_id, "wave_id": int(wave_id), "wave_epoch": int(wave_epoch)}, separators=(",", ":")), time.time()),
            )
        dispatch_status = "SUBMITTED" if trade_status == "CONFIRMED" else trade_status
        return jsonify({"ok": True, "dispatch": {"status": dispatch_status,
            "trade_id": journal_id, "error_code": error_code,
            "broker_result": result, "replayed": False}}), 200

    @app.post("/api/metaapi/accounts/<account_id>/provision/retry")
    def customer_metaapi_account_retry(account_id):
        user = getattr(g, "current_user", None)
        if not user:
            return jsonify({"ok": False, "error": "Sign in is required."}), 401
        with db() as con:
            row = con.execute(
                """SELECT * FROM execution_provider_accounts
                    WHERE id=%s AND user_id=%s AND ownership_state='OWNED'
                    FOR UPDATE""",
                (str(account_id), str(user.id)),
            ).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "The requested customer account was not found."}), 404
        if not rate_limit("metaapi-retry:" + str(user.id), 12, 3600):
            return jsonify({"ok": False, "error": "Too many MetaApi provisioning retries. Try again later."}), 429
        if row.get("metaapi_account_id"):
            return jsonify({"ok": True, "account": metaapi_account_public_row(row),
                            "message": "The MetaApi account has already been created; no duplicate account was submitted."}), 200
        if row["provisioning_state"] == "NOT_PROVISIONED" and row.get("metaapi_state") == "QUEUED_PROVIDER_INACTIVE":
            try:
                authority = read_wave_authority()
            except Exception:
                authority = None
            if (not authority or authority.get("state") != "ACTIVE"
                    or authority.get("selected_provider") != "metaapi"):
                return jsonify({"ok": True, "queued": True,
                                "message": "MetaApi is not the active provider; no MetaApi API server has been started.",
                                "account": metaapi_account_public_row(row)}), 202
            with db() as con:
                con.execute(
                    """UPDATE execution_provider_accounts
                          SET provisioning_state='PENDING', metaapi_state='QUEUED',
                              metaapi_next_poll_at=NULL, updated_at=%s
                        WHERE id=%s AND user_id=%s AND metaapi_account_id IS NULL""",
                    (time.time(), str(account_id), str(user.id)),
                )
                row = con.execute(
                    "SELECT * FROM execution_provider_accounts WHERE id=%s AND user_id=%s",
                    (str(account_id), str(user.id)),
                ).fetchone()
        if row["provisioning_state"] != "PENDING":
            return jsonify({"ok": False, "error": "Only pending or safely queued MetaApi provisioning requests can be reconciled. Correct a failed account before resubmitting."}), 409
        if row.get("metaapi_next_poll_at") and float(row["metaapi_next_poll_at"]) > time.time():
            return jsonify({"ok": True, "pending": True,
                            "retry_after": max(1, int(row["metaapi_next_poll_at"] - time.time())),
                            "account": metaapi_account_public_row(row)}), 202
        if not METAAPI_MASTER_TOKEN:
            return jsonify({"ok": False, "error": "The platform MetaApi master token is not configured in Render."}), 503
        try:
            authority = read_wave_authority()
        except Exception:
            authority = None
        if (not authority or authority.get("state") != "ACTIVE"
                or authority.get("selected_provider") != "metaapi"):
            return jsonify({"ok": True, "queued": True,
                            "message": "MetaApi is not the active provider; provisioning is paused without starting a new cloud server.",
                            "account": metaapi_account_public_row(row)}), 202
        try:
            state, remote_state, error_code, http_status = run_metaapi_provisioning(dict(row))
            with db() as con:
                refreshed = con.execute(
                    """SELECT id,user_id,mt5_login,broker_server,metaapi_platform,
                              metaapi_account_id,provisioning_state,metaapi_state,
                              metaapi_last_error,metaapi_next_poll_at,
                              metaapi_last_checked_at,created_at,updated_at
                         FROM execution_provider_accounts WHERE id=%s AND user_id=%s""",
                    (str(account_id), str(user.id)),
                ).fetchone()
            return jsonify({"ok": state != "FAILED", "pending": state in ("PENDING", "DEPLOYING"),
                            "error_code": error_code,
                            "account": metaapi_account_public_row(refreshed)}), http_status
        except Exception:
            app.logger.exception("METAAPI_ACCOUNT_RETRY_FAILED user_id=%s", str(user.id))
            return jsonify({"ok": False, "error": "MetaApi provisioning retry could not be confirmed."}), 503

    @app.post("/api/admin/provider-control/handover")
    def admin_provider_control_handover():
        """Create a durable provider-handover request without changing authority.

        Provider changes are deliberately not committed here: the paired BOT
        has not yet supplied a signed, fresh broker-quiescence acknowledgement.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        target = str(data.get("target_provider") or "").strip().lower()
        expected_revision = data.get("expected_revision")
        if target not in EXECUTION_PROVIDERS:
            return jsonify({"ok": False, "error": "target_provider must be connector or metaapi."}), 400
        if (isinstance(expected_revision, bool) or not isinstance(expected_revision, int)
                or expected_revision < 1):
            return jsonify({"ok": False, "error": "expected_revision must be a positive integer."}), 400
        actor_id = str(actor.id)
        now_ts = time.time()
        request_id = str(uuid.uuid4())
        try:
            with db() as con:
                current = con.execute(
                    "SELECT selected_provider, revision FROM execution_provider_control WHERE singleton_id=1 FOR UPDATE"
                ).fetchone()
                authority_row = con.execute(
                    "SELECT active_wave, epoch, state FROM gs_wave_control WHERE control_id=1 FOR UPDATE"
                ).fetchone()
                if not current or not authority_row:
                    return jsonify({"ok": False, "error": "Provider or wave authority is unavailable; no change was made."}), 503
                current_provider = str(current["selected_provider"])
                current_revision = int(current["revision"])
                if current_revision != expected_revision:
                    return jsonify({"ok": False, "error": "Provider authority revision changed; reload before requesting a handover.",
                                    "reload_required": True, "revision": current_revision}), 409
                if target == current_provider:
                    return jsonify({"ok": False, "error": "The requested provider is already authoritative."}), 409
                if str(authority_row["state"]) != "ACTIVE":
                    return jsonify({"ok": False, "error": "Wave authority is not ACTIVE; provider handover is blocked."}), 409
                pending = con.execute(
                    "SELECT id FROM execution_provider_handover WHERE state='AWAITING_BOT_RECONCILIATION' LIMIT 1"
                ).fetchone()
                if pending:
                    return jsonify({"ok": False, "error": "Another provider handover is already awaiting reconciliation.",
                                    "handover_id": str(pending["id"])}), 409
                blockers = ["BOT_SIGNED_QUIESCENCE_ACK_REQUIRED", "OLD_PROVIDER_OUTSTANDING_ACTIONS_NOT_YET_RECONCILED",
                            "DESTINATION_PROVIDER_READINESS_NOT_YET_ATTESTED"]
                con.execute(
                    """INSERT INTO execution_provider_handover
                       (id,from_provider,to_provider,expected_revision,wave_id,wave_epoch,state,blocker_codes,requested_by,created_at,updated_at)
                       VALUES (%s,%s,%s,%s,%s,%s,'AWAITING_BOT_RECONCILIATION',%s::jsonb,%s,%s,%s)""",
                    (request_id, current_provider, target, current_revision, int(authority_row["active_wave"]),
                     int(authority_row["epoch"]), json.dumps(blockers), actor_id, now_ts, now_ts),
                )
            handover = {"id": request_id, "from_provider": current_provider, "to_provider": target,
                        "expected_revision": current_revision}
            authority = {"active_wave": int(authority_row["active_wave"]), "epoch": int(authority_row["epoch"]),
                         "state": str(authority_row["state"])}
            # MetaApi is authoritative on the WEB side, so its independent
            # execution journal and terminal freshness must also be clear before
            # a BOT acknowledgement can be accepted as global quiescence.
            if current_provider == "metaapi":
                with db() as con:
                    unresolved_metaapi = con.execute(
                        "SELECT COUNT(*) AS n FROM metaapi_trade_requests WHERE status IN ('SUBMITTING','UNKNOWN')"
                    ).fetchone()
                    unresolved_metaapi_recon = con.execute(
                        "SELECT COUNT(*) AS n FROM metaapi_trade_reconciliations WHERE reconciliation_status IN ('NOT_YET_OBSERVED','AMBIGUOUS')"
                    ).fetchone()
                    stale_metaapi = con.execute(
                        """SELECT COUNT(*) AS n FROM execution_provider_accounts
                             WHERE provisioning_state='DEPLOYED' AND (
                               metaapi_terminal_sync_status <> 'SYNCHRONIZED'
                               OR metaapi_terminal_snapshot_at IS NULL
                               OR metaapi_terminal_snapshot_at < %s)""",
                        (time.time() - METAAPI_TRADE_MAX_AGE_SECONDS,)
                    ).fetchone()
                metaapi_blockers = []
                if int((unresolved_metaapi or {}).get("n") or 0):
                    metaapi_blockers.append("METAAPI_TRADE_REQUESTS_UNRESOLVED")
                if int((unresolved_metaapi_recon or {}).get("n") or 0):
                    metaapi_blockers.append("METAAPI_TRADE_RECONCILIATION_UNRESOLVED")
                if int((stale_metaapi or {}).get("n") or 0):
                    metaapi_blockers.append("METAAPI_TERMINAL_SNAPSHOT_STALE_OR_INCOMPLETE")
                bot_result = {"ok": False, "blockers": metaapi_blockers} if metaapi_blockers else _request_bot_provider_handover_ack(handover, authority)
            else:
                bot_result = _request_bot_provider_handover_ack(handover, authority)
            if bot_result.get("ok"):
                ack = bot_result["ack"]
                blockers = ["DESTINATION_PROVIDER_READINESS_NOT_YET_ATTESTED"]
                with db() as con:
                    con.execute(
                        """UPDATE execution_provider_handover SET bot_ack_json=%s::jsonb,
                                  bot_ack_signature=%s,bot_ack_at=%s,blocker_codes=%s::jsonb,updated_at=%s
                             WHERE id=%s AND state='AWAITING_BOT_RECONCILIATION' AND expected_revision=%s""",
                        (json.dumps(ack, separators=(",", ":")), bot_result["signature"], time.time(),
                         json.dumps(blockers), time.time(), request_id, current_revision))
            else:
                blockers = list(dict.fromkeys(list(blockers) + list(bot_result.get("blockers") or ["BOT_ACK_UNAVAILABLE"])))
                with db() as con:
                    con.execute("UPDATE execution_provider_handover SET blocker_codes=%s::jsonb,updated_at=%s WHERE id=%s AND state='AWAITING_BOT_RECONCILIATION'",
                                (json.dumps(blockers), time.time(), request_id))
            return jsonify({"ok": True, "handover_requested": True, "provider_changed": False,
                            "bot_acknowledged": bool(bot_result.get("ok")),
                            "handover_id": request_id, "state": "AWAITING_BOT_RECONCILIATION",
                            "from_provider": current_provider, "to_provider": target,
                            "provider_revision": current_revision, "blocker_codes": blockers,
                            "execution_enabled": False,
                            "message": "Request recorded. Current provider remains authoritative until signed BOT reconciliation and destination readiness are verified."}), 202
        except Exception:
            app.logger.exception("PROVIDER_HANDOVER_REQUEST_FAILED actor_id=%s", actor_id)
            return jsonify({"ok": False, "error": "Provider handover request could not be confirmed; current authority remains unchanged."}), 503

    @app.post("/api/admin/provider-control/handover/readiness")
    def admin_provider_control_handover_readiness():
        """Probe and persist destination readiness without changing provider authority.

        MetaApi readiness performs bounded, read-only terminal and history reads
        for every owned mapped customer account. Connector readiness relies on
        the paired BOT's signed fresh account-wide broker snapshot attestation.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        handover_id = str(data.get("handover_id") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", handover_id):
            return jsonify({"ok": False, "error": "A valid handover_id is required."}), 400
        try:
            with db() as con:
                row = con.execute(
                    """SELECT id,from_provider,to_provider,expected_revision,wave_id,wave_epoch,state,
                              bot_ack_json,bot_ack_signature,bot_ack_at
                         FROM execution_provider_handover WHERE id=%s""", (handover_id,)
                ).fetchone()
                control = con.execute(
                    "SELECT selected_provider,revision FROM execution_provider_control WHERE singleton_id=1"
                ).fetchone()
            if not row or row.get("state") != "AWAITING_BOT_RECONCILIATION":
                return jsonify({"ok": False, "error": "The handover is not awaiting readiness verification."}), 409
            if (not control or str(control.get("selected_provider")) != str(row["from_provider"])
                    or int(control.get("revision") or 0) != int(row["expected_revision"])):
                return jsonify({"ok": False, "error": "Provider authority changed; readiness attestation is refused."}), 409
            try:
                authority = read_wave_authority()
            except Exception:
                authority = None
            if (not authority or authority.get("state") != "ACTIVE"
                    or authority.get("active_wave") != int(row["wave_id"])
                    or authority.get("epoch") != int(row["wave_epoch"])
                    or authority.get("selected_provider") != str(row["from_provider"])
                    or authority.get("provider_revision") != int(row["expected_revision"])):
                return jsonify({"ok": False, "error": "Shared wave/provider authority changed; readiness is blocked."}), 409
            if not row.get("bot_ack_json") or not row.get("bot_ack_signature") or not row.get("bot_ack_at"):
                return jsonify({"ok": False, "error": "A verified signed BOT quiescence acknowledgement is required first."}), 409
            if abs(time.time() - float(row["bot_ack_at"])) > 60:
                return jsonify({"ok": False, "error": "BOT quiescence acknowledgement is stale; request a fresh handover acknowledgement."}), 409
            try:
                bot_ack = row["bot_ack_json"] if isinstance(row["bot_ack_json"], dict) else json.loads(row["bot_ack_json"])
            except Exception:
                bot_ack = {}
            if str(row["to_provider"]) == "connector":
                readiness = _provider_handover_connector_readiness(bot_ack)
            else:
                readiness = {"ready": False, "blockers": []}
                if not METAAPI_MASTER_TOKEN:
                    readiness["blockers"].append("METAAPI_MASTER_TOKEN_NOT_CONFIGURED")
                else:
                    with db() as con:
                        unresolved_metaapi = con.execute(
                            "SELECT COUNT(*) AS n FROM metaapi_trade_requests WHERE status IN ('SUBMITTING','UNKNOWN')"
                        ).fetchone()
                        unresolved_metaapi_recon = con.execute(
                            "SELECT COUNT(*) AS n FROM metaapi_trade_reconciliations WHERE reconciliation_status IN ('NOT_YET_OBSERVED','AMBIGUOUS')"
                        ).fetchone()
                        accounts = con.execute(
                            """SELECT id,user_id,mt5_login,broker_server,metaapi_account_id,
                                      provisioning_state,ownership_state
                                 FROM execution_provider_accounts ORDER BY id LIMIT 501"""
                        ).fetchall()
                    if int((unresolved_metaapi or {}).get("n") or 0):
                        readiness["blockers"].append("METAAPI_TRADE_REQUESTS_UNRESOLVED")
                    if int((unresolved_metaapi_recon or {}).get("n") or 0):
                        readiness["blockers"].append("METAAPI_TRADE_RECONCILIATION_UNRESOLVED")
                    if len(accounts) > 500:
                        readiness["blockers"].append("METAAPI_ACCOUNT_SCAN_LIMIT_EXCEEDED")
                    elif not accounts:
                        readiness["blockers"].append("METAAPI_DESTINATION_HAS_NO_MAPPED_ACCOUNTS")
                    else:
                        checked, account_blockers, snapshot_at = 0, [], time.time()
                        for account in accounts:
                            aid = str(account.get("id") or "")
                            if account.get("ownership_state") != "OWNED":
                                account_blockers.append("METAAPI_ACCOUNT_OWNERSHIP_NOT_VERIFIED")
                                continue
                            if account.get("provisioning_state") != "DEPLOYED" or not account.get("metaapi_account_id"):
                                account_blockers.append("METAAPI_ACCOUNT_NOT_DEPLOYED")
                                continue
                            try:
                                from urllib.parse import quote
                                encoded_id = quote(str(account["metaapi_account_id"]), safe="")
                                remote_status, remote, _ = _metaapi_request(
                                    "GET", "/users/current/accounts/" + encoded_id)
                                if remote_status != 200 or not isinstance(remote, dict):
                                    raise MetaApiProvisioningError(502, "METAAPI_ACCOUNT_STATUS_INVALID")
                                if (str(remote.get("state") or "").upper() != "DEPLOYED"
                                        or str(remote.get("connectionStatus") or "").upper() != "CONNECTED"):
                                    raise MetaApiProvisioningError(409, "METAAPI_ACCOUNT_NOT_CONNECTED")
                                info = _metaapi_terminal_request(
                                    "/users/current/accounts/" + encoded_id + "/account-information", True)
                                positions_raw = _metaapi_terminal_request(
                                    "/users/current/accounts/" + encoded_id + "/positions", False)
                                orders_raw = _metaapi_terminal_request(
                                    "/users/current/accounts/" + encoded_id + "/orders", False)
                                now_probe = time.time()
                                deals_raw = _metaapi_history_request(account["metaapi_account_id"], "history-deals", now_probe - 86400, now_probe)
                                history_orders_raw = _metaapi_history_request(account["metaapi_account_id"], "history-orders", now_probe - 86400, now_probe)
                                if not _provider_handover_metaapi_identity_matches(
                                        remote, info, account.get("mt5_login"), account.get("broker_server")):
                                    raise MetaApiProvisioningError(409, "METAAPI_BROKER_IDENTITY_MISMATCH")
                                if (not isinstance(info, dict)
                                        or not isinstance(info.get("currency"), str) or not info.get("currency")
                                        or any(isinstance(info.get(key), bool)
                                               or not isinstance(info.get(key), (int, float))
                                               or not math.isfinite(float(info.get(key)))
                                               for key in ("balance", "equity", "margin", "freeMargin"))):
                                    raise MetaApiProvisioningError(502, "METAAPI_ACCOUNT_INFORMATION_INCOMPLETE")
                                if (not isinstance(positions_raw, list) or len(positions_raw) > 1000
                                        or not isinstance(orders_raw, list) or not isinstance(deals_raw, list)
                                        or not isinstance(history_orders_raw, list)):
                                    raise MetaApiProvisioningError(502, "METAAPI_BROKER_SNAPSHOT_INCOMPLETE")
                                positions_clean = _sanitize_metaapi_records(positions_raw, "orders")
                                orders_clean = _sanitize_metaapi_records(orders_raw, "orders")
                                deals_clean = _sanitize_metaapi_records(deals_raw, "deals")
                                history_clean = _sanitize_metaapi_records(history_orders_raw, "history_orders")
                                # Destination readiness is not enough: the target
                                # provider must also independently observe a flat
                                # account before a provider handover can be committed.
                                if positions_clean:
                                    account_blockers.append("METAAPI_DESTINATION_POSITIONS_NOT_FLAT")
                                if orders_clean:
                                    account_blockers.append("METAAPI_DESTINATION_PENDING_ORDERS_NOT_FLAT")
                                # Exact broker identities must be unique in each resource list.
                                for records in (positions_clean, orders_clean, deals_clean, history_clean):
                                    refs = [str(x.get("id") or x.get("ticket") or "") for x in records]
                                    if any(not x for x in refs) or len(refs) != len(set(refs)):
                                        raise MetaApiProvisioningError(502, "METAAPI_DUPLICATE_OR_MISSING_BROKER_REFERENCE")
                                checked += 1
                                # Save only read-only destination observations. Do not push them
                                # into the BOT or change which provider is authoritative.
                                with db() as con:
                                    con.execute(
                                        """UPDATE execution_provider_accounts SET metaapi_state='DEPLOYED',
                                             metaapi_connection_status='CONNECTED',metaapi_health_status='HEALTHY',
                                             metaapi_health_error=NULL,metaapi_terminal_sync_status='SYNCHRONIZED',
                                             metaapi_terminal_snapshot_at=%s,metaapi_account_information=%s::jsonb,
                                             metaapi_positions=%s::jsonb,metaapi_orders=%s::jsonb,
                                             metaapi_last_checked_at=%s,updated_at=%s
                                           WHERE id=%s AND user_id=%s AND ownership_state='OWNED'""",
                                        (now_probe, json.dumps(info, separators=(",", ":")),
                                         json.dumps(positions_clean, separators=(",", ":")),
                                         json.dumps(orders_clean, separators=(",", ":")), now_probe,
                                         now_probe, aid, str(account["user_id"]))
                                    )
                                    for resource_type, records in (("PENDING_ORDER", orders_clean),
                                                                    ("DEAL", deals_clean),
                                                                    ("HISTORY_ORDER", history_clean)):
                                        for record in records:
                                            reference = str(record.get("id") or record.get("ticket") or "")[:128]
                                            canonical = json.dumps(record, sort_keys=True, separators=(",", ":"), allow_nan=False)
                                            digest = hashlib.sha256(canonical.encode()).hexdigest()
                                            con.execute("""INSERT INTO metaapi_broker_history_observations
                                                (id,account_id,user_id,resource_type,broker_reference,observed_at,record_sha256,record_json,created_at)
                                                VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s) ON CONFLICT DO NOTHING""",
                                                (secrets.token_hex(16), aid, str(account["user_id"]), resource_type,
                                                 reference, now_probe, digest, canonical, now_probe))
                            except MetaApiProvisioningError as exc:
                                account_blockers.append("METAAPI_ACCOUNT_PROBE_FAILED_" + re.sub(r"[^A-Z0-9_.-]", "_", str(exc.code).upper())[:60])
                            except Exception:
                                account_blockers.append("METAAPI_ACCOUNT_PROBE_FAILED")
                        readiness = {"ready": checked == len(accounts) and not account_blockers and not readiness.get("blockers"),
                                     "blockers": sorted(set(account_blockers + list(readiness.get("blockers") or []))),
                                     "checked_accounts": checked, "required_accounts": len(accounts),
                                     "snapshot_at": snapshot_at,
                                     "checks": ["DEPLOYED_ACCOUNT", "CONNECTED_TERMINAL", "EXACT_LOGIN_AND_SERVER_IDENTITY",
                                                "ACCOUNT_INFORMATION", "POSITIONS", "PENDING_ORDERS",
                                                "24H_DEALS", "24H_HISTORICAL_ORDERS"],
                                     "source": "LIVE_METAAPI_READ_ONLY_PROBE"}
            readiness.update({"handover_id": handover_id, "from_provider": str(row["from_provider"]),
                              "to_provider": str(row["to_provider"]),
                              "provider_revision": int(row["expected_revision"]),
                              "wave_id": int(row["wave_id"]), "wave_epoch": int(row["wave_epoch"]),
                              "provider_changed": False, "execution_authorized": False,
                              "issued_at": time.time()})
            wire = json.dumps(readiness, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
            secret = os.environ.get("WEB_SHARED_SECRET", "")
            if len(secret.encode("utf-8")) < 32:
                return jsonify({"ok": False, "error": "WEB_SHARED_SECRET is not configured strongly enough to attest readiness."}), 503
            signature = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-destination-readiness-v1\n" + wire,
                                 hashlib.sha256).hexdigest()
            with db() as con:
                # Recheck authority in the same write transaction as the attestation.
                latest = con.execute(
                    "SELECT selected_provider,revision FROM execution_provider_control WHERE singleton_id=1 FOR UPDATE"
                ).fetchone()
                pending = con.execute(
                    "SELECT state,expected_revision,wave_id,wave_epoch FROM execution_provider_handover WHERE id=%s FOR UPDATE",
                    (handover_id,)
                ).fetchone()
                if (not latest or str(latest["selected_provider"]) != str(row["from_provider"])
                        or int(latest["revision"]) != int(row["expected_revision"])
                        or not pending or pending["state"] != "AWAITING_BOT_RECONCILIATION"
                        or int(pending["expected_revision"]) != int(row["expected_revision"])
                        or int(pending["wave_id"]) != int(row["wave_id"])
                        or int(pending["wave_epoch"]) != int(row["wave_epoch"])):
                    return jsonify({"ok": False, "error": "Authority changed during destination probe; attestation was not saved."}), 409
                con.execute(
                    """UPDATE execution_provider_handover SET destination_readiness_json=%s::jsonb,
                              destination_readiness_signature=%s,destination_readiness_at=%s,
                              blocker_codes=%s::jsonb,updated_at=%s WHERE id=%s""",
                    (wire.decode("utf-8"), signature, time.time(),
                     json.dumps([] if readiness.get("ready") else readiness.get("blockers") or ["DESTINATION_NOT_READY"]),
                     time.time(), handover_id))
            return jsonify({"ok": True, "destination_readiness": readiness,
                            "destination_readiness_signature": signature,
                            "provider_changed": False, "execution_authorized": False,
                            "message": "Destination probe recorded. Provider authority remains unchanged."}), (200 if readiness.get("ready") else 409)
        except Exception:
            app.logger.exception("PROVIDER_DESTINATION_READINESS_FAILED handover_id=%s", handover_id)
            return jsonify({"ok": False, "error": "Destination readiness could not be confirmed; provider authority remains unchanged."}), 503

    @app.post("/api/admin/provider-control/handover/commit")
    def admin_provider_control_handover_commit():
        """Atomically commit a provider handover after fresh paired attestations.

        This endpoint is deliberately fail-closed. It does not enable trading.
        Provider selection and revision are updated in the same PostgreSQL
        transaction that marks the exact handover completed and stores a signed
        receipt. A retry after an uncertain HTTP response returns that receipt.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        handover_id = str(data.get("handover_id") or "").strip()
        expected_revision = data.get("expected_revision")
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", handover_id):
            return jsonify({"ok": False, "error": "A valid handover_id is required."}), 400
        if isinstance(expected_revision, bool) or not isinstance(expected_revision, int) or expected_revision < 1:
            return jsonify({"ok": False, "error": "expected_revision must be a positive integer."}), 400
        secret = os.environ.get("WEB_SHARED_SECRET", "")
        if len(secret.encode("utf-8")) < 32:
            return jsonify({"ok": False, "error": "Strong WEB_SHARED_SECRET is required; authority remains unchanged."}), 503
        now_ts = time.time()
        try:
            with db() as con:
                # A stable lock order prevents concurrent handovers and wave
                # coordinator operations from observing a half-committed state.
                control = con.execute(
                    "SELECT selected_provider,revision FROM execution_provider_control WHERE singleton_id=1 FOR UPDATE"
                ).fetchone()
                wave = con.execute(
                    "SELECT active_wave,epoch,state FROM gs_wave_control WHERE control_id=1 FOR UPDATE"
                ).fetchone()
                row = con.execute(
                    "SELECT * FROM execution_provider_handover WHERE id=%s FOR UPDATE", (handover_id,)
                ).fetchone()
                if not control or not wave or not row:
                    return jsonify({"ok": False, "error": "Provider, wave or handover authority is unavailable; no change was made."}), 503
                # Idempotent recovery: once the transaction committed, return
                # its exact receipt rather than attempting a second revision bump.
                if str(row.get("state")) == "COMPLETED":
                    receipt = row.get("commit_receipt_json")
                    signature = str(row.get("commit_receipt_signature") or "")
                    if not isinstance(receipt, dict) or not signature:
                        return jsonify({"ok": False, "error": "Completed handover receipt is incomplete; manual authority review is required."}), 503
                    if expected_revision != receipt.get("previous_revision"):
                        return jsonify({"ok": False, "error": "Retry revision does not match the completed handover receipt."}), 409
                    wire = json.dumps(receipt, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
                    expected_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-commit-receipt-v1\n" + wire, hashlib.sha256).hexdigest()
                    if not hmac.compare_digest(expected_sig, signature):
                        return jsonify({"ok": False, "error": "Stored handover receipt signature is invalid."}), 503
                    return jsonify({"ok": True, "idempotent": True, "provider_changed": True,
                                    "execution_authorized": False, "receipt": receipt,
                                    "receipt_signature": signature}), 200
                if str(row.get("state")) != "AWAITING_BOT_RECONCILIATION":
                    return jsonify({"ok": False, "error": "Handover is not in a committable state."}), 409
                source, target = str(row.get("from_provider") or ""), str(row.get("to_provider") or "")
                revision = int(row.get("expected_revision") or 0)
                wave_id, wave_epoch = int(row.get("wave_id") or 0), int(row.get("wave_epoch") or -1)
                if (expected_revision != revision or int(control.get("revision") or 0) != revision
                        or str(control.get("selected_provider") or "") != source):
                    return jsonify({"ok": False, "error": "Provider revision or source authority changed; reload and create a new handover."}), 409
                if (source not in EXECUTION_PROVIDERS or target not in EXECUTION_PROVIDERS or source == target
                        or str(wave.get("state") or "") != "ACTIVE"
                        or int(wave.get("active_wave") or 0) != wave_id
                        or int(wave.get("epoch") or -1) != wave_epoch):
                    return jsonify({"ok": False, "error": "Wave/provider authority no longer matches the handover; no change was made."}), 409
                ack, ack_sig = row.get("bot_ack_json"), str(row.get("bot_ack_signature") or "")
                readiness, readiness_sig = row.get("destination_readiness_json"), str(row.get("destination_readiness_signature") or "")
                ack_at, readiness_at = row.get("bot_ack_at"), row.get("destination_readiness_at")
                if not isinstance(ack, dict) or not ack_sig or not isinstance(readiness, dict) or not readiness_sig:
                    return jsonify({"ok": False, "error": "Both signed BOT quiescence and destination readiness attestations are required."}), 409
                ack_wire = json.dumps(ack, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
                expected_ack_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-handover-ack-v1\n" + ack_wire, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected_ack_sig, ack_sig):
                    return jsonify({"ok": False, "error": "BOT quiescence signature is invalid; authority remains unchanged."}), 409
                readiness_wire = json.dumps(readiness, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
                expected_readiness_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-destination-readiness-v1\n" + readiness_wire, hashlib.sha256).hexdigest()
                if not hmac.compare_digest(expected_readiness_sig, readiness_sig):
                    return jsonify({"ok": False, "error": "Destination readiness signature is invalid; authority remains unchanged."}), 409
                expected_identity = (handover_id, source, target, revision, wave_id, wave_epoch)
                ack_identity = (str(ack.get("handover_id") or ""), str(ack.get("from_provider") or ""),
                                str(ack.get("to_provider") or ""), ack.get("provider_revision"),
                                ack.get("wave_id"), ack.get("wave_epoch"))
                readiness_identity = (str(readiness.get("handover_id") or ""), str(readiness.get("from_provider") or ""),
                                      str(readiness.get("to_provider") or ""), readiness.get("provider_revision"),
                                      readiness.get("wave_id"), readiness.get("wave_epoch"))
                issued_ack, issued_readiness = ack.get("issued_at"), readiness.get("issued_at")
                def _fresh_stamp(value):
                    return (not isinstance(value, bool) and isinstance(value, (int, float))
                            and math.isfinite(float(value)) and 0 <= now_ts - float(value) <= 60)
                source_runtime = ack.get("source_runtime")
                source_runtime_valid = (
                    isinstance(source_runtime, dict)
                    and source_runtime.get("provider") == source
                    and source_runtime.get("inflight_broker_sends") == 0
                    and source_runtime.get("unresolved_work") == 0
                    and source_runtime.get("execution_fenced") is True
                    and source_runtime.get("drain_method") == (
                        "PROCESS_LOCK_AND_DURABLE_REVISION_FENCE" if source == "metaapi"
                        else "ZERO_UNRESOLVED_BROKER_WORK_AND_FRESH_CONNECTOR_LEASE_EVIDENCE")
                )
                if (ack_identity != expected_identity or readiness_identity != expected_identity
                        or ack.get("schema") != 1 or ack.get("quiescent") is not True
                        or "SOURCE_PROVIDER_RUNTIME_DRAINED" not in (ack.get("checks") or [])
                        or not source_runtime_valid
                        or ack.get("provider_changed") is not False or ack.get("execution_authorized") is not False
                        or any(ack.get(k) != 0 for k in ("unresolved_actions", "unresolved_intents", "unresolved_commands"))
                        or not _fresh_stamp(issued_ack) or not _fresh_stamp(ack_at)
                        or readiness.get("ready") is not True or readiness.get("blockers") != []
                        or readiness.get("provider_changed") is not False
                        or readiness.get("execution_authorized") is not False
                        or not _fresh_stamp(issued_readiness) or not _fresh_stamp(readiness_at)
                        or abs(float(issued_ack) - float(ack_at)) > 5
                        or abs(float(issued_readiness) - float(readiness_at)) > 5):
                    return jsonify({"ok": False, "error": "Attestation identity, quiescence, readiness or freshness check failed; provider authority remains unchanged."}), 409
                # Re-read the canonical joined authority while holding both
                # singleton locks. No provider update occurs outside this tx.
                joined = con.execute(
                    """SELECT w.active_wave,w.epoch,w.state,p.selected_provider,p.revision AS provider_revision
                         FROM gs_wave_control w CROSS JOIN execution_provider_control p
                        WHERE w.control_id=1 AND p.singleton_id=1"""
                ).fetchone()
                if (not joined or int(joined["active_wave"]) != wave_id or int(joined["epoch"]) != wave_epoch
                        or str(joined["state"]) != "ACTIVE" or str(joined["selected_provider"]) != source
                        or int(joined["provider_revision"]) != revision):
                    return jsonify({"ok": False, "error": "Canonical authority changed during commit; no change was made."}), 409
                new_revision = revision + 1
                receipt = {"schema": 1, "handover_id": handover_id, "from_provider": source,
                           "to_provider": target, "previous_revision": revision,
                           "provider_revision": new_revision, "wave_id": wave_id,
                           "wave_epoch": wave_epoch, "committed_at": now_ts,
                           "committed_by": str(actor.id), "provider_changed": True,
                           "execution_authorized": False, "old_provider_fenced_by_revision": True}
                receipt_wire = json.dumps(receipt, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
                receipt_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-commit-receipt-v1\n" + receipt_wire, hashlib.sha256).hexdigest()
                updated = con.execute(
                    "UPDATE execution_provider_control SET selected_provider=%s,revision=%s,updated_at=%s WHERE singleton_id=1 AND selected_provider=%s AND revision=%s RETURNING selected_provider,revision",
                    (target, new_revision, now_ts, source, revision)
                ).fetchone()
                if not updated:
                    raise RuntimeError("provider authority compare-and-swap failed")
                completed = con.execute(
                    """UPDATE execution_provider_handover SET state='COMPLETED',blocker_codes='[]'::jsonb,
                              committed_revision=%s,committed_at=%s,committed_by=%s,
                              commit_receipt_json=%s::jsonb,commit_receipt_signature=%s,updated_at=%s
                         WHERE id=%s AND state='AWAITING_BOT_RECONCILIATION' AND expected_revision=%s
                         RETURNING id""",
                    (new_revision, now_ts, str(actor.id), receipt_wire.decode("utf-8"), receipt_sig,
                     now_ts, handover_id, revision)
                ).fetchone()
                if not completed:
                    raise RuntimeError("handover completion compare-and-swap failed")
                record_owner_audit(con, actor, "provider_authority_committed", "execution_provider_handover",
                                   handover_id, {"from_provider": source, "to_provider": target,
                                                 "previous_revision": revision, "provider_revision": new_revision,
                                                 "wave_id": wave_id, "wave_epoch": wave_epoch,
                                                 "execution_authorized": False})
            return jsonify({"ok": True, "idempotent": False, "provider_changed": True,
                            "execution_authorized": False, "selected_provider": target,
                            "provider_revision": new_revision, "receipt": receipt,
                            "receipt_signature": receipt_sig,
                            "message": "Provider authority changed atomically. Automatic execution remains disabled."}), 200
        except Exception:
            app.logger.exception("PROVIDER_HANDOVER_ATOMIC_COMMIT_FAILED handover_id=%s", handover_id)
            return jsonify({"ok": False, "error": "Provider authority commit could not be confirmed. Reload authority before retrying; do not assume a switch occurred."}), 503

    @app.post("/api/admin/provider-control/handover/verify")
    def admin_provider_control_handover_verify():
        """Verify post-commit shared authority and durable receipt consistency.

        This is a read-only verifier. It proves the WEB/Neon authority and
        stored commit receipt agree; it deliberately does not claim a live BOT
        process or broker has acknowledged the new revision.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        handover_id = str(data.get("handover_id") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", handover_id):
            return jsonify({"ok": False, "error": "A valid handover_id is required."}), 400
        secret = os.environ.get("WEB_SHARED_SECRET", "")
        if len(secret.encode("utf-8")) < 32:
            return jsonify({"ok": False, "error": "Strong WEB_SHARED_SECRET is required."}), 503
        try:
            with db() as con:
                control = con.execute(
                    "SELECT selected_provider,revision FROM execution_provider_control WHERE singleton_id=1"
                ).fetchone()
                wave = con.execute(
                    "SELECT active_wave,epoch,state FROM gs_wave_control WHERE control_id=1"
                ).fetchone()
                handover = con.execute(
                    "SELECT id,from_provider,to_provider,expected_revision,wave_id,wave_epoch,state,committed_revision,commit_receipt_json,commit_receipt_signature FROM execution_provider_handover WHERE id=%s",
                    (handover_id,)
                ).fetchone()
            if not control or not wave or not handover:
                return jsonify({"ok": False, "verified": False, "error": "Shared provider, wave or handover record is unavailable."}), 503
            receipt = handover.get("commit_receipt_json")
            signature = str(handover.get("commit_receipt_signature") or "")
            if str(handover.get("state")) != "COMPLETED" or not isinstance(receipt, dict) or not signature:
                return jsonify({"ok": False, "verified": False, "error": "Handover has no completed signed commit receipt."}), 409
            wire = json.dumps(receipt, separators=(",", ":"), sort_keys=True, allow_nan=False).encode("utf-8")
            expected_sig = hmac.new(secret.encode("utf-8"), b"gold-scalper-provider-commit-receipt-v1\n" + wire, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(expected_sig, signature):
                return jsonify({"ok": False, "verified": False, "error": "Commit receipt signature is invalid; manual authority review is required."}), 503
            expected = (str(handover["id"]), str(handover["from_provider"]), str(handover["to_provider"]),
                        int(handover["expected_revision"]), int(handover["wave_id"]), int(handover["wave_epoch"]))
            actual = (str(receipt.get("handover_id") or ""), str(receipt.get("from_provider") or ""),
                      str(receipt.get("to_provider") or ""), receipt.get("previous_revision"),
                      receipt.get("wave_id"), receipt.get("wave_epoch"))
            revision = int(handover["expected_revision"]) + 1
            if (actual != expected or receipt.get("schema") != 1
                    or receipt.get("provider_revision") != revision
                    or receipt.get("provider_changed") is not True
                    or receipt.get("execution_authorized") is not False
                    or receipt.get("old_provider_fenced_by_revision") is not True
                    or int(control.get("revision") or 0) != revision
                    or str(control.get("selected_provider") or "") != str(handover["to_provider"])
                    or handover.get("committed_revision") != revision):
                return jsonify({"ok": False, "verified": False, "error": "Commit receipt and current provider authority disagree; execution must remain blocked."}), 409
            if (str(wave.get("state") or "") != "ACTIVE"
                    or int(wave.get("active_wave") or 0) != int(handover["wave_id"])
                    or int(wave.get("epoch") or -1) != int(handover["wave_epoch"])):
                return jsonify({"ok": False, "verified": False, "error": "Wave authority changed after provider commit; execution must remain blocked."}), 409
            try:
                shared = read_wave_authority()
            except Exception:
                return jsonify({"ok": False, "verified": False, "error": "Canonical shared wave/provider authority could not be independently read."}), 503
            if (str(shared.get("selected_provider") or "") != str(handover["to_provider"])
                    or int(shared.get("provider_revision") or 0) != revision
                    or int(shared.get("active_wave") or 0) != int(handover["wave_id"])
                    or int(shared.get("epoch") or -1) != int(handover["wave_epoch"])
                    or str(shared.get("state") or "") != "ACTIVE"):
                return jsonify({"ok": False, "verified": False, "error": "Independent shared authority read disagrees with the commit; execution must remain blocked."}), 409
            # Proportion 18: probe the exact active BOT wave with a signed
            # WEB-to-BOT request. This confirms the live BOT process can read
            # the same canonical provider revision; it is not broker proof.
            try:
                bot_runtime = bot_admin_client.request(
                    "POST", "/api/v1/web/provider-authority/runtime-confirmation",
                    str(actor.id), "admin",
                    {"handover_id": handover_id,
                     "selected_provider": str(handover["to_provider"]),
                     "provider_revision": revision,
                     "wave_id": int(handover["wave_id"]),
                     "wave_epoch": int(handover["wave_epoch"])})
            except Exception:
                app.logger.exception("PROVIDER_HANDOVER_BOT_RUNTIME_PROBE_FAILED handover_id=%s", handover_id)
                return jsonify({"ok": False, "verified": False,
                                "error": "Live BOT runtime confirmation failed; execution must remain blocked."}), 503
            if (not isinstance(bot_runtime, dict)
                    or bot_runtime.get("ok") is not True
                    or bot_runtime.get("runtime_confirmed") is not True
                    or bot_runtime.get("handover_id") != handover_id
                    or bot_runtime.get("selected_provider") != str(handover["to_provider"])
                    or bot_runtime.get("provider_revision") != revision
                    or bot_runtime.get("wave_id") != int(handover["wave_id"])
                    or bot_runtime.get("wave_epoch") != int(handover["wave_epoch"])
                    or bot_runtime.get("execution_authorized") is not False):
                return jsonify({"ok": False, "verified": False,
                                "error": "Live BOT runtime and committed authority disagree; execution must remain blocked."}), 409
            return jsonify({"ok": True, "verified": True, "handover_id": handover_id,
                            "provider_revision": revision, "wave_id": int(handover["wave_id"]),
                            "wave_epoch": int(handover["wave_epoch"]),
                            "commit_receipt_signature_valid": True,
                            "shared_authority_matches": True,
                            "old_provider_fenced_by_revision": True,
                            "bot_runtime_confirmation": "CONFIRMED",
                            "bot_runtime": bot_runtime,
                            "broker_confirmation": "NOT_PERFORMED",
                            "execution_authorized": False,
                            "message": "Shared WEB authority and signed commit receipt agree. BOT runtime and broker acceptance still require separate live verification."}), 200
        except Exception:
            app.logger.exception("PROVIDER_HANDOVER_POST_COMMIT_VERIFY_FAILED handover_id=%s", handover_id)
            return jsonify({"ok": False, "verified": False, "error": "Post-commit verification could not be completed; keep execution blocked."}), 503

    @app.post("/api/admin/provider-control/handover/reconcile")
    def admin_provider_control_handover_reconcile():
        """Read-only crash/restart recovery classification for one handover.

        It never retries BOT calls, rewrites records, switches providers,
        clears fences, or enables execution.
        """
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        handover_id = str(data.get("handover_id") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F-]{36}", handover_id):
            return jsonify({"ok": False, "error": "A valid handover_id is required."}), 400
        secret = os.environ.get("WEB_SHARED_SECRET", "")
        if len(secret.encode("utf-8")) < 32:
            return jsonify({"ok": False, "error": "Strong WEB_SHARED_SECRET is required for recovery verification."}), 503
        try:
            with db() as con:
                control = con.execute("SELECT selected_provider,revision FROM execution_provider_control WHERE singleton_id=1").fetchone()
                wave = con.execute("SELECT active_wave,epoch,state FROM gs_wave_control WHERE control_id=1").fetchone()
                handover = con.execute(
                    "SELECT id,from_provider,to_provider,expected_revision,wave_id,wave_epoch,state,"
                    "bot_ack_json,bot_ack_signature,destination_readiness_json,destination_readiness_signature,"
                    "committed_revision,commit_receipt_json,commit_receipt_signature "
                    "FROM execution_provider_handover WHERE id=%s", (handover_id,)).fetchone()
            if not control or not wave or not handover:
                return jsonify({"ok": False, "error": "Canonical authority or handover record is unavailable; keep execution blocked."}), 503
            recovery = _classify_provider_handover_recovery(handover, control, wave, secret)
            recovery.update({"ok": True, "handover_id": handover_id,
                "selected_provider": str(control.get("selected_provider") or ""),
                "provider_revision": int(control.get("revision") or 0),
                "wave_id": int(wave.get("active_wave") or 0),
                "wave_epoch": int(wave.get("epoch") or -1),
                "handover_state": str(handover.get("state") or ""),
                "provider_changed_by_reconcile": False, "execution_authorized": False})
            return jsonify(recovery), 200
        except Exception:
            app.logger.exception("PROVIDER_HANDOVER_RECOVERY_CLASSIFICATION_FAILED handover_id=%s", handover_id)
            return jsonify({"ok": False, "error": "Recovery classification failed; do not assume a provider switch or resume execution."}), 503

    @app.get("/api/admin/provider-control")
    def admin_provider_control():
        """Return safe provider readiness metadata; never return the master token."""
        denied = require_admin_user()
        if denied:
            return denied
        with db() as con:
            row = con.execute(
                "SELECT selected_provider, revision, updated_at FROM execution_provider_control WHERE singleton_id = 1"
            ).fetchone()
            handover_row = con.execute(
                "SELECT id, from_provider, to_provider, expected_revision, wave_id, wave_epoch, state, blocker_codes, bot_ack_json, bot_ack_signature, bot_ack_at, destination_readiness_json, destination_readiness_signature, destination_readiness_at, committed_revision, committed_at, committed_by, commit_receipt_json, commit_receipt_signature, requested_by, created_at, updated_at FROM execution_provider_handover ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
            mapping_count = con.execute(
                "SELECT COUNT(*) AS n FROM execution_provider_accounts"
            ).fetchone()["n"]
            states = con.execute(
                "SELECT provisioning_state, COUNT(*) AS n FROM execution_provider_accounts GROUP BY provisioning_state"
            ).fetchall()
            ownership_states = con.execute(
                "SELECT ownership_state, COUNT(*) AS n FROM execution_provider_accounts GROUP BY ownership_state"
            ).fetchall()
            recent_accounts = con.execute(
                """SELECT e.id, e.mt5_login, e.broker_server, e.metaapi_account_id,
                          e.provisioning_state, e.metaapi_state, e.metaapi_connection_status,
                          e.metaapi_last_error, e.metaapi_health_status,
                          e.metaapi_health_error, e.metaapi_terminal_sync_status,
                          e.metaapi_terminal_snapshot_at,
                          e.metaapi_last_checked_at, e.created_at, u.email AS customer_email
                     FROM execution_provider_accounts e
                     JOIN users u ON u.id=e.user_id
                    ORDER BY e.updated_at DESC LIMIT 100"""
            ).fetchall()
        selected = str((row or {}).get("selected_provider") or DEFAULT_EXECUTION_PROVIDER)
        if selected not in EXECUTION_PROVIDERS:
            selected = DEFAULT_EXECUTION_PROVIDER
        token_configured = bool(METAAPI_MASTER_TOKEN)
        quota_snapshot = {"status": "NOT_QUERIED", "regions": []}
        if token_configured:
            try:
                quota_status, quota_data, _ = _metaapi_request("GET", "/users/current/quotas")
                if quota_status == 200 and isinstance(quota_data, list):
                    quota_snapshot = {
                        "status": "LIVE",
                        "regions": [
                            {
                                "region": str(item.get("region") or "unknown"),
                                "max_accounts": int((item.get("maxAccounts") or {}).get("quota") or 0),
                                "accounts_usage_percent": float((item.get("maxAccounts") or {}).get("usageInPercents") or 0),
                                "max_deployed_g1_accounts": int((item.get("maxDeployedG1Accounts") or {}).get("quota") or 0),
                                "deployed_g1_usage_percent": float((item.get("maxDeployedG1Accounts") or {}).get("usageInPercents") or 0),
                                "max_deployed_g2_accounts": int((item.get("maxDeployedG2Accounts") or {}).get("quota") or 0),
                                "deployed_g2_usage_percent": float((item.get("maxDeployedG2Accounts") or {}).get("usageInPercents") or 0),
                            }
                            for item in quota_data if isinstance(item, dict)
                        ],
                    }
                else:
                    quota_snapshot = {"status": "UNAVAILABLE", "regions": []}
            except MetaApiProvisioningError as exc:
                quota_snapshot = {"status": exc.code, "regions": []}
            except Exception:
                quota_snapshot = {"status": "UNAVAILABLE", "regions": []}
        try:
            shared_authority = read_wave_authority()
            authority_status = {
                "available": True,
                "active_wave": int(shared_authority["active_wave"]),
                "wave_epoch": int(shared_authority["epoch"]),
                "wave_state": str(shared_authority["state"]),
                "selected_provider": str(shared_authority["selected_provider"]),
                "provider_revision": int(shared_authority["provider_revision"]),
            }
        except Exception:
            authority_status = {"available": False, "routing_allowed": False}
        return jsonify({
            "ok": True,
            "contract_version": EXECUTION_PROVIDER_CONTRACT_VERSION,
            "selected_provider": selected,
            "default_provider": DEFAULT_EXECUTION_PROVIDER,
            "supported_providers": list(EXECUTION_PROVIDERS),
            "provider_switching_enabled": False,
            "execution_enabled": False,
            "trade_adapter_configured": True,
            "trade_adapter_enabled": bool(METAAPI_TRADE_EXECUTION_ENABLED),
            "bot_dispatch_enabled": bool(METAAPI_BOT_DISPATCH_ENABLED),
            "bot_dispatch_default_safe": not bool(METAAPI_BOT_DISPATCH_ENABLED),
            "trade_adapter_default_safe": not bool(METAAPI_TRADE_EXECUTION_ENABLED),
            "switching_note": "Destination readiness can now be probed and durably attested after signed BOT quiescence. Provider authority switching and automatic execution remain disabled until the later atomic-switch and live-acceptance proportions.",
            "metaapi": {
                "master_token_configured": token_configured,
                "master_token_masked": ("••••••••" + METAAPI_MASTER_TOKEN[-4:]) if token_configured else None,
                "region_configured": bool(METAAPI_REGION),
                "region": METAAPI_REGION or None,
                "token_exposed": False,
                "billing_status": "NOT_QUERIED",
                "plan_status": "NOT_QUERIED",
                "usage_status": "NOT_QUERIED",
                "provisioning_api_configured": bool(METAAPI_MASTER_TOKEN),
                "credential_encryption_configured": bool(METAAPI_CREDENTIALS_FERNET_KEY),
                "provisioning_api_url_configured": bool(METAAPI_PROVISIONING_URL),
                "client_api_configured": bool(METAAPI_CLIENT_API_URL),
                "client_api_url_host": __import__("urllib.parse", fromlist=["urlsplit"]).urlsplit(METAAPI_CLIENT_API_URL).hostname if METAAPI_CLIENT_API_URL else None,
                "quota": quota_snapshot,
            },
            "client_account_mapping": {
                "count": int(mapping_count),
                "provisioning_states": {str(item["provisioning_state"]): int(item["n"]) for item in states},
                "ownership_states": {str(item["ownership_state"]): int(item["n"]) for item in ownership_states},
                "ownership_conflicts_require_owner_resolution": True,
                "recent_accounts": [
                    {
                        "account_id": str(item["id"]),
                        "customer_email": str(item["customer_email"]),
                        "mt5_login": str(item["mt5_login"]),
                        "broker_server": str(item["broker_server"]),
                        "metaapi_account_id": item["metaapi_account_id"],
                        "provisioning_state": str(item["provisioning_state"]),
                        "metaapi_state": item["metaapi_state"],
                        "connection_status": item["metaapi_connection_status"],
                        "last_error_code": item["metaapi_last_error"],
                        "health_status": item["metaapi_health_status"],
                        "health_error": item["metaapi_health_error"],
                        "terminal_sync_status": item["metaapi_terminal_sync_status"],
                        "terminal_snapshot_at": item["metaapi_terminal_snapshot_at"],
                        "last_checked_at": item["metaapi_last_checked_at"],
                        "created_at": item["created_at"],
                    }
                    for item in recent_accounts
                ],
                "one_platform_master_token": True,
                "separate_client_account_ids": True,
            },
            "handover": ({
                "id": str(handover_row["id"]),
                "from_provider": str(handover_row["from_provider"]),
                "to_provider": str(handover_row["to_provider"]),
                "expected_revision": int(handover_row["expected_revision"]),
                "wave_id": int(handover_row["wave_id"]),
                "wave_epoch": int(handover_row["wave_epoch"]),
                "state": str(handover_row["state"]),
                "blocker_codes": handover_row["blocker_codes"],
                "destination_readiness": handover_row.get("destination_readiness_json"),
                "destination_readiness_at": handover_row.get("destination_readiness_at"),
                "destination_readiness_signature_present": bool(handover_row.get("destination_readiness_signature")),
                "committed_revision": handover_row.get("committed_revision"),
                "committed_at": handover_row.get("committed_at"),
                "commit_receipt_signature_present": bool(handover_row.get("commit_receipt_signature")),
                "bot_ack_at": handover_row.get("bot_ack_at"),
                "requested_by": str(handover_row["requested_by"]),
                "created_at": handover_row["created_at"],
                "updated_at": handover_row["updated_at"],
            } if handover_row else None),
            "revision": int((row or {}).get("revision") or 1),
            "updated_at": (row or {}).get("updated_at"),
            "active_wave_authority_required": True,
            "wave_authority_source": "shared Render/Neon authority",
            "shared_authority": authority_status,
            "account_ownership_model": "one normalized MT5 login + broker-server identity can be claimed by only one platform customer; legacy duplicates are quarantined",
        })

    @app.get("/api/admin/whatsapp/users")
    def admin_whatsapp_users():
        denied = require_admin_user()
        if denied:
            return denied

        with db() as con:
            rows = con.execute(
                """
                SELECT u.id, u.email, u.notification_eligible,
                       u.created_at,
                       n.status AS latest_notification_status,
                       n.created_at AS latest_notification_at,
                       n.sent_at AS latest_notification_sent_at
                FROM users u
                LEFT JOIN LATERAL (
                    SELECT status, created_at, sent_at
                    FROM whatsapp_notification_outbox
                    WHERE user_id = u.id
                    ORDER BY created_at DESC
                    LIMIT 1
                ) n ON TRUE
                WHERE u.role = 'customer'
                ORDER BY u.created_at DESC
                LIMIT 500
                """
            ).fetchall()

        return jsonify({
            "users": [
                {
                    "id": row["id"],
                    "email": row["email"],
                    "notification_eligible": bool(row["notification_eligible"]),
                    "created_at": row["created_at"],
                    "latest_notification_status": row["latest_notification_status"],
                    "latest_notification_at": row["latest_notification_at"],
                    "latest_notification_sent_at": row["latest_notification_sent_at"],
                }
                for row in rows
            ]
        })

    @app.patch("/api/admin/whatsapp/users/<user_id>/eligibility")
    def admin_set_whatsapp_eligibility(user_id):
        denied = require_admin_user()
        if denied:
            return denied

        data = request.get_json(silent=True) or {}
        eligible = data.get("eligible")
        if not isinstance(eligible, bool):
            return jsonify({"error": "'eligible' must be true or false."}), 400

        with db() as con:
            row = con.execute(
                """
                UPDATE users
                SET notification_eligible = %s
                WHERE id = %s AND role = 'customer'
                RETURNING id, email, notification_eligible
                """,
                (eligible, user_id),
            ).fetchone()

        if not row:
            return jsonify({"error": "Customer account was not found."}), 404

        return jsonify({
            "ok": True,
            "user": {
                "id": row["id"],
                "email": row["email"],
                "notification_eligible": bool(row["notification_eligible"]),
            },
        })

    @app.get("/api/admin/whatsapp/notifications")
    def admin_whatsapp_notifications():
        denied = require_admin_user()
        if denied:
            return denied

        try:
            limit = int(request.args.get("limit", "100"))
        except (TypeError, ValueError):
            limit = 100
        limit = max(1, min(limit, 500))
        status = str(request.args.get("status", "")).strip().lower()
        allowed_statuses = {"pending", "sending", "sent", "failed", "skipped"}
        if status and status not in allowed_statuses:
            return jsonify({"error": "Invalid notification status filter."}), 400

        with db() as con:
            if status:
                rows = con.execute(
                    """
                    SELECT n.id, n.user_id, u.email, n.recipient,
                           n.activation_id, n.status, n.attempts,
                           n.created_at, n.updated_at, n.sent_at, n.last_error
                    FROM whatsapp_notification_outbox n
                    JOIN users u ON u.id = n.user_id
                    WHERE n.status = %s
                    ORDER BY n.created_at DESC
                    LIMIT %s
                    """,
                    (status, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    """
                    SELECT n.id, n.user_id, u.email, n.recipient,
                           n.activation_id, n.status, n.attempts,
                           n.created_at, n.updated_at, n.sent_at, n.last_error
                    FROM whatsapp_notification_outbox n
                    JOIN users u ON u.id = n.user_id
                    ORDER BY n.created_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                ).fetchall()

        return jsonify({
            "notifications": [
                {
                    "id": row["id"],
                    "user_id": row["user_id"],
                    "email": row["email"],
                    "recipient": row["recipient"],
                    "activation_id": row["activation_id"],
                    "status": row["status"],
                    "attempts": row["attempts"],
                    "created_at": row["created_at"],
                    "updated_at": row["updated_at"],
                    "sent_at": row["sent_at"],
                    "last_error": row["last_error"],
                }
                for row in rows
            ],
            "whatsapp_configured": _whatsapp_is_configured(),
        })

    # Admin-only Companies management. All authorization is checked against the
    # authenticated database-backed user; browser-supplied roles are never trusted.
    def require_company_admin():
        user = getattr(g, "current_user", None)
        if not user or user.role != "admin" or not bool(user.is_active):
            return None, (jsonify({"error": "Administrator access is required."}), 403)
        return user, None

    def record_company_audit(con, admin, company_id, action, target=None, details=None):
        g.owner_audit_recorded = True
        actor_id = str(getattr(admin, "id", ""))
        actor_email = str(getattr(admin, "email", "") or "")
        con.execute(
            "INSERT INTO company_audit(id,company_id,actor_user_id,actor_email,action,target,details,created_at) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s)",
            (secrets.token_hex(16), company_id, actor_id, actor_email, action,
             str(target)[:200] if target is not None else None,
             json.dumps(details or {}, separators=(",", ":")), time.time()),
        )

    @app.get("/api/admin/companies")
    def admin_companies_list():
        admin, denied = require_company_admin()
        if denied: return denied
        with db() as con:
            rows = con.execute("""
                SELECT c.id, c.name, c.code, c.is_active, c.created_at, c.updated_at,
                       COUNT(DISTINCT cm.user_id) AS member_count
                FROM companies c LEFT JOIN company_members cm ON cm.company_id=c.id
                GROUP BY c.id ORDER BY c.created_at DESC
            """).fetchall()
        return jsonify({"companies": [dict(r) for r in rows]})

    @app.post("/api/admin/companies")
    def admin_companies_create():
        admin, denied = require_company_admin()
        if denied: return denied
        data = request.get_json(silent=True) or {}
        name = str(data.get("name", "")).strip()[:120]
        code = re.sub(r"[^A-Z0-9_-]", "", str(data.get("code", "")).strip().upper())[:32]
        if not name or not code:
            return jsonify({"error": "Company name and unique code are required."}), 400
        now = time.time(); cid = secrets.token_hex(16)
        try:
            with db() as con:
                con.execute("INSERT INTO companies(id,name,code,is_active,created_at,updated_at) VALUES(%s,%s,%s,TRUE,%s,%s)", (cid,name,code,now,now))
                record_company_audit(con, admin, cid, "company_created", code, {"name": name, "code": code})
        except pg_errors.UniqueViolation:
            return jsonify({"error": "That company code is already in use."}), 409
        return jsonify({"company": {"id":cid,"name":name,"code":code,"is_active":True,"created_at":now}}), 201

    @app.patch("/api/admin/companies/<company_id>")
    def admin_companies_update(company_id):
        admin, denied = require_company_admin()
        if denied: return denied
        data = request.get_json(silent=True) or {}; fields=[]; values=[]
        if "name" in data:
            name=str(data.get("name", "")).strip()[:120]
            if not name: return jsonify({"error":"Company name cannot be empty."}),400
            fields.append("name=%s"); values.append(name)
        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                return jsonify({"error": "is_active must be true or false."}), 400
            fields.append("is_active=%s"); values.append(data["is_active"])
        if not fields: return jsonify({"error":"No supported company fields supplied."}),400
        fields.append("updated_at=%s"); values.append(time.time()); values.append(company_id)
        with db() as con:
            cur=con.execute("UPDATE companies SET "+", ".join(fields)+" WHERE id=%s",tuple(values))
            if cur.rowcount == 0: return jsonify({"error":"Company not found."}),404
            record_company_audit(con, admin, company_id, "company_updated", company_id, {k: data[k] for k in ("name", "is_active") if k in data})
        return jsonify({"ok":True})

    @app.get("/api/admin/companies/<company_id>/audit")
    def admin_company_audit(company_id):
        admin, denied = require_company_admin()
        if denied: return denied
        with db() as con:
            company = con.execute("SELECT id FROM companies WHERE id=%s", (company_id,)).fetchone()
            if not company: return jsonify({"error": "Company not found."}), 404
            rows = con.execute(
                "SELECT id,actor_user_id,actor_email,action,target,details,created_at "
                "FROM company_audit WHERE company_id=%s ORDER BY created_at DESC LIMIT 200",
                (company_id,),
            ).fetchall()
        return jsonify({"audit": [dict(r) for r in rows]})

    @app.get("/api/admin/companies/customers")
    def admin_companies_customers():
        admin, denied = require_company_admin()
        if denied: return denied
        with db() as con:
            rows=con.execute("""
                SELECT u.id, u.email, u.created_at,
                       cm.company_id AS assigned_company_id,
                       c.name AS assigned_company_name
                FROM users u
                LEFT JOIN company_members cm ON cm.user_id=u.id
                LEFT JOIN companies c ON c.id=cm.company_id
                WHERE u.role='customer' AND u.is_active=TRUE
                ORDER BY u.email LIMIT 1000
            """).fetchall()
        return jsonify({"customers":[dict(r) for r in rows]})

    @app.get("/api/admin/companies/<company_id>/members")
    def admin_company_members(company_id):
        admin, denied = require_company_admin()
        if denied: return denied
        with db() as con:
            company=con.execute("SELECT id FROM companies WHERE id=%s",(company_id,)).fetchone()
            if not company: return jsonify({"error":"Company not found."}),404
            rows=con.execute("SELECT u.id AS user_id,u.email,cm.assigned_at FROM company_members cm JOIN users u ON u.id=cm.user_id WHERE cm.company_id=%s ORDER BY u.email",(company_id,)).fetchall()
        return jsonify({"members":[dict(r) for r in rows]})

    @app.post("/api/admin/companies/<company_id>/members")
    def admin_company_member_add(company_id):
        admin, denied = require_company_admin()
        if denied: return denied
        data=request.get_json(silent=True) or {}; uid=str(data.get("user_id", "")).strip()
        if not uid: return jsonify({"error":"Customer user_id is required."}),400
        now=time.time()
        with db() as con:
            company=con.execute("SELECT id,is_active FROM companies WHERE id=%s",(company_id,)).fetchone()
            user=con.execute("SELECT id,role,is_active FROM users WHERE id=%s",(uid,)).fetchone()
            if not company: return jsonify({"error":"Company not found."}),404
            if not company["is_active"]: return jsonify({"error":"Reactivate the company before assigning customers."}),409
            if not user or user["role"]!="customer" or not user["is_active"]: return jsonify({"error":"An active customer account is required."}),404
            cur=con.execute("INSERT INTO company_members(company_id,user_id,assigned_at,assigned_by) VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING",(company_id,uid,now,str(admin.id)))
            if cur.rowcount == 0:
                existing=con.execute("SELECT company_id FROM company_members WHERE user_id=%s",(uid,)).fetchone()
                if existing and str(existing["company_id"]) != str(company_id):
                    return jsonify({"error":"This customer is already assigned to another company. Remove the existing assignment first."}),409
            if cur.rowcount:
                record_company_audit(con, admin, company_id, "customer_assigned", uid, {"user_id": uid})
        return jsonify({"ok":True}),201

    @app.delete("/api/admin/companies/<company_id>/members/<user_id>")
    def admin_company_member_remove(company_id,user_id):
        admin, denied = require_company_admin()
        if denied: return denied
        with db() as con:
            cur = con.execute("DELETE FROM company_members WHERE company_id=%s AND user_id=%s",(company_id,user_id))
            if cur.rowcount:
                record_company_audit(con, admin, company_id, "customer_removed", user_id, {"user_id": user_id})
        return jsonify({"ok":True})

    # ------------------------------------------------------------------
    # Complete owner-admin API. All data is live PostgreSQL/BOT data;
    # no mock analytics or synthetic operational states are returned.
    # ------------------------------------------------------------------
    def owner_admin_or_response():
        denied = require_admin_user()
        return (None, denied) if denied else (g.current_user, None)

    @app.get("/api/admin/owner/session")
    def owner_admin_session():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        with db() as con:
            mfa_row = con.execute("SELECT owner_mfa_enabled,owner_mfa_enabled_at FROM users WHERE id=%s", (str(actor.id),)).fetchone()
            recovery_row = con.execute("SELECT COUNT(*) AS remaining FROM owner_mfa_recovery_codes WHERE user_id=%s AND used_at IS NULL", (str(actor.id),)).fetchone()
        return jsonify({
            "authorized": True,
            "owner": {"id": str(actor.id), "email": str(actor.email), "role": str(actor.role)},
            "mfa_enabled": bool(mfa_row and mfa_row["owner_mfa_enabled"]),
            "mfa_enabled_at": mfa_row["owner_mfa_enabled_at"] if mfa_row else None,
            "recovery_codes_remaining": int(recovery_row["remaining"] or 0) if recovery_row else 0,
            "generated_at": time.time(),
        })

    def record_owner_audit(con, actor, action, target_type, target_id=None, details=None):
        g.owner_audit_recorded = True
        con.execute(
            "INSERT INTO owner_admin_audit(id,actor_user_id,actor_email,action,target_type,target_id,details,created_at) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s::jsonb,%s)",
            (secrets.token_hex(16), str(actor.id), str(actor.email), action,
             target_type, str(target_id)[:200] if target_id is not None else None,
             json.dumps(details or {}, separators=(",", ":")), time.time()),
        )

    # Owner MFA setup and activation. These endpoints require an authenticated
    # owner session; setup secrets are returned once and encrypted in PostgreSQL.
    @app.get("/api/auth/mfa/setup")
    def owner_mfa_setup():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        with db() as con:
            row = con.execute("SELECT owner_mfa_enabled FROM users WHERE id=%s", (str(actor.id),)).fetchone()
            if row and row["owner_mfa_enabled"]:
                return jsonify({"error": "Owner MFA is already enabled."}), 409
            secret = generate_totp_secret()
            con.execute("UPDATE users SET owner_mfa_pending_secret_enc=%s WHERE id=%s",
                        (encrypt_owner_mfa_secret(secret), str(actor.id)))
        owner_email = str(actor.email)
        label = f"Gold Scalper:{owner_email}"
        issuer = "Gold Scalper"
        uri = f"otpauth://totp/{__import__('urllib.parse', fromlist=['quote']).quote(label)}?secret={secret}&issuer={__import__('urllib.parse', fromlist=['quote']).quote(issuer)}&algorithm=SHA1&digits=6&period=30"
        return jsonify({"secret": secret, "otpauth_uri": uri, "issuer": issuer, "account": owner_email, "period_seconds": 30})

    @app.post("/api/auth/mfa/enable")
    def owner_mfa_enable():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        supplied = str(data.get("code", "")).strip()
        with db() as con:
            row = con.execute("SELECT owner_mfa_enabled,owner_mfa_pending_secret_enc FROM users WHERE id=%s FOR UPDATE", (str(actor.id),)).fetchone()
            if not row:
                return jsonify({"error": "Owner account was not found."}), 404
            if row["owner_mfa_enabled"]:
                return jsonify({"error": "Owner MFA is already enabled."}), 409
            if not row["owner_mfa_pending_secret_enc"]:
                return jsonify({"error": "Start MFA setup again to generate a fresh authenticator secret."}), 400
            try:
                secret = decrypt_owner_mfa_secret(row["owner_mfa_pending_secret_enc"])
            except ValueError as exc:
                return jsonify({"error": str(exc)}), 500
            counter = verify_totp(secret, supplied)
            if counter is None:
                return jsonify({"error": "The authenticator code is incorrect or expired. Wait for the next code and try again."}), 400
            recovery_codes = generate_owner_recovery_codes()
            con.execute("UPDATE users SET owner_mfa_enabled=TRUE,owner_mfa_secret_enc=%s,owner_mfa_pending_secret_enc=NULL,owner_mfa_last_counter=%s,owner_mfa_enabled_at=%s WHERE id=%s",
                        (encrypt_owner_mfa_secret(secret), counter, time.time(), str(actor.id)))
            con.execute("DELETE FROM owner_mfa_recovery_codes WHERE user_id=%s", (str(actor.id),))
            for recovery in recovery_codes:
                con.execute("INSERT INTO owner_mfa_recovery_codes(user_id,code_hash,created_at) VALUES(%s,%s,%s)",
                            (str(actor.id), token_hash(recovery), time.time()))
            # Invalidate sessions created before MFA was enabled. The current
            # setup session remains usable until its access token expires.
            con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (str(actor.id),))
            record_owner_audit(con, actor, "owner_mfa_enabled", "owner", str(actor.id), {"recovery_codes_generated": len(recovery_codes)})
        return jsonify({"ok": True, "mfa_enabled": True, "recovery_codes": recovery_codes, "recovery_codes_remaining": len(recovery_codes)})

    @app.get("/api/admin/owner/overview")
    def owner_admin_overview():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        with db() as con:
            counts = con.execute("""
                SELECT COUNT(*) FILTER (WHERE u.role='customer') AS customers,
                       COUNT(*) FILTER (WHERE u.role='customer' AND u.is_active=TRUE
                           AND NOT COALESCE(c.is_banned,FALSE) AND NOT COALESCE(c.is_suspended,FALSE)
                           AND NOT COALESCE(c.web_blocked,FALSE)) AS active_customers,
                       COUNT(*) FILTER (WHERE u.role='customer' AND (u.is_active=FALSE
                           OR COALESCE(c.is_banned,FALSE) OR COALESCE(c.is_suspended,FALSE)
                           OR COALESCE(c.web_blocked,FALSE))) AS disabled_customers,
                       COUNT(*) FILTER (WHERE u.role='admin') AS admin_accounts
                FROM users u LEFT JOIN admin_user_controls c ON c.user_id=u.id
            """).fetchone()
            controls = con.execute("""
                SELECT COUNT(*) FILTER (WHERE is_banned) AS banned,
                       COUNT(*) FILTER (WHERE is_suspended) AS suspended,
                       COUNT(*) FILTER (WHERE web_blocked) AS web_blocked
                FROM admin_user_controls
            """).fetchone()
            sessions = con.execute("SELECT COUNT(*) AS active_sessions FROM refresh_tokens WHERE expires_at>%s", (time.time(),)).fetchone()
            latest = con.execute("SELECT id,actor_email,action,target_type,target_id,created_at FROM owner_admin_audit ORDER BY created_at DESC LIMIT 12").fetchall()
            companies = con.execute("SELECT COUNT(*) AS total, COUNT(*) FILTER (WHERE is_active) AS active FROM companies").fetchone()
        return jsonify({"overview": {**dict(counts), **dict(controls), **dict(sessions),
            "companies": int(companies["total"] or 0), "active_companies": int(companies["active"] or 0),
            "recent_admin_activity": [dict(x) for x in latest], "generated_at": time.time()}})

    @app.get("/api/admin/customers")
    def owner_admin_customers():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        try: limit = max(1, min(int(request.args.get("limit", "500")), 1000))
        except (TypeError, ValueError): limit = 500
        query = str(request.args.get("q", "")).strip().lower()[:200]
        with db() as con:
            rows = con.execute("""
                SELECT u.id,u.email,u.is_active,u.created_at,u.email_verified,u.notification_eligible,
                       COALESCE(c.is_banned,FALSE) AS is_banned,c.ban_reason,c.banned_at,c.banned_by,
                       COALESCE(c.is_suspended,FALSE) AS is_suspended,c.suspension_reason,c.suspended_at,c.suspended_by,
                       COALESCE(c.web_blocked,FALSE) AS web_blocked,c.web_block_reason,c.web_blocked_at,c.web_blocked_by,
                       COALESCE(c.bot_suspended,FALSE) AS bot_suspended,c.bot_suspend_reason,c.bot_suspended_at,c.bot_suspended_by,
                       cm.company_id,co.name AS company_name,
                       (SELECT COUNT(*) FROM refresh_tokens rt WHERE rt.user_id=u.id AND rt.expires_at>%s) AS active_sessions
                FROM users u
                LEFT JOIN admin_user_controls c ON c.user_id=u.id
                LEFT JOIN company_members cm ON cm.user_id=u.id
                LEFT JOIN companies co ON co.id=cm.company_id
                WHERE u.role='customer' AND (%s='' OR LOWER(u.email) LIKE %s OR u.id ILIKE %s)
                ORDER BY u.created_at DESC LIMIT %s
            """, (time.time(), query, f"%{query}%", f"%{query}%", limit)).fetchall()
        return jsonify({"customers": [dict(r) for r in rows]})

    @app.post("/api/admin/customers/<user_id>/control")
    def owner_admin_customer_control(user_id):
        actor, denied = owner_admin_or_response()
        if denied: return denied
        data = request.get_json(silent=True) or {}
        action = str(data.get("action", "")).strip().lower()
        reason = str(data.get("reason", "")).strip()[:500]
        allowed = {"ban", "unban", "suspend", "unsuspend", "block_web", "unblock_web", "restore", "disable_account", "enable_account", "suspend_bot", "restore_bot"}
        if action not in allowed: return jsonify({"error": "Unsupported customer control action."}), 400
        if action in {"ban", "suspend", "block_web", "disable_account", "suspend_bot"} and len(reason) < 4:
            return jsonify({"error": "A reason of at least four characters is required."}), 400
        now = time.time()
        with db() as con:
            target = con.execute("SELECT id,email,role FROM users WHERE id=%s FOR UPDATE", (user_id,)).fetchone()
            if not target or target["role"] != "customer": return jsonify({"error": "Customer not found."}), 404
            if action == "ban":
                con.execute("""INSERT INTO admin_user_controls(user_id,is_banned,ban_reason,banned_at,banned_by,updated_at)
                    VALUES(%s,TRUE,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET is_banned=TRUE,ban_reason=EXCLUDED.ban_reason,banned_at=EXCLUDED.banned_at,banned_by=EXCLUDED.banned_by,updated_at=EXCLUDED.updated_at""", (user_id,reason,now,str(actor.id),now))
            elif action == "unban": con.execute("UPDATE admin_user_controls SET is_banned=FALSE,ban_reason=NULL,banned_at=NULL,banned_by=NULL,updated_at=%s WHERE user_id=%s", (now,user_id))
            elif action == "suspend":
                con.execute("""INSERT INTO admin_user_controls(user_id,is_suspended,suspension_reason,suspended_at,suspended_by,updated_at)
                    VALUES(%s,TRUE,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET is_suspended=TRUE,suspension_reason=EXCLUDED.suspension_reason,suspended_at=EXCLUDED.suspended_at,suspended_by=EXCLUDED.suspended_by,updated_at=EXCLUDED.updated_at""", (user_id,reason,now,str(actor.id),now))
            elif action == "unsuspend": con.execute("UPDATE admin_user_controls SET is_suspended=FALSE,suspension_reason=NULL,suspended_at=NULL,suspended_by=NULL,updated_at=%s WHERE user_id=%s", (now,user_id))
            elif action == "block_web":
                con.execute("""INSERT INTO admin_user_controls(user_id,web_blocked,web_block_reason,web_blocked_at,web_blocked_by,updated_at)
                    VALUES(%s,TRUE,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET web_blocked=TRUE,web_block_reason=EXCLUDED.web_block_reason,web_blocked_at=EXCLUDED.web_blocked_at,web_blocked_by=EXCLUDED.web_blocked_by,updated_at=EXCLUDED.updated_at""", (user_id,reason,now,str(actor.id),now))
            elif action == "unblock_web": con.execute("UPDATE admin_user_controls SET web_blocked=FALSE,web_block_reason=NULL,web_blocked_at=NULL,web_blocked_by=NULL,updated_at=%s WHERE user_id=%s", (now,user_id))
            elif action == "suspend_bot":
                con.execute("""INSERT INTO admin_user_controls(user_id,bot_suspended,bot_suspend_reason,bot_suspended_at,bot_suspended_by,updated_at)
                    VALUES(%s,TRUE,%s,%s,%s,%s) ON CONFLICT(user_id) DO UPDATE SET bot_suspended=TRUE,bot_suspend_reason=EXCLUDED.bot_suspend_reason,bot_suspended_at=EXCLUDED.bot_suspended_at,bot_suspended_by=EXCLUDED.bot_suspended_by,updated_at=EXCLUDED.updated_at""", (user_id,reason,now,str(actor.id),now))
            elif action == "restore_bot":
                con.execute("UPDATE admin_user_controls SET bot_suspended=FALSE,bot_suspend_reason=NULL,bot_suspended_at=NULL,bot_suspended_by=NULL,updated_at=%s WHERE user_id=%s", (now,user_id))
            elif action == "restore":
                con.execute("UPDATE admin_user_controls SET is_banned=FALSE,ban_reason=NULL,banned_at=NULL,banned_by=NULL,is_suspended=FALSE,suspension_reason=NULL,suspended_at=NULL,suspended_by=NULL,web_blocked=FALSE,web_block_reason=NULL,web_blocked_at=NULL,web_blocked_by=NULL,bot_suspended=FALSE,bot_suspend_reason=NULL,bot_suspended_at=NULL,bot_suspended_by=NULL,updated_at=%s WHERE user_id=%s", (now,user_id))
                con.execute("UPDATE users SET is_active=TRUE,token_version=token_version+1 WHERE id=%s", (user_id,))
                con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (user_id,))
            elif action == "disable_account":
                con.execute("UPDATE users SET is_active=FALSE WHERE id=%s", (user_id,))
            elif action == "enable_account": con.execute("UPDATE users SET is_active=TRUE,token_version=token_version+1 WHERE id=%s", (user_id,))
            # Lock out existing WEB sessions immediately for access restrictions.
            if action in {"ban", "suspend", "block_web", "disable_account"}:
                con.execute("UPDATE users SET token_version=token_version+1 WHERE id=%s", (user_id,))
                con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (user_id,))

            # BOT account suspension is an actual signed BOT API operation, not a UI-only flag.
            if action in {"ban", "disable_account", "suspend", "unsuspend", "suspend_bot", "restore", "restore_bot", "enable_account", "unban"}:
                state = con.execute("SELECT is_active FROM users WHERE id=%s", (user_id,)).fetchone()
                flags = con.execute("SELECT is_banned,is_suspended,bot_suspended FROM admin_user_controls WHERE user_id=%s", (user_id,)).fetchone()
                bot_active = bool(state and state["is_active"] and flags
                                  and not flags["is_banned"] and not flags["is_suspended"] and not flags["bot_suspended"])
                if not flags:
                    bot_active = bool(state and state["is_active"])
                bot_admin_client.request("POST", "/api/v1/web/users/sync", str(actor.id), "admin",
                    {"user_id": user_id, "is_active": bot_active, "email": target["email"]})
            record_owner_audit(con, actor, "customer_"+action, "customer", user_id, {"email": target["email"], "reason": reason})
        return jsonify({"ok": True, "action": action, "user_id": user_id})

    @app.post("/api/admin/customers/<user_id>/sessions/revoke")
    def owner_admin_revoke_customer_sessions(user_id):
        actor, denied = owner_admin_or_response()
        if denied: return denied
        with db() as con:
            target = con.execute("SELECT id,email FROM users WHERE id=%s AND role='customer' FOR UPDATE", (user_id,)).fetchone()
            if not target: return jsonify({"error": "Customer not found."}), 404
            con.execute("UPDATE users SET token_version=token_version+1 WHERE id=%s", (user_id,))
            cur = con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (user_id,))
            record_owner_audit(con, actor, "customer_sessions_revoked", "customer", user_id, {"email": target["email"], "revoked_refresh_sessions": cur.rowcount})
        return jsonify({"ok": True, "sessions_revoked": cur.rowcount})

    @app.get("/api/admin/customers/<user_id>/history")
    def owner_admin_customer_history(user_id):
        actor, denied = owner_admin_or_response()
        if denied: return denied
        try:
            limit = max(1, min(int(request.args.get("limit", "100")), 500))
        except (TypeError, ValueError):
            limit = 100
        with db() as con:
            target = con.execute(
                "SELECT id,email FROM users WHERE id=%s AND role='customer'", (user_id,)
            ).fetchone()
            if not target:
                return jsonify({"error": "Customer not found."}), 404
            rows = con.execute("""
                SELECT id,actor_user_id,actor_email,action,target_type,target_id,details,created_at
                FROM owner_admin_audit
                WHERE target_type='customer' AND target_id=%s
                ORDER BY created_at DESC LIMIT %s
            """, (user_id, limit)).fetchall()
        return jsonify({"customer": {"id": target["id"], "email": target["email"]},
                        "history": [dict(row) for row in rows]})

    @app.get("/api/admin/audit-history")
    def owner_admin_audit_history():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        try: limit = max(1, min(int(request.args.get("limit", "250")), 1000))
        except (TypeError, ValueError): limit = 250
        with db() as con:
            rows = con.execute("SELECT id,actor_user_id,actor_email,action,target_type,target_id,details,created_at FROM owner_admin_audit ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()
            company_rows = con.execute("SELECT id,actor_user_id,actor_email,action,target,details,created_at FROM company_audit ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()
        merged = [dict(r, source="owner") for r in rows] + [dict(r, source="company") for r in company_rows]
        merged.sort(key=lambda r: float(r.get("created_at") or 0), reverse=True)
        return jsonify({"audit": merged[:limit]})

    @app.get("/api/admin/security")
    def owner_admin_security():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        with db() as con:
            flagged = con.execute("""SELECT u.id,u.email,COALESCE(c.is_banned,FALSE) AS is_banned,
                COALESCE(c.is_suspended,FALSE) AS is_suspended,COALESCE(c.web_blocked,FALSE) AS web_blocked,
                COALESCE(c.bot_suspended,FALSE) AS bot_suspended,
                c.ban_reason,c.suspension_reason,c.web_block_reason,c.bot_suspend_reason,c.updated_at
                FROM admin_user_controls c JOIN users u ON u.id=c.user_id
                WHERE c.is_banned OR c.is_suspended OR c.web_blocked OR c.bot_suspended ORDER BY c.updated_at DESC LIMIT 300""").fetchall()
            attempts = con.execute("SELECT COUNT(*) AS attempts_15m FROM auth_attempts WHERE attempted_at>%s", (time.time()-900,)).fetchone()
            sessions = con.execute("SELECT COUNT(*) AS live_refresh_sessions FROM refresh_tokens WHERE expires_at>%s", (time.time(),)).fetchone()
            recent = con.execute("SELECT id,actor_email,action,target_type,target_id,created_at FROM owner_admin_audit ORDER BY created_at DESC LIMIT 30").fetchall()
            mfa_row = con.execute("SELECT owner_mfa_enabled FROM users WHERE id=%s", (str(actor.id),)).fetchone()
        mfa_enabled = bool(mfa_row and mfa_row["owner_mfa_enabled"])
        return jsonify({"flagged_customers":[dict(r) for r in flagged],"auth_attempts_15m":int(attempts["attempts_15m"] or 0),"live_refresh_sessions":int(sessions["live_refresh_sessions"] or 0),"recent_admin_actions":[dict(r) for r in recent],"mfa_enabled":mfa_enabled,"mfa_status":"Owner authenticator MFA is enabled and required at sign-in." if mfa_enabled else "Owner authenticator MFA has not been enabled yet."})

    @app.get("/api/admin/live-activity")
    def owner_admin_live_activity():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        with db() as con:
            recent = con.execute("SELECT id,actor_email,action,target_type,target_id,created_at FROM owner_admin_audit ORDER BY created_at DESC LIMIT 100").fetchall()
            sessions = con.execute("SELECT COUNT(*) AS count FROM refresh_tokens WHERE expires_at>%s", (time.time(),)).fetchone()
            users = con.execute("SELECT COUNT(*) AS count FROM users WHERE created_at>%s", (time.time()-86400,)).fetchone()
        return jsonify({"activity":[dict(r) for r in recent],"active_refresh_sessions":int(sessions["count"] or 0),"registrations_last_24h":int(users["count"] or 0),"generated_at":time.time()})

    @app.get("/api/admin/analytics")
    def owner_admin_analytics():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        with db() as con:
            users = con.execute("SELECT COUNT(*) AS total,COUNT(*) FILTER (WHERE role='customer') AS customers,COUNT(*) FILTER (WHERE role='customer' AND created_at>%s) AS new_24h FROM users", (time.time()-86400,)).fetchone()
            controls = con.execute("SELECT COUNT(*) FILTER (WHERE is_banned) AS banned,COUNT(*) FILTER (WHERE is_suspended) AS suspended,COUNT(*) FILTER (WHERE web_blocked) AS blocked,COUNT(*) FILTER (WHERE bot_suspended) AS bot_suspended FROM admin_user_controls").fetchone()
            companies = con.execute("SELECT COUNT(*) AS total,COUNT(*) FILTER (WHERE is_active) AS active FROM companies").fetchone()
            notices = con.execute("SELECT COUNT(*) AS total,COUNT(*) FILTER (WHERE status='sent') AS sent,COUNT(*) FILTER (WHERE status='failed') AS failed FROM whatsapp_notification_outbox").fetchone()
        return jsonify({"users":dict(users),"access_controls":dict(controls),"companies":dict(companies),"whatsapp_notifications":dict(notices),"generated_at":time.time(),"source":"PostgreSQL records; BOT trading metrics are available from the BOT admin endpoints."})

    @app.get("/api/admin/search")
    def owner_admin_global_search():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        q = str(request.args.get("q", "")).strip()[:200]
        if len(q) < 2: return jsonify({"customers":[],"audit":[]})
        pattern = "%"+q.lower()+"%"
        with db() as con:
            customers = con.execute("SELECT id,email,created_at,is_active FROM users WHERE role='customer' AND (LOWER(email) LIKE %s OR id ILIKE %s) ORDER BY created_at DESC LIMIT 50", (pattern,pattern)).fetchall()
            audit = con.execute("SELECT id,actor_email,action,target_type,target_id,created_at FROM owner_admin_audit WHERE LOWER(actor_email) LIKE %s OR LOWER(action) LIKE %s OR LOWER(COALESCE(target_id,'')) LIKE %s ORDER BY created_at DESC LIMIT 50", (pattern,pattern,pattern)).fetchall()
        return jsonify({"customers":[dict(r) for r in customers],"audit":[dict(r) for r in audit]})

    @app.get("/api/admin/system-configuration")
    def owner_admin_system_configuration():
        actor, denied = owner_admin_or_response()
        if denied: return denied
        smtp_configured = bool(os.environ.get("SMTP_HOST") and os.environ.get("SMTP_FROM"))
        with db() as con:
            owner_mfa_row = con.execute("SELECT owner_mfa_enabled FROM users WHERE id=%s", (str(actor.id),)).fetchone()
        config = {
            "service": APP_NAME, "environment": os.environ.get("RENDER_SERVICE_NAME", "unknown"),
            "database_configured": bool(DATABASE_URL),
            "bot_api_configured": bool(
                os.environ.get("BOT_API_URLS", "").strip()
                or os.environ.get("BOT_API_URL", "").startswith("https://")
            ),
            "bot_upstream_count": len([
                value for value in os.environ.get("BOT_API_URLS", "").split(",")
                if value.strip()
            ]) or (1 if os.environ.get("BOT_API_URL", "").startswith("https://") else 0),
            "jwt_secret_configured": len(JWT_SECRET) >= 32,
            "web_shared_secret_configured": len(os.environ.get("WEB_SHARED_SECRET", "")) >= 32,
            "owner_email_configured": bool(os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip()),
            "smtp_configured": smtp_configured, "whatsapp_configured": _whatsapp_is_configured(),
            "cors_origins_configured": bool(os.environ.get("CORS_ORIGINS", "").strip()),
            "mfa_enabled": bool(owner_mfa_row and owner_mfa_row["owner_mfa_enabled"]),
            "secret_values_exposed": False,
        }
        return jsonify({"configuration": config})


    # ------------------------------------------------------------------
    # WIX Gold Scalper EA API. This is intentionally isolated from the
    # existing Gold Scalper AI customer, connector, and BOT bridge APIs.
    # The EA calls authorize periodically; that request is also its heartbeat.
    # A WIX block denies NEW entries only. The EA continues managing positions.
    # ------------------------------------------------------------------
    def wix_online(last_seen):
        return bool(last_seen is not None and (time.time() - float(last_seen)) <= 90)

    WIX_DEFAULT_SETTINGS = {
        "enable_trading": True, "enable_buy": True, "enable_sell": True,
        "max_positions": 18, "cooldown_seconds": 3.0,
        "add_position_move_usd": 0.15, "base_sl_usd": 2.0, "base_tp_usd": 2.2,
    }

    def wix_public_result(authorized, reason="", installation_id=None, entries_allowed=False,
                         settings=None, settings_version=1):
        return jsonify({
            "authorized": bool(authorized),
            "entries_allowed": bool(entries_allowed),
            "existing_position_management_allowed": True,
            "installation_id": installation_id,
            "lease_seconds": 90,
            "settings": settings if isinstance(settings, dict) else dict(WIX_DEFAULT_SETTINGS),
            "settings_version": int(settings_version or 1),
            "reason": str(reason)[:240],
            "server_time": int(time.time()),
        }), 200

    @app.post("/api/wix/ea/authorize")
    def wix_ea_authorize():
        # WIX EA self-registers without a customer-facing licence key. If a legacy
        # key is supplied, its existing licence-bound authorization remains supported.
        if not rate_limit("wix-authorize:" + (request.remote_addr or "unknown"), 60, 60):
            return wix_public_result(False, "rate_limited")
        data = request.get_json(silent=True) or {}
        # Bind the WIX authorization request to the exact authority snapshot
        # discovered by the EA. This closes the discovery-to-POST wave-switch race.
        try:
            request_wave = int(data.get("wave_id", 0))
            request_epoch = int(data.get("wave_epoch", -1))
        except (TypeError, ValueError):
            return wix_public_result(False, "invalid_wave_identity")
        try:
            current_authority = read_wave_authority()
            local_wave = _configured_web_wave()
            local_service = _web_service_identity()
            if (current_authority.get("state") != "ACTIVE"
                    or int(current_authority.get("active_wave", 0)) != request_wave
                    or int(current_authority.get("epoch", -1)) != request_epoch
                    or local_wave != request_wave
                    or local_service != f"WEB{request_wave}"):
                return wix_public_result(False, "wave_authority_mismatch")
        except Exception:
            app.logger.exception("WIX_WAVE_AUTHORITY_CHECK_FAILED")
            return wix_public_result(False, "wave_authority_unavailable")
        license_key = str(data.get("license_key", "")).strip()
        try:
            login = int(data.get("login", 0))
            magic = int(data.get("magic", 9924102))
        except (TypeError, ValueError):
            return wix_public_result(False, "invalid_account_identity")
        server = str(data.get("server", "")).strip()[:200]
        company = str(data.get("company", "")).strip()[:200]
        symbol = str(data.get("symbol", "")).strip()[:64]
        terminal = str(data.get("terminal", "")).strip()[:500]
        machine_identity = str(data.get("machine_id", data.get("device_id", terminal))).strip()[:500]
        computer_name = str(data.get("computer_name", data.get("hostname", ""))).strip()[:160]
        operating_system = str(data.get("operating_system", data.get("os", ""))).strip()[:120]
        terminal_path = str(data.get("terminal_path", terminal)).strip()[:500]
        try:
            raw_positions = data.get("open_positions_count")
            open_positions_count = None if raw_positions in (None, "") else max(0, min(int(raw_positions), 10000))
        except (TypeError, ValueError):
            return wix_public_result(False, "invalid_open_positions_count")
        if login <= 0 or not server or (license_key and not (16 <= len(license_key) <= 256)):
            return wix_public_result(False, "invalid_account_identity")

        key_hash = hashlib.sha256(license_key.encode("utf-8")).hexdigest() if license_key else None
        terminal_fingerprint = hashlib.sha256(machine_identity.encode("utf-8")).hexdigest() if machine_identity else ""
        now = time.time()
        with db() as con:
            license_row = None
            if key_hash:
                license_row = con.execute(
                    "SELECT * FROM wix_license_keys WHERE key_hash=%s FOR UPDATE", (key_hash,)
                ).fetchone()
                if not license_row:
                    return wix_public_result(False, "license_invalid_or_expired")
                existing = con.execute(
                    "SELECT * FROM wix_installations WHERE license_id=%s AND mt5_login=%s AND broker_server=%s AND terminal_fingerprint=%s FOR UPDATE",
                    (license_row["license_id"], login, server, terminal_fingerprint),
                ).fetchone()
                if not existing and terminal_fingerprint:
                    existing = con.execute(
                        "SELECT * FROM wix_installations WHERE license_id=%s AND mt5_login=%s AND broker_server=%s AND terminal_fingerprint='' FOR UPDATE",
                        (license_row["license_id"], login, server),
                    ).fetchone()
            else:
                existing = con.execute(
                    "SELECT * FROM wix_installations WHERE license_id IS NULL AND mt5_login=%s AND broker_server=%s AND terminal_fingerprint=%s FOR UPDATE",
                    (login, server, terminal_fingerprint),
                ).fetchone()

            if license_row and (license_row["status"] != "active" or
                    (license_row["expires_at"] is not None and float(license_row["expires_at"]) <= now)):
                reason = "license_revoked" if license_row["status"] != "active" else "license_expired"
                if existing:
                    con.execute("UPDATE wix_installations SET connection_status='ONLINE',last_seen=%s,last_auth_at=%s,last_auth_reason=%s,open_positions_count=COALESCE(%s,open_positions_count),updated_at=%s WHERE installation_id=%s",
                                (now, now, reason, open_positions_count, now, existing["installation_id"]))
                    return wix_public_result(False, reason, existing["installation_id"], False,
                                             dict(existing.get("remote_settings") or WIX_DEFAULT_SETTINGS), existing.get("settings_version", 1))
                return wix_public_result(False, reason)

            if not existing:
                if license_row:
                    count_row = con.execute("SELECT COUNT(DISTINCT (mt5_login, broker_server)) AS n FROM wix_installations WHERE license_id=%s", (license_row["license_id"],)).fetchone()
                    if int(count_row["n"] or 0) >= int(license_row["max_accounts"]):
                        return wix_public_result(False, "license_account_limit_reached")
                    identity_scope = license_row["license_id"]
                    customer_id = license_row["customer_id"]
                    customer_email = license_row["customer_email"] or ""
                else:
                    identity_scope = "AUTO-OWNER"
                    customer_id = None
                    customer_email = ""
                installation_id = hashlib.sha256(
                    f"WIX|{identity_scope}|{login}|{server}|{terminal_fingerprint or 'legacy-terminal'}".encode("utf-8")
                ).hexdigest()[:40]
                con.execute("""
                    INSERT INTO wix_installations
                    (installation_id,license_id,customer_id,customer_email,mt5_login,broker_server,
                     broker_company,symbol,magic_number,terminal_fingerprint,computer_name,
                     operating_system,terminal_path,ea_version,connection_status,last_seen,
                     last_auth_at,last_auth_reason,open_positions_count,created_at,updated_at,settings_updated_at)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'ONLINE',%s,%s,'authorized',%s,%s,%s,%s)
                    ON CONFLICT (installation_id) DO NOTHING
                """, (installation_id, license_row["license_id"] if license_row else None,
                      customer_id, customer_email, login, server, company, symbol, magic,
                      terminal_fingerprint, computer_name, operating_system, terminal_path,
                      str(data.get("ea_version", "unknown"))[:64], now, now,
                      open_positions_count, now, now, now))
                existing = con.execute("SELECT * FROM wix_installations WHERE installation_id=%s FOR UPDATE", (installation_id,)).fetchone()
            installation_id = existing["installation_id"]
            settings = dict(existing.get("remote_settings") or WIX_DEFAULT_SETTINGS)
            settings_version = int(existing.get("settings_version") or 1)

            if existing.get("blocked"):
                con.execute("""UPDATE wix_installations SET terminal_fingerprint=%s,
                    computer_name=COALESCE(NULLIF(%s,''),computer_name),operating_system=COALESCE(NULLIF(%s,''),operating_system),
                    terminal_path=COALESCE(NULLIF(%s,''),terminal_path),connection_status='ONLINE',last_seen=%s,
                    last_auth_at=%s,last_auth_reason='installation_blocked',open_positions_count=COALESCE(%s,open_positions_count),updated_at=%s
                    WHERE installation_id=%s""",
                    (terminal_fingerprint, computer_name, operating_system, terminal_path, now, now,
                     open_positions_count, now, installation_id))
                return wix_public_result(False, "installation_blocked", installation_id, False, settings, settings_version)

            con.execute("""UPDATE wix_installations SET broker_company=%s,symbol=%s,magic_number=%s,
                terminal_fingerprint=%s,computer_name=COALESCE(NULLIF(%s,''),computer_name),
                operating_system=COALESCE(NULLIF(%s,''),operating_system),terminal_path=COALESCE(NULLIF(%s,''),terminal_path),
                ea_version=%s,connection_status='ONLINE',last_seen=%s,last_auth_at=%s,last_auth_reason='authorized',
                open_positions_count=COALESCE(%s,open_positions_count),updated_at=%s WHERE installation_id=%s""",
                (company, symbol, magic, terminal_fingerprint, computer_name, operating_system,
                 terminal_path, str(data.get("ea_version", "unknown"))[:64], now, now,
                 open_positions_count, now, installation_id))
            return wix_public_result(True, "authorized", installation_id, True, settings, settings_version)

    @app.get("/api/admin/wix/overview")
    def admin_wix_overview():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        now = time.time()
        online_cutoff = now - 90
        with db() as con:
            installation_counts = con.execute("""
                SELECT COUNT(*) AS total_installations,
                       COUNT(*) FILTER (WHERE last_seen >= %s) AS online_installations,
                       COUNT(*) FILTER (WHERE last_seen IS NULL OR last_seen < %s) AS offline_installations,
                       COUNT(*) FILTER (WHERE blocked=TRUE) AS blocked_installations,
                       COUNT(*) FILTER (WHERE blocked=FALSE AND last_seen >= %s) AS online_unblocked_installations,
                       COALESCE(SUM(open_positions_count),0) AS reported_open_positions
                FROM wix_installations
            """, (online_cutoff, online_cutoff, online_cutoff)).fetchone()
            license_counts = con.execute("""
                SELECT COUNT(*) AS total_licenses,
                       COUNT(*) FILTER (WHERE status='active' AND (expires_at IS NULL OR expires_at > %s)) AS active_licenses,
                       COUNT(*) FILTER (WHERE status='revoked') AS revoked_licenses,
                       COUNT(*) FILTER (WHERE status='active' AND expires_at IS NOT NULL AND expires_at <= %s) AS expired_licenses
                FROM wix_license_keys
            """, (now, now)).fetchone()
            recent = con.execute("""
                SELECT id,actor_email,installation_id,license_id,action,reason,details,created_at
                FROM wix_admin_audit ORDER BY created_at DESC LIMIT 8
            """).fetchall()
        return jsonify({
            "overview": {**dict(installation_counts), **dict(license_counts)},
            "recent_owner_actions": [dict(row) for row in recent],
            "online_threshold_seconds": 90,
            "generated_at": now,
            "telemetry_note": "Computer name, operating system and open-position counts are populated only when the installed EA reports those fields during authorization.",
        })

    @app.get("/api/admin/wix/audit")
    def admin_wix_audit():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        try:
            limit = max(1, min(int(request.args.get("limit", "300")), 1000))
        except (TypeError, ValueError):
            limit = 300
        with db() as con:
            rows = con.execute("""
                SELECT id,actor_user_id,actor_email,installation_id,license_id,
                       action,reason,details,created_at
                FROM wix_admin_audit ORDER BY created_at DESC LIMIT %s
            """, (limit,)).fetchall()
        return jsonify({"audit": [dict(row) for row in rows], "count": len(rows)})

    @app.get("/api/admin/wix/installations")
    def admin_wix_installations():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        with db() as con:
            rows = con.execute("""
                SELECT i.installation_id,i.license_id,i.customer_id,i.customer_email,
                       i.mt5_login,i.broker_server,i.broker_company,i.symbol,
                       i.magic_number,i.terminal_fingerprint,i.computer_name,i.operating_system,
                       i.terminal_path,i.ea_version,i.connection_status,i.last_seen,
                       i.last_auth_at,i.last_auth_reason,i.open_positions_count,
                       i.blocked,i.block_reason,i.blocked_at,i.remote_settings,i.settings_version,i.settings_updated_at,
                       i.created_at,i.updated_at,l.key_prefix,l.status AS license_status,
                       l.expires_at AS license_expires_at,l.max_accounts
                FROM wix_installations i
                LEFT JOIN wix_license_keys l ON l.license_id=i.license_id
                ORDER BY i.updated_at DESC LIMIT 1000
            """).fetchall()
        installations = []
        now = time.time()
        for row in rows:
            item = dict(row)
            item["online"] = wix_online(item.get("last_seen"))
            item["active"] = item["online"]
            item["connection_status"] = "ONLINE" if item["online"] else "OFFLINE"
            item["is_blocked"] = bool(item.pop("blocked"))
            item["license_expired"] = bool(item.get("license_expires_at") is not None and float(item["license_expires_at"]) <= now)
            item["license_status"] = item.get("license_status") or "AUTO_OWNER"
            item["entries_allowed"] = bool(not item["is_blocked"] and
                (item.get("license_id") is None or (item["license_status"] == "active" and not item["license_expired"])))
            item["license_code"] = ((item.get("key_prefix") or "AUTO-OWNER") + ("••••" if item.get("key_prefix") else ""))
            item.pop("key_prefix", None)
            item["remote_settings"] = dict(item.get("remote_settings") or WIX_DEFAULT_SETTINGS)
            item["settings_version"] = int(item.get("settings_version") or 1)
            item["terminal_fingerprint_short"] = (str(item.get("terminal_fingerprint") or "")[:12] or None)
            item["license_expires_at"] = item["license_expires_at"]
            item["heartbeat_age_seconds"] = round(max(0.0, now - float(item["last_seen"])), 1) if item.get("last_seen") is not None else None
            item["last_heartbeat"] = item.get("last_seen")
            item["open_positions_count"] = item.get("open_positions_count")
            installations.append(item)
        return jsonify({"installations": installations, "count": len(installations), "generated_at": now})

    def wix_change_access(installation_id, should_block):
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        reason = str(data.get("reason", "")).strip()[:500]
        if len(reason) < 4:
            return jsonify({"error": "A reason of at least four characters is required."}), 400
        if data.get("scope", "WIX_ONLY") != "WIX_ONLY":
            return jsonify({"error": "WIX access changes must use WIX_ONLY scope."}), 400
        if data.get("preserve_existing_position_management") is not True:
            return jsonify({"error": "Existing WIX position management must remain enabled."}), 400
        now = time.time()
        with db() as con:
            row = con.execute(
                "SELECT installation_id,license_id,customer_email,blocked FROM wix_installations WHERE installation_id=%s FOR UPDATE",
                (installation_id,),
            ).fetchone()
            if not row:
                return jsonify({"error": "WIX installation not found."}), 404
            if should_block:
                con.execute("UPDATE wix_installations SET blocked=TRUE,block_reason=%s,blocked_at=%s,blocked_by=%s,updated_at=%s WHERE installation_id=%s",
                            (reason, now, str(actor.id), now, installation_id))
                action = "wix_installation_blocked"
            else:
                con.execute("UPDATE wix_installations SET blocked=FALSE,block_reason=NULL,blocked_at=NULL,blocked_by=NULL,updated_at=%s WHERE installation_id=%s",
                            (now, installation_id))
                action = "wix_installation_unblocked"
            details = {"reason": reason, "scope": "WIX_ONLY", "preserve_existing_position_management": True,
                       "customer_email": row["customer_email"]}
            con.execute("""
                INSERT INTO wix_admin_audit(id,actor_user_id,actor_email,installation_id,license_id,action,reason,details,created_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s::jsonb,%s)
            """, (secrets.token_hex(16), str(actor.id), str(actor.email), installation_id,
                  row["license_id"], action, reason, json.dumps(details, separators=(",", ":")), now))
            record_owner_audit(con, actor, action, "wix_installation", installation_id, details)
        return jsonify({"ok": True, "installation_id": installation_id,
                        "blocked": bool(should_block), "entries_allowed": not should_block,
                        "existing_position_management": "continues"})

    @app.patch("/api/admin/wix/installations/<installation_id>/settings")
    def admin_wix_update_settings(installation_id):
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        supplied = data.get("settings", data)
        if not isinstance(supplied, dict):
            return jsonify({"error": "settings must be an object"}), 400
        bool_fields = ("enable_trading", "enable_buy", "enable_sell")
        number_limits = {
            "max_positions": (1, 18, int),
            "cooldown_seconds": (0.0, 60.0, float),
            "add_position_move_usd": (0.01, 10.0, float),
            "base_sl_usd": (1.50, 3.00, float),
            "base_tp_usd": (1.80, 3.50, float),
        }
        clean = {}
        for field in bool_fields:
            if field in supplied:
                if not isinstance(supplied[field], bool):
                    return jsonify({"error": f"{field} must be true or false"}), 400
                clean[field] = supplied[field]
        for field, (low, high, cast) in number_limits.items():
            if field in supplied:
                try:
                    value = cast(supplied[field])
                except (TypeError, ValueError, OverflowError):
                    return jsonify({"error": f"{field} must be numeric"}), 400
                if not low <= value <= high:
                    return jsonify({"error": f"{field} must be between {low} and {high}"}), 400
                clean[field] = value
        if not clean:
            return jsonify({"error": "No supported settings were supplied."}), 400
        now = time.time()
        with db() as con:
            row = con.execute("SELECT installation_id,license_id,remote_settings,settings_version FROM wix_installations WHERE installation_id=%s FOR UPDATE", (installation_id,)).fetchone()
            if not row:
                return jsonify({"error": "WIX installation not found."}), 404
            current = dict(row.get("remote_settings") or WIX_DEFAULT_SETTINGS)
            current.update(clean)
            version = int(row.get("settings_version") or 1) + 1
            con.execute("UPDATE wix_installations SET remote_settings=%s::jsonb,settings_version=%s,settings_updated_at=%s,updated_at=%s WHERE installation_id=%s",
                        (json.dumps(current, separators=(",", ":")), version, now, now, installation_id))
            details = {"settings": current, "settings_version": version, "scope": "WIX_ONLY", "existing_position_management": "unchanged"}
            con.execute("INSERT INTO wix_admin_audit(id,actor_user_id,actor_email,installation_id,license_id,action,reason,details,created_at) VALUES(%s,%s,%s,%s,%s,'wix_remote_settings_updated','Owner updated remote EA settings',%s::jsonb,%s)",
                        (secrets.token_hex(16), str(actor.id), str(actor.email), installation_id, row["license_id"], json.dumps(details, separators=(",", ":")), now))
            record_owner_audit(con, actor, "wix_remote_settings_updated", "wix_installation", installation_id, details)
        return jsonify({"ok": True, "installation_id": installation_id, "settings": current, "settings_version": version})

    @app.post("/api/admin/wix/installations/<installation_id>/block")
    def admin_wix_block_installation(installation_id):
        return wix_change_access(installation_id, True)

    @app.post("/api/admin/wix/installations/<installation_id>/unblock")
    def admin_wix_unblock_installation(installation_id):
        return wix_change_access(installation_id, False)

    @app.get("/api/admin/wix/licenses")
    def admin_wix_licenses():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        with db() as con:
            rows = con.execute("""
                SELECT l.license_id,l.key_prefix,l.customer_id,l.customer_email,l.status,
                       l.expires_at,l.max_accounts,l.notes,l.created_at,l.created_by,l.revoked_at,
                       COUNT(i.installation_id) AS installation_count
                FROM wix_license_keys l LEFT JOIN wix_installations i ON i.license_id=l.license_id
                GROUP BY l.license_id ORDER BY l.created_at DESC LIMIT 500
            """).fetchall()
        return jsonify({"licenses": [dict(r) for r in rows]})

    @app.post("/api/admin/wix/licenses")
    def admin_wix_create_license():
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        email = str(data.get("customer_email", "")).strip().lower()[:254]
        notes = str(data.get("notes", "")).strip()[:500]
        try:
            max_accounts = max(1, min(int(data.get("max_accounts", 1)), 100))
            expires_at = data.get("expires_at")
            expires_at = float(expires_at) if expires_at not in (None, "") else None
        except (TypeError, ValueError):
            return jsonify({"error": "Invalid max_accounts or expires_at."}), 400
        if expires_at is not None and expires_at <= time.time():
            return jsonify({"error": "License expiry must be in the future."}), 400
        customer_id = None
        if email:
            with db() as con:
                customer = con.execute("SELECT id FROM users WHERE LOWER(email)=LOWER(%s) AND role='customer' LIMIT 1", (email,)).fetchone()
                customer_id = customer["id"] if customer else None
        license_key = "WIX-" + secrets.token_urlsafe(32)
        license_id = secrets.token_hex(16)
        now = time.time()
        with db() as con:
            con.execute("""
                INSERT INTO wix_license_keys
                (license_id,key_hash,key_prefix,customer_id,customer_email,status,expires_at,max_accounts,notes,created_at,created_by)
                VALUES(%s,%s,%s,%s,%s,'active',%s,%s,%s,%s,%s)
            """, (license_id, hashlib.sha256(license_key.encode("utf-8")).hexdigest(),
                  license_key[:12], customer_id, email, expires_at, max_accounts, notes, now, str(actor.id)))
            record_owner_audit(con, actor, "wix_license_created", "wix_license", license_id,
                               {"customer_email": email, "max_accounts": max_accounts, "expires_at": expires_at})
        # The full key is returned once only. The database stores only its hash.
        return jsonify({"ok": True, "license_id": license_id, "license_key": license_key,
                        "customer_email": email, "max_accounts": max_accounts,
                        "expires_at": expires_at, "warning": "Copy this key now; it cannot be retrieved later."}), 201

    @app.post("/api/admin/wix/licenses/<license_id>/restore")
    def admin_wix_restore_license(license_id):
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        reason = str(data.get("reason", "")).strip()[:500]
        if len(reason) < 4:
            return jsonify({"error": "A reason of at least four characters is required."}), 400
        now = time.time()
        with db() as con:
            row = con.execute("SELECT license_id,status,expires_at FROM wix_license_keys WHERE license_id=%s FOR UPDATE", (license_id,)).fetchone()
            if not row:
                return jsonify({"error": "WIX license not found."}), 404
            if row["expires_at"] is not None and float(row["expires_at"]) <= now:
                return jsonify({"error": "This WIX license has expired. Create a new licence instead of restoring an expired one."}), 409
            con.execute("UPDATE wix_license_keys SET status='active',revoked_at=NULL,revoked_by=NULL WHERE license_id=%s", (license_id,))
            details = {"reason": reason, "scope": "WIX_ONLY"}
            con.execute("INSERT INTO wix_admin_audit(id,actor_user_id,actor_email,license_id,action,reason,details,created_at) VALUES(%s,%s,%s,%s,'wix_license_restored',%s,%s::jsonb,%s)",
                        (secrets.token_hex(16), str(actor.id), str(actor.email), license_id, reason,
                         json.dumps(details, separators=(",", ":")), now))
            record_owner_audit(con, actor, "wix_license_restored", "wix_license", license_id, details)
        return jsonify({"ok": True, "license_id": license_id, "status": "active"})

    @app.post("/api/admin/wix/licenses/<license_id>/revoke")
    def admin_wix_revoke_license(license_id):
        actor, denied = owner_admin_or_response()
        if denied:
            return denied
        data = request.get_json(silent=True) or {}
        reason = str(data.get("reason", "")).strip()[:500]
        if len(reason) < 4:
            return jsonify({"error": "A reason of at least four characters is required."}), 400
        now = time.time()
        with db() as con:
            row = con.execute("SELECT license_id FROM wix_license_keys WHERE license_id=%s FOR UPDATE", (license_id,)).fetchone()
            if not row:
                return jsonify({"error": "WIX license not found."}), 404
            con.execute("UPDATE wix_license_keys SET status='revoked',revoked_at=%s,revoked_by=%s WHERE license_id=%s",
                        (now, str(actor.id), license_id))
            con.execute("INSERT INTO wix_admin_audit(id,actor_user_id,actor_email,license_id,action,reason,details,created_at) VALUES(%s,%s,%s,%s,'wix_license_revoked',%s,%s::jsonb,%s)",
                        (secrets.token_hex(16), str(actor.id), str(actor.email), license_id, reason,
                         json.dumps({"scope":"WIX_ONLY"}, separators=(",", ":")), now))
            record_owner_audit(con, actor, "wix_license_revoked", "wix_license", license_id, {"reason": reason})
        return jsonify({"ok": True, "license_id": license_id, "status": "revoked"})

    _start_whatsapp_worker(app)
    _start_wave_coordinator_worker(app)

    @app.errorhandler(BotBridgeError)
    def bot_bridge_failure(error):
        app.logger.warning("BOT_BRIDGE_ADMIN_OPERATION_FAILED status=%s", error.status)
        return jsonify({"error": "The BOT service did not accept the administrative operation. No WEB-side success is reported."}), 502

    @app.errorhandler(413)
    def too_large(_error):
        return jsonify({
            "error": "Request payload is too large."
        }), 413

    return app


app = create_app()


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8000")),
    )
