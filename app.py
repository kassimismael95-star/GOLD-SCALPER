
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
import secrets
import smtplib
import time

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
            return jsonify({
                "error": "Email or password is incorrect."
            }), 401

        if not row["is_active"]:
            return jsonify({
                "error": "This account is disabled."
            }), 403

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

        return {
            "user_id": str(user.id),
            "role": user.role,
            "is_active": bool(user.is_active),
        }

    # Preserve the existing signed BOT bridge.
    app.register_blueprint(
        create_blueprint(get_bridge_identity)
    )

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
