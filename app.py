
"""Gold Scalper WEB API: PostgreSQL authentication + signed BOT bridge.

Customer registration and sign-in do not require email verification.
Optional email verification and resend endpoints remain available.

Deploy separately from the static Vite/Cloudflare frontend.

Required environment variables:
    DATABASE_URL
    WEB_JWT_SECRET
    WEB_SHARED_SECRET
    BOT_API_URL
"""

from __future__ import annotations

import base64
import hashlib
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

from web_bot_bridge import create_blueprint


APP_NAME = "Gold Scalper WEB API"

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
        con.execute("""
            ALTER TABLE users
            ADD COLUMN IF NOT EXISTS notification_eligible BOOLEAN NOT NULL DEFAULT TRUE
        """)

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



        # Owner-controlled access restrictions and immutable administration audit trail.
        con.execute("""
            CREATE TABLE IF NOT EXISTS admin_access_restrictions (
                id TEXT PRIMARY KEY,
                user_id TEXT REFERENCES users(id) ON DELETE SET NULL,
                email TEXT NOT NULL,
                restriction_type TEXT NOT NULL CHECK (restriction_type IN ('permanent_ban','suspension','web_block')),
                reason TEXT NOT NULL,
                active BOOLEAN NOT NULL DEFAULT TRUE,
                expires_at DOUBLE PRECISION,
                created_by TEXT NOT NULL,
                created_by_email TEXT NOT NULL,
                created_at DOUBLE PRECISION NOT NULL,
                lifted_by TEXT,
                lifted_at DOUBLE PRECISION
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_admin_restrictions_email_active ON admin_access_restrictions(email, active)")
        con.execute("CREATE INDEX IF NOT EXISTS ix_admin_restrictions_user_active ON admin_access_restrictions(user_id, active)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS admin_audit_log (
                id TEXT PRIMARY KEY,
                actor_user_id TEXT NOT NULL,
                actor_email TEXT NOT NULL,
                action TEXT NOT NULL,
                target_type TEXT NOT NULL,
                target_id TEXT,
                reason TEXT,
                details JSONB NOT NULL DEFAULT '{}'::jsonb,
                result TEXT NOT NULL DEFAULT 'success',
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_admin_audit_time ON admin_audit_log(created_at DESC)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS auth_activity_log (
                id TEXT PRIMARY KEY,
                user_id TEXT,
                email TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (event_type IN ('login_success','login_failed')),
                created_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("CREATE INDEX IF NOT EXISTS ix_auth_activity_time ON auth_activity_log(created_at DESC)")
        con.execute("""
            CREATE TABLE IF NOT EXISTS admin_platform_settings (
                setting_key TEXT PRIMARY KEY,
                setting_value JSONB NOT NULL,
                updated_by TEXT NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)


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


def token_hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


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

    if not os.environ.get("BOT_API_URL", "").startswith("https://"):
        raise RuntimeError(
            "BOT_API_URL must be the HTTPS URL of your deployed BOT."
        )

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
            "/api/auth/register",
            "/api/auth/login",
            "/api/auth/verify-email",
            "/api/auth/verification/resend",
            "/api/auth/refresh",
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

        if row:
            with db() as con:
                restriction = con.execute(
                    """SELECT restriction_type, reason, expires_at
                       FROM admin_access_restrictions
                       WHERE active=TRUE AND (user_id=%s OR email=%s)
                         AND (expires_at IS NULL OR expires_at>%s)
                       ORDER BY created_at DESC LIMIT 1""",
                    (row["id"], row["email"], time.time()),
                ).fetchone()
            if restriction:
                return jsonify({
                    "error": "This account is restricted from accessing GOLD SCALPER.",
                    "restriction": restriction["restriction_type"],
                    "reason": restriction["reason"],
                }), 403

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
            }), 200

        except Exception:
            app.logger.exception("Health check database failure")

            return jsonify({
                "status": "degraded",
                "service": APP_NAME,
                "database": "unavailable",
            }), 503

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
                registration_setting = con.execute("SELECT setting_value FROM admin_platform_settings WHERE setting_key='registrations_enabled'").fetchone()
                if registration_setting and not bool(registration_setting["setting_value"].get("enabled", True)):
                    return jsonify({"error": "New customer registration is temporarily disabled by the platform owner."}), 403
                blocked = con.execute(
                    """SELECT restriction_type FROM admin_access_restrictions
                       WHERE email=%s AND active=TRUE
                         AND (expires_at IS NULL OR expires_at>%s)
                       ORDER BY created_at DESC LIMIT 1""",
                    (email, time.time()),
                ).fetchone()
                if blocked and blocked["restriction_type"] in ("permanent_ban", "web_block"):
                    return jsonify({"error": "This email is not permitted to register for GOLD SCALPER."}), 403

                existing = con.execute(
                    "SELECT 1 FROM users WHERE email = %s",
                    (email,),
                ).fetchone()

                if existing:
                    return jsonify({
                        "error": "An account with this email already exists."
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
            return jsonify({
                "error": "An account with this email already exists."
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
            with db() as con:
                con.execute("INSERT INTO auth_activity_log(id,user_id,email,event_type,created_at) VALUES(%s,%s,%s,'login_failed',%s)",
                            (secrets.token_hex(16), str(row["id"]) if row else None, email[:254] or "unknown", time.time()))
            return jsonify({
                "error": "Email or password is incorrect."
            }), 401

        with db() as con:
            restriction = con.execute(
                """SELECT restriction_type,reason FROM admin_access_restrictions
                   WHERE email=%s AND active=TRUE
                     AND (expires_at IS NULL OR expires_at>%s)
                   ORDER BY created_at DESC LIMIT 1""",
                (email, time.time()),
            ).fetchone()
        if restriction:
            return jsonify({
                "error": "This account is restricted from signing in to GOLD SCALPER.",
                "restriction": restriction["restriction_type"],
                "reason": restriction["reason"],
            }), 403

        if not row["is_active"]:
            return jsonify({
                "error": "This account is disabled."
            }), 403

        # No email_verified check here.
        with db() as con:
            con.execute("INSERT INTO auth_activity_log(id,user_id,email,event_type,created_at) VALUES(%s,%s,%s,'login_success',%s)",
                        (secrets.token_hex(16), str(row["id"]), str(row["email"]), time.time()))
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
                con.execute(
                    "DELETE FROM refresh_tokens WHERE token_hash = %s",
                    (old_hash,),
                )

                return jsonify({
                    "error": "Account is not active."
                }), 401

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

        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        is_owner = bool(owner_email and user.role == "admin" and str(user.email).strip().lower() == owner_email)
        return {
            "user_id": str(user.id),
            "role": "admin" if is_owner else "customer",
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

    # Preserve the existing signed BOT bridge and add the post-confirmation hook.
    app.register_blueprint(
        create_blueprint(
            get_bridge_identity,
            on_licence_activated=on_licence_activated,
        )
    )

    # Admin-only notification controls. The global auth/CSRF middleware above
    # protects these routes; authorization is checked against the DB-backed role.
    def require_admin_user():
        user = getattr(g, "current_user", None)
        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        if (not user or user.role != "admin" or not owner_email
                or str(user.email).strip().lower() != owner_email):
            return jsonify({"error": "Owner administrator access is required."}), 403
        return None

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
        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        if (not user or user.role != "admin" or not bool(user.is_active)
                or not owner_email or str(user.email).strip().lower() != owner_email):
            return None, (jsonify({"error": "Owner administrator access is required."}), 403)
        return user, None

    def record_company_audit(con, admin, company_id, action, target=None, details=None):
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

    _start_whatsapp_worker(app)


    # ------------------------------------------------------------------
    # OWNER-ONLY ADMIN PORTAL API
    # BOOTSTRAP_ADMIN_EMAIL is the single owner identity. A role value alone
    # is insufficient: every route checks both the DB role and exact email.
    # ------------------------------------------------------------------
    def require_owner_admin():
        user = getattr(g, "current_user", None)
        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        if (not user or not owner_email or user.role != "admin"
                or str(user.email).strip().lower() != owner_email):
            return None, (jsonify({"error": "Owner administrator access is required."}), 403)
        return user, None

    def owner_audit(actor, action, target_type, target_id=None, reason=None, details=None):
        with db() as con:
            con.execute(
                """INSERT INTO admin_audit_log
                   (id,actor_user_id,actor_email,action,target_type,target_id,reason,details,result,created_at)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s::jsonb,'success',%s)""",
                (secrets.token_hex(16), str(actor.id), str(actor.email), action,
                 target_type, str(target_id) if target_id is not None else None,
                 (str(reason or '')[:1000] or None),
                 json.dumps(details or {}, separators=(",", ":")), time.time()),
            )

    @app.get("/api/admin/owner/session")
    def owner_admin_session():
        actor, denied = require_owner_admin()
        if denied: return denied
        return jsonify({"authorized": True, "email": actor.email, "role": "owner", "server_time": time.time()})

    @app.get("/api/admin/owner/overview")
    def owner_admin_overview():
        actor, denied = require_owner_admin()
        if denied: return denied
        now = time.time()
        with db() as con:
            counts = con.execute("""SELECT COUNT(*) AS total,
                COUNT(*) FILTER (WHERE is_active=TRUE) AS active,
                COUNT(*) FILTER (WHERE email_verified=TRUE) AS verified,
                COUNT(*) FILTER (WHERE role='admin') AS admins,
                COUNT(*) FILTER (WHERE created_at>%s) AS new_24h
                FROM users""", (now-86400,)).fetchone()
            restrictions = con.execute("""SELECT restriction_type,COUNT(*) AS n
                FROM admin_access_restrictions WHERE active=TRUE
                AND (expires_at IS NULL OR expires_at>%s) GROUP BY restriction_type""", (now,)).fetchall()
            recent = con.execute("""SELECT id,actor_email,action,target_type,target_id,reason,details,result,created_at
                FROM admin_audit_log ORDER BY created_at DESC LIMIT 12""").fetchall()
        return jsonify({"customers": dict(counts), "restrictions": {r["restriction_type"]: int(r["n"]) for r in restrictions},
                        "recent_audit": [dict(r) for r in recent], "generated_at": now,
                        "web": {"status": "online", "database": "connected"}})

    @app.get("/api/admin/owner/customers")
    def owner_admin_customers():
        actor, denied = require_owner_admin()
        if denied: return denied
        q = str(request.args.get("q", "")).strip().lower()[:160]
        limit = min(250, max(1, int(request.args.get("limit", 150))))
        params = []
        where = ""
        if q:
            where = "WHERE lower(u.email) LIKE %s OR u.id ILIKE %s"
            params.extend([f"%{q}%", f"%{q}%"])
        params.append(time.time())
        params.append(limit)
        with db() as con:
            rows = con.execute(f"""SELECT u.id,u.email,u.role,u.is_active,u.email_verified,u.created_at,
                r.restriction_type,r.reason AS restriction_reason,r.expires_at AS restriction_expires_at
                FROM users u LEFT JOIN LATERAL (
                  SELECT restriction_type,reason,expires_at FROM admin_access_restrictions
                  WHERE active=TRUE AND (user_id=u.id OR email=u.email)
                    AND (expires_at IS NULL OR expires_at>%s)
                  ORDER BY created_at DESC LIMIT 1
                ) r ON TRUE {where}
                ORDER BY u.created_at DESC LIMIT %s""", tuple([params[0]] + params[1:] if q else params)).fetchall()
        return jsonify({"customers": [dict(r) for r in rows], "generated_at": time.time()})

    @app.post("/api/admin/owner/customers/<user_id>/restriction")
    def owner_admin_restrict_customer(user_id):
        actor, denied = require_owner_admin()
        if denied: return denied
        data = request.get_json(silent=True) or {}
        kind = str(data.get("restriction_type", ""))
        reason = str(data.get("reason", "")).strip()[:1000]
        if kind not in ("permanent_ban", "suspension", "web_block") or not reason:
            return jsonify({"error": "Choose a valid restriction and provide a reason."}), 400
        expires = None
        if kind == "suspension":
            try: expires = float(data.get("expires_at"))
            except (TypeError, ValueError): return jsonify({"error": "A suspension expiry is required."}), 400
            if expires <= time.time() or expires > time.time()+366*86400:
                return jsonify({"error": "Suspension expiry must be within the next 366 days."}), 400
        with db() as con:
            target = con.execute("SELECT id,email,role FROM users WHERE id=%s", (user_id,)).fetchone()
            if not target: return jsonify({"error": "Customer not found."}), 404
            if target["role"] == "admin" or str(target["email"]).lower() == str(actor.email).lower():
                return jsonify({"error": "The owner/admin account cannot be restricted through customer controls."}), 400
            con.execute("""UPDATE admin_access_restrictions SET active=FALSE,lifted_by=%s,lifted_at=%s
                WHERE (user_id=%s OR email=%s) AND active=TRUE""", (str(actor.id),time.time(),target["id"],target["email"]))
            con.execute("""INSERT INTO admin_access_restrictions
                (id,user_id,email,restriction_type,reason,active,expires_at,created_by,created_by_email,created_at)
                VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s)""",
                (secrets.token_hex(16),target["id"],target["email"],kind,reason,expires,str(actor.id),str(actor.email),time.time()))
            con.execute("UPDATE users SET token_version=token_version+1 WHERE id=%s", (target["id"],))
            con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (target["id"],))
        owner_audit(actor, "customer_restricted", "customer", user_id, reason, {"email": target["email"], "restriction_type": kind, "expires_at": expires})
        return jsonify({"ok": True, "customer_id": user_id, "restriction_type": kind, "sessions_revoked": True})

    @app.post("/api/admin/owner/customers/<user_id>/restore")
    def owner_admin_restore_customer(user_id):
        actor, denied = require_owner_admin()
        if denied: return denied
        data = request.get_json(silent=True) or {}
        reason = str(data.get("reason", "")).strip()[:1000]
        if not reason: return jsonify({"error": "A restoration reason is required."}), 400
        with db() as con:
            target = con.execute("SELECT id,email FROM users WHERE id=%s", (user_id,)).fetchone()
            if not target: return jsonify({"error": "Customer not found."}), 404
            con.execute("""UPDATE admin_access_restrictions SET active=FALSE,lifted_by=%s,lifted_at=%s
                WHERE (user_id=%s OR email=%s) AND active=TRUE""", (str(actor.id),time.time(),target["id"],target["email"]))
            con.execute("UPDATE users SET is_active=TRUE,token_version=token_version+1 WHERE id=%s", (target["id"],))
            con.execute("DELETE FROM refresh_tokens WHERE user_id=%s", (target["id"],))
        owner_audit(actor, "customer_restored", "customer", user_id, reason, {"email": target["email"]})
        return jsonify({"ok": True, "customer_id": user_id, "sessions_revoked": True})

    @app.get("/api/admin/owner/security-events")
    def owner_admin_security_events():
        actor, denied = require_owner_admin()
        if denied: return denied
        limit = min(500, max(1, int(request.args.get("limit", 200))))
        with db() as con:
            rows = con.execute("SELECT id,user_id,email,event_type,created_at FROM auth_activity_log ORDER BY created_at DESC LIMIT %s", (limit,)).fetchall()
        return jsonify({"events": [dict(r) for r in rows]})

    @app.get("/api/admin/owner/audit")
    def owner_admin_audit():
        actor, denied = require_owner_admin()
        if denied: return denied
        limit = min(500, max(1, int(request.args.get("limit", 200))))
        with db() as con:
            rows = con.execute("""SELECT id,actor_user_id,actor_email,action,target_type,target_id,reason,details,result,created_at
                FROM admin_audit_log ORDER BY created_at DESC LIMIT %s""", (limit,)).fetchall()
        return jsonify({"events": [dict(r) for r in rows]})

    @app.get("/api/admin/owner/settings")
    def owner_admin_settings_get():
        actor, denied = require_owner_admin()
        if denied: return denied
        with db() as con:
            row = con.execute("SELECT setting_value,updated_at FROM admin_platform_settings WHERE setting_key='registrations_enabled'").fetchone()
        enabled = True if not row else bool(row["setting_value"].get("enabled", True))
        return jsonify({"registrations_enabled": enabled, "updated_at": row["updated_at"] if row else None})

    @app.patch("/api/admin/owner/settings/registrations")
    def owner_admin_registration_setting():
        actor, denied = require_owner_admin()
        if denied: return denied
        data = request.get_json(silent=True) or {}
        enabled = data.get("enabled")
        reason = str(data.get("reason", "")).strip()[:1000]
        if not isinstance(enabled, bool) or not reason:
            return jsonify({"error": "A boolean setting and reason are required."}), 400
        with db() as con:
            con.execute("""INSERT INTO admin_platform_settings(setting_key,setting_value,updated_by,updated_at)
                VALUES('registrations_enabled',%s::jsonb,%s,%s)
                ON CONFLICT(setting_key) DO UPDATE SET setting_value=EXCLUDED.setting_value,
                updated_by=EXCLUDED.updated_by,updated_at=EXCLUDED.updated_at""",
                (json.dumps({"enabled":enabled}),str(actor.id),time.time()))
        owner_audit(actor, "registration_setting_changed", "platform", "registrations", reason, {"enabled":enabled})
        return jsonify({"ok": True, "registrations_enabled": enabled})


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
