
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
import logging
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
from cryptography.hazmat.primitives import serialization

from web_bot_bridge import BotBridge, BotBridgeError, create_blueprint


APP_NAME = "Gold Scalper WEB API"

# Connector-only execution contract. The WEB service no longer provisions,
# connects to, or executes trades through any hosted third-party provider.
EXECUTION_PROVIDER_CONTRACT_VERSION = 1
EXECUTION_PROVIDERS = ("connector",)
DEFAULT_EXECUTION_PROVIDER = "connector"
CENTRAL_BRIDGE_AUTH_SECRET = os.environ.get("CENTRAL_BRIDGE_AUTH_SECRET", "")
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
EXPECTED_PAIRED_BOT_VERSION = "5.69.22-OWNER-ENROLLMENT-HARDENED"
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


def verify_paired_bot_identity_attestation(payload, wave_id):
    """Verify the paired BOT's Ed25519 identity before WEB records readiness.

    The expected public key is derived from the existing server-side bridge
    secret. The secret never leaves Render and is never returned in diagnostics.
    This makes WEB readiness independently authenticate the exact BOT identity
    instead of trusting unsigned identity fields supplied by the endpoint.
    """
    if isinstance(wave_id, bool) or wave_id not in (1, 2, 3):
        return False
    if not isinstance(payload, dict):
        return False
    expected_service = WAVE_BOT_SERVICE_IDS[wave_id]
    if (payload.get("ok") is not True
            or payload.get("service") != "BOT"
            or payload.get("service_id") != expected_service
            or payload.get("expected_service_id") != expected_service
            or payload.get("configured_wave") != wave_id
            or payload.get("identity_ok") is not True
            or payload.get("database_ready") is not True
            or payload.get("ready") is not True
            or payload.get("readiness_scope") != "BOT_API_AND_DATABASE_ONLY"):
        return False
    manifest = payload.get("identity_manifest")
    signature_b64 = payload.get("identity_signature_b64")
    if not isinstance(manifest, dict) or not isinstance(signature_b64, str):
        return False
    bot_version = payload.get("bot_version")
    if (not isinstance(bot_version, str) or bot_version != EXPECTED_PAIRED_BOT_VERSION
            or isinstance(manifest.get("schema"), bool)
            or not isinstance(manifest.get("schema"), int)
            or manifest.get("schema") != 1
            or isinstance(payload.get("configured_wave"), bool)
            or not isinstance(payload.get("configured_wave"), int)
            or isinstance(manifest.get("configured_wave"), bool)
            or not isinstance(manifest.get("configured_wave"), int)
            or manifest.get("algorithm") != "Ed25519"
            or manifest.get("service") != "BOT"
            or manifest.get("service_id") != expected_service
            or manifest.get("configured_wave") != wave_id
            or manifest.get("bot_version") != bot_version):
        return False
    secret = str(CENTRAL_BRIDGE_AUTH_SECRET or "")
    if len(secret.encode("utf-8")) < 32:
        return False
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
        seed = hashlib.sha256(b"gold-scalper-bot-ed25519-v1\0" + secret.encode("utf-8")).digest()
        expected_public = Ed25519PrivateKey.from_private_bytes(seed).public_key()
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        expected_public_bytes = expected_public.public_bytes(Encoding.Raw, PublicFormat.Raw)
        supplied_public = base64.b64decode(str(manifest.get("public_key_b64") or ""), validate=True)
        signature = base64.b64decode(signature_b64, validate=True)
        if len(supplied_public) != 32 or len(signature) != 64:
            return False
        if not hmac.compare_digest(supplied_public, expected_public_bytes):
            return False
        expected_key_id = hashlib.sha256(expected_public_bytes).hexdigest()[:24]
        if manifest.get("key_id") != expected_key_id:
            return False
        wire = json.dumps(manifest, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf-8")
        Ed25519PublicKey.from_public_bytes(expected_public_bytes).verify(signature, wire)
        return True
    except Exception:
        return False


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
        application_name="gold-scalper-web",
    ) as conn:
        yield conn


def _init_db_once():
    """Create the WEB authentication tables in PostgreSQL."""
    with db() as con:
        # Serialize schema changes across all WEB instances and Gunicorn workers.
        # The lock is transaction-scoped and releases automatically on commit/rollback.
        con.execute("SELECT pg_advisory_xact_lock(731944)")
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

        # Global execution authority shared by every WEB/BOT wave. Connector is
        # the initial provider; MetaApi may be selected only through the guarded
        # owner handover workflow. A frozen or incomplete authority never allows
        # new entries. These additive migrations preserve existing customer data.
        con.execute("""
            CREATE TABLE IF NOT EXISTS execution_provider_control (
                singleton_id SMALLINT PRIMARY KEY CHECK (singleton_id = 1),
                selected_provider TEXT NOT NULL DEFAULT 'connector',
                revision BIGINT NOT NULL DEFAULT 1,
                execution_frozen BOOLEAN NOT NULL DEFAULT FALSE,
                freeze_revision BIGINT NOT NULL DEFAULT 0,
                freeze_reason TEXT,
                freeze_at DOUBLE PRECISION,
                freeze_by TEXT,
                updated_at DOUBLE PRECISION NOT NULL
            )
        """)
        con.execute("ALTER TABLE execution_provider_control ADD COLUMN IF NOT EXISTS execution_frozen BOOLEAN NOT NULL DEFAULT FALSE")
        con.execute("ALTER TABLE execution_provider_control ADD COLUMN IF NOT EXISTS freeze_revision BIGINT NOT NULL DEFAULT 0")
        con.execute("ALTER TABLE execution_provider_control ADD COLUMN IF NOT EXISTS freeze_reason TEXT")
        con.execute("ALTER TABLE execution_provider_control ADD COLUMN IF NOT EXISTS freeze_at DOUBLE PRECISION")
        con.execute("ALTER TABLE execution_provider_control ADD COLUMN IF NOT EXISTS freeze_by TEXT")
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
                bot_ack_json JSONB, bot_ack_signature TEXT, bot_ack_at DOUBLE PRECISION,
                requested_by TEXT NOT NULL, created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL,
                phase TEXT NOT NULL DEFAULT 'FREEZE_REQUESTED',
                freeze_revision BIGINT NOT NULL DEFAULT 0,
                freeze_confirmed_at DOUBLE PRECISION,
                destination_readiness_json JSONB,
                destination_readiness_signature TEXT,
                destination_readiness_at DOUBLE PRECISION,
                committed_revision BIGINT, committed_at DOUBLE PRECISION,
                committed_by TEXT, commit_receipt_json JSONB,
                commit_receipt_signature TEXT
            )
        """)
        # CREATE TABLE IF NOT EXISTS does not upgrade an older existing table.
        # These additive migrations ensure every column read below exists on
        # databases created by earlier provider-handover revisions.
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS phase TEXT NOT NULL DEFAULT 'FREEZE_REQUESTED'")
        con.execute("ALTER TABLE execution_provider_handover ADD COLUMN IF NOT EXISTS freeze_revision BIGINT NOT NULL DEFAULT 0")
        con.execute("CREATE UNIQUE INDEX IF NOT EXISTS execution_provider_handover_one_pending ON execution_provider_handover ((1)) WHERE state='AWAITING_BOT_RECONCILIATION'")
        # Retire MetaApi as an execution provider. Historical rows are not
        # rewritten automatically: read_wave_authority rejects any legacy
        # selected_provider='metaapi' value and therefore fails closed. NOT VALID
        # preserves those rows for diagnosis while enforcing connector-only on
        # every new or updated provider-authority row.
        provider_constraint = con.execute("""
            SELECT pg_get_constraintdef(oid) AS definition
            FROM pg_constraint
            WHERE conrelid = 'execution_provider_control'::regclass
              AND conname = 'execution_provider_control_selected_provider_check'
        """).fetchone()
        provider_definition = str((provider_constraint or {}).get("definition") or "").lower()
        if not provider_definition or "'metaapi'" in provider_definition or "'connector'" not in provider_definition:
            con.execute("ALTER TABLE execution_provider_control DROP CONSTRAINT IF EXISTS execution_provider_control_selected_provider_check")
            con.execute("ALTER TABLE execution_provider_control ADD CONSTRAINT execution_provider_control_selected_provider_check CHECK (selected_provider = 'connector') NOT VALID")
        con.execute("""
            INSERT INTO execution_provider_control
                (singleton_id, selected_provider, revision, execution_frozen, freeze_revision, updated_at)
            VALUES (1, 'connector', 1, FALSE, 0, %s)
            ON CONFLICT (singleton_id) DO NOTHING
        """, (time.time(),))
        # Any pending handover forces the singleton entry gate shut on restart.
        con.execute("""
            UPDATE execution_provider_control
               SET execution_frozen=TRUE,
                   freeze_revision=GREATEST(freeze_revision,1),
                   freeze_reason=COALESCE(freeze_reason,'Pending provider handover requires reconciliation'),
                   freeze_at=COALESCE(freeze_at,%s), updated_at=%s
             WHERE singleton_id=1
               AND EXISTS (SELECT 1 FROM execution_provider_handover WHERE state='AWAITING_BOT_RECONCILIATION')
        """, (time.time(),time.time()))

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
        con.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS owner_mfa_pin_hash TEXT")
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



def init_db():
    """Run WEB schema migrations under a cross-instance lock with bounded retries."""
    max_attempts = 8
    for attempt in range(max_attempts):
        try:
            _init_db_once()
            return
        except Exception as exc:
            sqlstate = getattr(exc, "sqlstate", None)
            retryable = sqlstate in ("40P01", "40001", "55P03") or isinstance(exc, psycopg.OperationalError)
            if not retryable or attempt == max_attempts - 1:
                raise
            delay = min(4.0, 0.25 * (2 ** attempt))
            logging.warning("WEB_DB_INIT_RETRY attempt=%s/%s sqlstate=%s wait_seconds=%.2f",
                            attempt + 1, max_attempts, sqlstate or "connection_error", delay)
            time.sleep(delay)


def read_cloudflare_wave_authority():
    """Fetch and cryptographically verify the Cloudflare Durable Object snapshot.

    The Worker is the sole wave-selection authority. This function deliberately
    has no PostgreSQL fallback: missing configuration, stale leases, invalid
    signatures, or non-ACTIVE states all fail closed.
    Required public configuration: GS_WAVE_AUTHORITY_URL and
    GS_WAVE_AUTHORITY_PUBLIC_KEY (base64 DER SubjectPublicKeyInfo; defaults to the public key paired with the Worker test fallback key).
    """
    from urllib.parse import urlsplit
    endpoint = str(os.environ.get("GS_WAVE_AUTHORITY_URL", "https://gold-scalper.kassimismael95.workers.dev")).strip().rstrip("/")
    public_key_b64 = str(os.environ.get("GS_WAVE_AUTHORITY_PUBLIC_KEY", "MCowBQYDK2VwAyEAV/M1hKVg6C27zbbIbBYJIQZEXLsV8PG9jb5NxW8VVXY=")).strip()
    if not endpoint or not public_key_b64:
        raise WaveAuthorityError("Cloudflare wave authority URL/public key is not configured")
    parsed = urlsplit(endpoint)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or
            parsed.password or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise WaveAuthorityError("Cloudflare wave authority URL is invalid")
    url = endpoint + "/api/v1/authority/current"
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/json",
            "Cache-Control": "no-cache",
            "User-Agent": "GoldScalper-WEB-Authority-Diagnostic/1.0",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            if response.status != 200:
                raise WaveAuthorityError("Cloudflare wave authority is unavailable")
            raw = response.read(65537)
        if len(raw) > 65536:
            raise WaveAuthorityError("Cloudflare authority response exceeded its size limit")
        payload = json.loads(raw.decode("utf-8"))
    except WaveAuthorityError:
        raise
    except Exception as exc:
        raise WaveAuthorityError("Cloudflare wave authority request failed") from exc
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        raise WaveAuthorityError("Cloudflare wave authority returned an invalid response")
    signature_b64 = payload.get("signature")
    if payload.get("signature_algorithm") != "Ed25519" or not isinstance(signature_b64, str):
        raise WaveAuthorityError("Cloudflare authority signature is missing or unsupported")
    signed = dict(payload)
    signed.pop("signature", None)
    try:
        public_der = base64.b64decode(public_key_b64, validate=True)
        signature = base64.b64decode(signature_b64, validate=True)
        public_key = serialization.load_der_public_key(public_der)
        public_key.verify(signature, json.dumps(signed, sort_keys=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except Exception as exc:
        raise WaveAuthorityError("Cloudflare authority signature verification failed") from exc
    authority = payload.get("authority")
    active_web = payload.get("active_web")
    active_bot = payload.get("active_bot")
    lease = payload.get("lease")
    if not isinstance(authority, dict) or not isinstance(lease, dict):
        raise WaveAuthorityError("Cloudflare authority snapshot is incomplete")

    # A signed UNINITIALIZED snapshot legitimately has no selected WEB/BOT.
    # Preserve that state as blocked instead of misclassifying it as malformed.
    wave, epoch = authority.get("active_wave"), authority.get("epoch")
    if wave is None:
        if (authority.get("state") != "UNINITIALIZED"
                or authority.get("execution_frozen") is not True
                or authority.get("routing_allowed") is not False
                or active_web is not None or active_bot is not None
                or isinstance(epoch, bool) or not isinstance(epoch, int) or epoch != 0):
            raise WaveAuthorityError("Cloudflare uninitialized authority snapshot is invalid")
        try:
            expires_at = int(lease.get("expires_at"))
            issued_at = int(lease.get("issued_at"))
        except (TypeError, ValueError):
            raise WaveAuthorityError("Cloudflare authority lease is invalid")
        now = int(time.time())
        if expires_at < now or issued_at > now + 10 or expires_at <= issued_at:
            raise WaveAuthorityError("Cloudflare authority lease is expired or invalid")
        return {
            "active_wave": None, "epoch": 0, "state": "BLOCKED",
            "selected_provider": "connector", "provider_revision": 1,
            "execution_frozen": True, "pending_wave": authority.get("pending_wave"),
            "changed_at": authority.get("changed_at"),
            "reason": authority.get("reason") or "Authority is awaiting authenticated readiness and explicit bootstrap",
            "active_web_base_url": None, "active_web_service_id": None,
            "active_bot_service_id": None, "routing_allowed": False,
        }

    if not isinstance(active_web, dict) or not isinstance(active_bot, dict):
        raise WaveAuthorityError("Cloudflare active authority snapshot is incomplete")
    if (isinstance(wave, bool) or wave not in (1, 2, 3) or isinstance(epoch, bool)
            or not isinstance(epoch, int) or epoch < 1):
        raise WaveAuthorityError("Cloudflare authority wave or epoch is invalid")
    try:
        expires_at = int(lease.get("expires_at"))
        issued_at = int(lease.get("issued_at"))
    except (TypeError, ValueError):
        raise WaveAuthorityError("Cloudflare authority lease is invalid")
    now = int(time.time())
    if expires_at < now or issued_at > now + 10 or expires_at <= issued_at:
        raise WaveAuthorityError("Cloudflare authority lease is expired or invalid")
    expected_web = {1: "WEB1", 2: "WEB2", 3: "WEB3"}[wave]
    expected_bot = {1: "BOT1", 2: "BOT2", 3: "BOT3"}[wave]
    if active_web.get("service_id") != expected_web or active_bot.get("service_id") != expected_bot:
        raise WaveAuthorityError("Cloudflare authority returned a mismatched WEB/BOT pair")
    web_url = str(active_web.get("base_url") or "").rstrip("/")
    web_parsed = urlsplit(web_url)
    if web_parsed.scheme != "https" or not web_parsed.hostname or web_parsed.path not in ("", "/"):
        raise WaveAuthorityError("Cloudflare authority returned an invalid WEB endpoint")
    state = authority.get("state")
    active = state == "ACTIVE" and authority.get("execution_frozen") is False and authority.get("routing_allowed") is True and payload.get("readiness", {}).get("ready") is True
    return {
        "active_wave": wave, "epoch": epoch,
        "state": "ACTIVE" if active else "BLOCKED",
        "selected_provider": "connector", "provider_revision": 1,
        "execution_frozen": not active, "pending_wave": authority.get("pending_wave"),
        "changed_at": authority.get("changed_at"), "reason": authority.get("reason"),
        "active_web_base_url": web_url, "active_web_service_id": expected_web,
        "active_bot_service_id": expected_bot, "routing_allowed": bool(active),
    }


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
                      p.selected_provider, p.revision AS provider_revision,
                      p.execution_frozen, p.freeze_revision, p.freeze_reason,
                      p.freeze_at, p.freeze_by,
                      h.id AS active_handover_id, h.phase AS handover_phase,
                      h.freeze_revision AS handover_freeze_revision
                 FROM gs_wave_control AS w
                 CROSS JOIN execution_provider_control AS p
                 LEFT JOIN execution_provider_handover AS h
                   ON h.state='AWAITING_BOT_RECONCILIATION'
                WHERE w.control_id = 1 AND p.singleton_id = 1
                LIMIT 1"""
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


def _publish_cloudflare_pair_heartbeats(wave_id, web_database_ok, bot_database_ok, bot_version):
    """Publish WEB and independently attested BOT readiness to Cloudflare.

    The BOT heartbeat is emitted only after its signed identity manifest and
    database-ready assertion have been verified by this WEB. Both heartbeat
    writes use the private pair secret and the same exact wave pairing.
    """
    if isinstance(wave_id, bool) or wave_id not in (1, 2, 3):
        raise WaveAuthorityError("Cannot publish heartbeat for an invalid wave")
    base_url = str(os.environ.get("GS_WAVE_AUTHORITY_URL", "https://gold-scalper.kassimismael95.workers.dev")).strip().rstrip("/")
    secret = "VDSwLBRsupGmI39YLaRSLgqUYtPHNVTq-g5W-zj_lN-OYUpxeUDlSJDsfMg7dhf"  # TEMP LIVE TEST: must match worker.js heartbeat secret
    if not base_url or len(secret.encode("utf-8")) < 32:
        raise WaveAuthorityError("Cloudflare heartbeat URL or private heartbeat secret is not configured")
    from urllib.parse import urlsplit
    parsed = urlsplit(base_url)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or parsed.path not in ("", "/")):
        raise WaveAuthorityError("Cloudflare heartbeat endpoint is invalid")
    web_id, bot_id = f"WEB{wave_id}", f"BOT{wave_id}"
    observed_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    services = (
        (web_id, bot_id, bool(web_database_ok), "WEB_API_AND_DATABASE"),
        (bot_id, web_id, bool(bot_database_ok), "BOT_API_AND_DATABASE_ONLY"),
    )
    for service_id, paired_id, database_ok, scope in services:
        body = {
            "service_id": service_id,
            "ready": bool(database_ok),
            "identity_ok": True,
            "database_ok": bool(database_ok),
            "paired_service_id": paired_id,
            "observed_at": observed_at,
            "details": {"version": str(bot_version or "")[:80], "readiness_scope": scope},
        }
        raw = json.dumps(body, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            base_url + "/api/v1/heartbeat", data=raw, method="POST",
            headers={"Authorization": "Bearer " + secret,
                     "Content-Type": "application/json", "Accept": "application/json",
                     "Cache-Control": "no-store",
                     "User-Agent": "GoldScalper-WEB-Authority-Diagnostic/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as response:
                response_raw = response.read(16385)
                if response.status != 200 or len(response_raw) > 16384:
                    raise WaveAuthorityError(f"Cloudflare rejected {service_id} heartbeat")
                result = json.loads(response_raw.decode("utf-8")) if response_raw else {}
            if not isinstance(result, dict) or result.get("ok") is not True or result.get("accepted") is not True:
                raise WaveAuthorityError(f"Cloudflare did not accept {service_id} heartbeat")
        except WaveAuthorityError:
            raise
        except Exception as exc:
            raise WaveAuthorityError(f"Cloudflare {service_id} heartbeat publication failed") from exc


def _wave_coordinator_refresh_local_readiness(wave_id):
    """Refresh this WEB deployment's exact paired BOT attestation.

    Diagnostics deliberately include stage/reason and non-secret identity
    metadata only. No bridge secret, public key bytes, signature, or headers
    are written to logs.
    """
    logger = logging.getLogger("gold_scalper.wave_readiness")
    stage = "validate_local_wave"
    started = time.monotonic()
    try:
        if wave_id not in (1, 2, 3) or _wave_coordinator_local_wave() != wave_id:
            raise WaveAuthorityError("This WEB process cannot attest another wave")
        service_id = os.environ.get("GS_WEB_SERVICE_ID", "").strip().upper()
        if not service_id:
            service_id = f"WEB{wave_id}"
        if service_id != f"WEB{wave_id}":
            raise WaveAuthorityError("Local WEB service identity does not match configured wave")

        stage = "validate_bot_configuration"
        pair = configured_wave_bot_pair(wave_id)
        expected_bot = f"BOT{wave_id}"
        from urllib.parse import urlsplit
        bot_host = urlsplit(pair["base_url"]).hostname or "unknown"
        req = urllib.request.Request(
            pair["base_url"].rstrip("/") + "/api/v1/wave/identity",
            headers={"Accept": "application/json", "Cache-Control": "no-cache"},
            method="GET",
        )

        stage = "bot_http_probe"
        try:
            with urllib.request.urlopen(req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
                status = int(getattr(response, "status", 200))
                if status != 200:
                    raise WaveAuthorityError(f"Paired BOT readiness probe returned HTTP {status}")
                raw = response.read(65537)
            if len(raw) > 65536:
                raise WaveAuthorityError("Paired BOT readiness response exceeded the 65536-byte limit")
            stage = "decode_bot_response"
            payload = json.loads(raw.decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "WAVE_READINESS_PROBE_FAILED wave=%s stage=%s bot_host=%s cause_type=%s cause=%s elapsed_ms=%s",
                wave_id, stage, bot_host, type(exc).__name__, str(exc)[:300],
                int((time.monotonic() - started) * 1000),
            )
            raise WaveAuthorityError("Paired BOT is unavailable or returned invalid readiness data") from exc

        stage = "verify_bot_attestation"
        if not verify_paired_bot_identity_attestation(payload, wave_id):
            manifest = payload.get("identity_manifest") if isinstance(payload, dict) else None
            manifest = manifest if isinstance(manifest, dict) else {}
            logger.warning(
                "WAVE_READINESS_ATTESTATION_REJECTED wave=%s bot_host=%s flags=%s service_id=%s expected_service_id=%s configured_wave=%s bot_version=%s manifest_service_id=%s manifest_wave=%s manifest_algorithm=%s manifest_schema=%s secret_configured=%s elapsed_ms=%s",
                wave_id, bot_host,
                {key: payload.get(key) for key in ("ok", "identity_ok", "database_ready", "ready", "readiness_scope") if isinstance(payload, dict)},
                str(payload.get("service_id", ""))[:40] if isinstance(payload, dict) else "",
                str(payload.get("expected_service_id", ""))[:40] if isinstance(payload, dict) else "",
                payload.get("configured_wave") if isinstance(payload, dict) else None,
                str(payload.get("bot_version", ""))[:80] if isinstance(payload, dict) else "",
                str(manifest.get("service_id", ""))[:40], manifest.get("configured_wave"),
                str(manifest.get("algorithm", ""))[:20], manifest.get("schema"),
                len(str(CENTRAL_BRIDGE_AUTH_SECRET or "").encode("utf-8")) >= 32,
                int((time.monotonic() - started) * 1000),
            )
            raise WaveAuthorityError("Paired BOT identity or database readiness attestation was rejected")

        stage = "validate_readiness_ttl"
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

        stage = "persist_readiness"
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
        # Publish authenticated service heartbeats to Cloudflare only after
        # this WEB has verified the paired BOT's signed identity and database
        # readiness, and the WEB database write above has succeeded.
        _publish_cloudflare_pair_heartbeats(
            wave_id=wave_id,
            web_database_ok=True,
            bot_database_ok=True,
            bot_version=detail["bot_version"],
        )

        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info("WAVE_LOCAL_READINESS_REFRESH_SUCCEEDED wave=%s bot_host=%s bot_version=%s ttl_seconds=%s elapsed_ms=%s",
                    wave_id, bot_host, detail["bot_version"], ttl, elapsed_ms)
        return {"wave_id": wave_id, "web_service_id": f"WEB{wave_id}",
                "bot_service_id": expected_bot, "web_ready": True, "bot_ready": True,
                "readiness_ttl_seconds": ttl, "bot_version": detail["bot_version"]}
    except Exception as exc:
        # Preserve the original exception for the worker's structured log.
        try:
            exc.wave_readiness_stage = stage
            exc.wave_readiness_elapsed_ms = int((time.monotonic() - started) * 1000)
        except Exception:
            pass
        raise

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
    """Refresh local readiness only; Cloudflare is the sole wave authority.

    The former PostgreSQL coordinator remains below for historical compatibility,
    but it must never execute while Cloudflare owns wave selection. Transition,
    fencing and reconciliation are intentionally held until a verified
    Cloudflare control-plane integration can prove broker-side fencing.
    """
    try:
        local_wave = _wave_coordinator_local_wave()
        if local_wave in (1, 2, 3):
            _wave_coordinator_refresh_local_readiness(local_wave)
        snapshot = read_cloudflare_wave_authority()
        _wave_coordinator_record_status(
            True,
            "cloudflare_authoritative_transition_control_pending",
            action="readiness_only_no_legacy_transition",
            error=None,
        )
        return
    except Exception as exc:
        _wave_coordinator_record_status(
            False,
            "cloudflare_authority_unavailable",
            action="legacy_transition_suppressed",
            error=type(exc).__name__,
        )
        return

    # Retained unreachable legacy implementation for rollback/reference only.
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
            except WaveAuthorityError as exc:
                cause = exc.__cause__
                app.logger.warning(
                    "WAVE_LOCAL_READINESS_REFRESH_FAILED wave=%s stage=%s error_type=%s reason=%s cause_type=%s cause=%s elapsed_ms=%s",
                    local_wave, getattr(exc, "wave_readiness_stage", "unknown"),
                    type(exc).__name__, str(exc)[:300],
                    type(cause).__name__ if cause else "none",
                    str(cause)[:300] if cause else "none",
                    getattr(exc, "wave_readiness_elapsed_ms", 0),
                )
            except Exception:
                app.logger.exception("WAVE_LOCAL_READINESS_REFRESH_UNEXPECTED_FAILURE wave=%s", local_wave)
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

    @app.before_request
    def _reject_removed_metaapi_routes():
        # Former hosted-provider account/trading endpoints are retired. This
        # guard prevents stale clients from reaching any legacy endpoint.
        path = request.path.lower()
        if path.startswith("/api/metaapi/") or path == "/api/metaapi":
            return jsonify({"ok": False, "error": "This execution provider has been removed. Use the Windows Connector."}), 410
        return None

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
            "/api/connector/transport",
            # Temporary public access to non-mutating coordinator diagnostics.
            # This endpoint must never expose credentials or allow state changes.
            "/api/wave/coordinator/status",
            # Read-only, fixed-destination Cloudflare connectivity diagnostic.
            # It exposes status and safe response metadata only, never secrets.
            "/api/diagnostics/cloudflare-authority",
            "/api/auth/register",
            "/api/auth/login",
            "/api/auth/verify-email",
            "/api/auth/verification/resend",
            "/api/auth/refresh",
            # Kept public only so a disabled legacy EA receives an explicit 410
            # instead of an unrelated browser-JWT 401. The route is disabled by
            # default; set WIX_EA_AUTHORIZATION_ENABLED=true only when operating
            # the separate legacy WIX EA product intentionally.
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
            if not configured_owner:
                return jsonify({"error": "Owner enrollment is unavailable because BOOTSTRAP_ADMIN_EMAIL is not configured."}), 503
            if row["role"] != "admin" or str(row["email"]).strip().lower() != configured_owner:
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
        """Return a legacy-shaped, signed-authority-derived snapshot for clients/BOT."""
        try:
            authority = read_cloudflare_wave_authority()
            local_wave = _configured_web_wave()
            wave_id = authority.get("active_wave")
            active = authority["state"] == "ACTIVE" and authority["routing_allowed"]
            pair = configured_wave_bot_pair(int(wave_id)) if wave_id in (1, 2, 3) else None
            payload = {
                "ok": True,
                "bot_route": ({"service_id": pair["service_id"], "base_url": pair["base_url"]}
                              if active and pair else None),
                "authority": {
                    "active_wave": wave_id, "epoch": int(authority["epoch"]),
                    "state": "ACTIVE" if active else "BLOCKED",
                    "selected_provider": "connector", "provider_revision": 1,
                    "execution_frozen": not active, "freeze_revision": int(authority["epoch"]),
                    "freeze_reason": authority.get("reason") if not active else None,
                    "freeze_at": authority.get("changed_at") if not active else None,
                    "freeze_by": "cloudflare-wave-authority" if not active else None,
                    "active_handover_id": None, "handover_phase": None,
                    "handover_freeze_revision": None,
                    "entry_allowed": bool(active), "pending_wave": authority.get("pending_wave"),
                    "changed_at": authority.get("changed_at"),
                },
                "routing_allowed": bool(active),
                "local_web": {
                    "service_id": _web_service_identity(), "configured_wave": local_wave,
                    "is_active_wave_instance": bool(wave_id in (1, 2, 3) and local_wave == wave_id),
                },
            }
            return _wave_response_headers(jsonify(payload)), 200
        except Exception:
            app.logger.exception("CLOUDFLARE_WAVE_AUTHORITY_READ_FAILED endpoint=current")
            response = jsonify({"ok": False, "error": "WAVE_AUTHORITY_UNAVAILABLE", "routing_allowed": False})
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

        # Use the same cryptographic attestation gate as the background
        # coordinator. Both readiness paths must authenticate the paired BOT;
        # unsigned identity fields are never sufficient to mark a wave ready.
        bot_ready = verify_paired_bot_identity_attestation(payload, wave_id)
        if not bot_ready:
            raise WaveAuthorityError(
                "Paired BOT identity signature or database readiness check failed"
            )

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
        return jsonify({
            "ok": False,
            "error": "Wave activation is temporarily disabled until Cloudflare transition fencing and broker-operation reconciliation are fully integrated.",
            "routing_allowed": False,
            "authority_unchanged": True,
        }), 503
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
        return jsonify({
            "ok": False,
            "error": "Monthly wave return is disabled until Cloudflare transition fencing and broker-operation reconciliation are fully integrated.",
            "routing_allowed": False,
            "authority_unchanged": True,
        }), 503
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
        return jsonify({
            "ok": False,
            "error": "Legacy PostgreSQL wave blocking is disabled; use the authenticated Cloudflare authority freeze control after its admin integration is configured.",
            "routing_allowed": False,
            "authority_unchanged": True,
        }), 503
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
            # Owner may use a separately configured permanent six-digit PIN in
            # the existing authenticator-code field. It is stored as a slow
            # password hash and remains protected by the login rate limiter.
            if not accepted and re.fullmatch(r"\d{6}", supplied_mfa):
                pin_hash = row.get("owner_mfa_pin_hash")
                if pin_hash:
                    try:
                        accepted = check_password_hash(pin_hash, supplied_mfa)
                    except (ValueError, TypeError):
                        accepted = False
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
    def resolve_active_bot_route(path=None):
        authority = read_cloudflare_wave_authority()
        local_wave = _configured_web_wave()
        if local_wave not in (1, 2, 3):
            raise WaveAuthorityError("This WEB service has no valid fixed wave identity")
        pair = configured_wave_bot_pair(local_wave)
        expected_service_id = WAVE_BOT_SERVICE_IDS.get(local_wave)
        if pair.get("service_id") != expected_service_id:
            raise WaveAuthorityError("Configured WEB/BOT pairing is invalid")

        # Only a very small set of account/licence provisioning operations may
        # reach this WEB's fixed BOT before bootstrap. They carry signed WEB
        # authentication and epoch 0; this never enables execution routing.
        control_plane_exact = {
            "/api/v1/web/users/sync", "/api/v1/web/accounts",
            "/api/v1/web/admin/accounts", "/api/v1/web/admin/workers",
            "/api/v1/web/admin/connectors", "/api/v1/web/admin/audit",
            "/api/v1/web/admin/entitlements",
        }
        control_plane_patterns = (
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/licence/activate",
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/accounts",
            r"/api/v1/web/users/[A-Za-z0-9_.:@+-]{1,200}/entitlement",
        )
        control_plane = path in control_plane_exact or bool(
            isinstance(path, str) and any(re.fullmatch(pattern, path) for pattern in control_plane_patterns)
        )
        if authority.get("state") != "ACTIVE" or not authority.get("routing_allowed"):
            if not control_plane or authority.get("active_wave") is not None:
                raise WaveAuthorityError("BOT execution routing is blocked by Cloudflare wave authority")
            return {
                "active_wave": local_wave, "epoch": 0, "state": "CONTROL_PLANE",
                "service_id": pair.get("service_id"), "base_url": pair.get("base_url"),
            }
        wave_id = authority.get("active_wave")
        if local_wave != wave_id:
            raise WaveAuthorityError("This WEB instance is not the active WEB/BOT pair")
        if authority.get("active_bot_service_id") != expected_service_id:
            raise WaveAuthorityError("Active WEB/BOT service identity does not match its pairing")
        return {
            "active_wave": wave_id, "epoch": authority.get("epoch"),
            "state": authority.get("state"), "service_id": pair.get("service_id"),
            "base_url": pair.get("base_url"),
        }

    # Preserve signed WEB/BOT authentication, licence callback, and admin
    # behavior while making both customer and admin BOT calls wave-authoritative.
    active_bot_route = resolve_active_bot_route
    active_pair_bridge = BotBridge(timeout=BOT_REQUEST_TIMEOUT_SECONDS,
                                   route_resolver=active_bot_route)
    app.register_blueprint(
        create_blueprint(
            get_bridge_identity,
            bridge=active_pair_bridge,
            on_licence_activated=on_licence_activated,
        )
    )
    # Reuse the exact same active-wave route resolver for owner-only controls
    # and the Windows Connector's restricted worker transport.
    bot_admin_client = active_pair_bridge

    # Cloudflare-only transition proof endpoint. The Worker authenticates with
    # the same temporary coordinator credential used by this matched test build.
    _TEMP_WAVE_COORDINATOR_SECRET = "GS-COORD-2027-01-02-8uYx2NfQ5pV7rT9wK3mL6cD1aH4sJ0eB"

    @app.post("/api/internal/cloudflare/wave-failover/reconcile")
    def cloudflare_wave_failover_reconcile():
        supplied = request.headers.get("Authorization", "")
        expected = "Bearer " + (os.environ.get("GS_WAVE_COORDINATOR_SECRET") or _TEMP_WAVE_COORDINATOR_SECRET)
        if not hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8")):
            return jsonify({"ok": False, "error": "unauthorized"}), 401
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"ok": False, "error": "invalid_json"}), 400
        old_wave, target_wave, epoch = data.get("old_wave"), data.get("target_wave"), data.get("epoch")
        transition_id, nonce = str(data.get("transition_id") or ""), str(data.get("transition_nonce") or "")
        if (isinstance(old_wave, bool) or old_wave not in (1, 2, 3)
                or isinstance(target_wave, bool) or target_wave not in (1, 2, 3) or target_wave == old_wave
                or isinstance(epoch, bool) or not isinstance(epoch, int) or epoch < 1
                or not re.fullmatch(r"[0-9a-fA-F-]{36}", transition_id)
                or not re.fullmatch(r"[A-Za-z0-9_+/=-]{20,128}", nonce)):
            return jsonify({"ok": False, "error": "invalid_transition_tuple"}), 400
        local_wave = _wave_coordinator_local_wave()
        if local_wave != old_wave:
            return jsonify({"ok": False, "error": "request_not_sent_to_old_owner_web"}), 409
        try:
            pair = configured_wave_bot_pair(old_wave)
            # Independently validate BOT identity using this WEB's existing
            # CENTRAL_BRIDGE_AUTH_SECRET-derived Ed25519 trust anchor.
            identity_req = urllib.request.Request(
                pair["base_url"] + "/api/v1/wave/identity",
                headers={"Accept": "application/json", "Cache-Control": "no-store"}, method="GET")
            with urllib.request.urlopen(identity_req, timeout=BOT_REQUEST_TIMEOUT_SECONDS) as response:
                identity_raw = response.read(65537)
            if len(identity_raw) > 65536:
                raise WaveAuthorityError("BOT identity response exceeded limit")
            identity_payload = json.loads(identity_raw.decode("utf-8"))
            if not verify_paired_bot_identity_attestation(identity_payload, old_wave):
                raise WaveAuthorityError("BOT identity attestation failed")
            # This dedicated bridge pins exactly the old BOT and signs the
            # existing WEB-to-BOT request contract for the transition epoch.
            old_owner_bridge = BotBridge(
                base_url=pair["base_url"], timeout=BOT_REQUEST_TIMEOUT_SECONDS,
                secret=os.environ.get("WEB_SHARED_SECRET", ""),
                route_resolver=lambda: {"active_wave": old_wave, "epoch": epoch,
                    "state": "ACTIVE", "service_id": "BOT%d" % old_wave,
                    "base_url": pair["base_url"]})
            receipt_result = old_owner_bridge.request(
                "POST", "/api/v1/web/wave-failover/reconcile",
                "cloudflare-wave-coordinator", "webadmin", payload=data)
            receipt = receipt_result.get("receipt") if isinstance(receipt_result, dict) else None
            if (not isinstance(receipt, dict) or receipt_result.get("ok") is not True
                    or receipt_result.get("fenced") is not True
                    or receipt_result.get("broker_reconciliation_complete") is not True):
                return jsonify({"ok": False, "error": "bot_reconciliation_blocked",
                                "blockers": receipt_result.get("blockers", []) if isinstance(receipt_result, dict) else []}), 409
            return jsonify({"ok": True, "bot_service_id": pair["service_id"],
                            "bot_public_key_b64": identity_payload["identity_manifest"]["public_key_b64"],
                            "receipt": receipt, "broker_reconciliation_complete": True,
                            "old_owner_fenced": True}), 200
        except BotBridgeError as exc:
            return jsonify({"ok": False, "error": "bot_bridge_rejected", "message": str(exc)[:200]}), exc.status
        except Exception as exc:
            app.logger.warning("CLOUDFLARE_FAILOVER_RECONCILIATION_BLOCKED wave=%s type=%s", old_wave, type(exc).__name__)
            return jsonify({"ok": False, "error": "old_owner_reconciliation_unavailable"}), 503

    @app.post("/api/connector/transport")
    def connector_worker_transport():
        """Forward one allow-listed worker API call through this paired WEB only."""
        if request.content_length is not None and request.content_length > 1_048_576:
            return jsonify({"error": "Worker transport envelope exceeds the size limit."}), 413
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or set(data) - {"method", "path", "body", "query"}:
            return jsonify({"error": "A valid bounded JSON transport envelope is required."}), 400
        method = str(data.get("method") or "").upper()
        path = data.get("path")
        body = data.get("body")
        query = data.get("query")
        if method not in ("GET", "POST", "PUT", "DELETE"):
            return jsonify({"error": "Unsupported worker transport method."}), 405
        if (not isinstance(path, str) or "?" in path or "#" in path or "\\" in path
                or not (path.startswith("/api/v1/workers/")
                or path in ("/api/v1/wave/identity", "/api/v1/engine/config"))):
            return jsonify({"error": "Worker transport path is not permitted."}), 403
        if query is not None and (not isinstance(query, dict) or len(query) > 64
                or any(not isinstance(k, str) or len(k) > 128 for k in query)):
            return jsonify({"error": "Worker transport query must be a bounded object."}), 400
        if body is not None and not isinstance(body, dict):
            return jsonify({"error": "Worker transport body must be an object."}), 400
        # Bind every request to the exact Cloudflare authority generation seen
        # by the connector. A stale connector cannot silently ride a newer WEB
        # epoch after a transition or freeze.
        try:
            current_route = active_bot_route()
            supplied_wave = request.headers.get("X-GS-Wave-ID", "")
            supplied_epoch = request.headers.get("X-GS-Wave-Epoch", "")
            if (not supplied_wave.isdigit() or not supplied_epoch.isdigit()
                    or int(supplied_wave) != int(current_route.get("active_wave"))
                    or int(supplied_epoch) != int(current_route.get("epoch"))):
                return jsonify({"error": "Connector authority epoch is stale or mismatched."}), 409
        except WaveAuthorityError:
            return jsonify({"error": "Cloudflare wave authority is unavailable or blocked."}), 503
        token = request.headers.get("X-Connector-Worker-Token", "")
        if token and (len(token) > 4096 or "\r" in token or "\n" in token):
            return jsonify({"error": "Worker token is malformed."}), 400
        if path.startswith("/api/v1/workers/") and path != "/api/v1/workers/register" and not token:
            return jsonify({"error": "Worker authentication is required."}), 401
        try:
            result = active_pair_bridge.request(
                method, path, "windows-connector-transport", "customer",
                payload=body, query=query,
                upstream_headers={"Authorization": "Bearer " + token} if token else {},
            )
            return jsonify(result), 200
        except BotBridgeError as exc:
            return jsonify({"error": str(exc)}), exc.status
        except WaveAuthorityError:
            return jsonify({"error": "Cloudflare wave authority is unavailable or blocked."}), 503

    # Admin-only notification controls. The global auth/CSRF middleware above
    # protects these routes; authorization is checked against the DB-backed role.
    def require_admin_user():
        user = getattr(g, "current_user", None)
        owner_email = os.environ.get("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
        if not owner_email:
            return jsonify({"error": "Owner administration is unavailable because BOOTSTRAP_ADMIN_EMAIL is not configured."}), 503
        if (not user or user.role != "admin" or str(user.email).strip().lower() != owner_email):
            return jsonify({"error": "Owner administrator access is required."}), 403
        return None


    @app.get("/api/diagnostics/cloudflare-authority")
    def diagnostics_cloudflare_authority():
        """Read-only test of WEB1's outbound connection to its fixed Worker URL.

        This endpoint deliberately does not call the authority bootstrap,
        transition, reconcile, or freeze APIs. It never sends credentials and
        never returns configured secrets or the authority signature.
        """
        from urllib.parse import urlsplit

        started = time.monotonic()
        endpoint = str(os.environ.get("GS_WAVE_AUTHORITY_URL", "https://gold-scalper.kassimismael95.workers.dev")).strip().rstrip("/")
        public_key = str(os.environ.get("GS_WAVE_AUTHORITY_PUBLIC_KEY", "MCowBQYDK2VwAyEAV/M1hKVg6C27zbbIbBYJIQZEXLsV8PG9jb5NxW8VVXY=")).strip()
        result = {
            "ok": False,
            "diagnostic": "cloudflare_authority_connectivity",
            "service": "Gold Scalper WEB",
            "configuration": {
                "authority_url_configured": bool(endpoint),
                "authority_public_key_configured": bool(public_key),
            },
            "http_status": None,
            "response_headers": {},
            "response": None,
            "error_type": None,
            "error": None,
        }

        if not endpoint or not public_key:
            result["error_type"] = "ConfigurationError"
            result["error"] = "GS_WAVE_AUTHORITY_URL or GS_WAVE_AUTHORITY_PUBLIC_KEY is not configured."
            result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            response = jsonify(result)
            response.headers["Cache-Control"] = "no-store"
            return response, 200

        parsed = urlsplit(endpoint)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ("", "/")):
            result["error_type"] = "ConfigurationError"
            result["error"] = "GS_WAVE_AUTHORITY_URL must be an HTTPS origin without a path, query, or fragment."
            result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
            response = jsonify(result)
            response.headers["Cache-Control"] = "no-store"
            return response, 200

        url = endpoint + "/api/v1/authority/current"
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Cache-Control": "no-cache",
                "User-Agent": "GoldScalper-WEB-Authority-Diagnostic/1.0",
            },
            method="GET",
        )
        safe_header_names = ("content-type", "server", "cf-ray", "cf-cache-status", "date", "retry-after")

        try:
            with urllib.request.urlopen(req, timeout=12) as upstream:
                status = int(upstream.status)
                raw = upstream.read(8193)
                headers = upstream.headers
            result["http_status"] = status
            result["response_headers"] = {
                name: str(headers.get(name))[:256]
                for name in safe_header_names if headers.get(name) is not None
            }
            if len(raw) > 8192:
                raw = raw[:8192]
                result["response_truncated"] = True
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
            signature_verified = False
            signature_error = None
            if isinstance(payload, dict):
                try:
                    signature_text = payload.get("signature")
                    if payload.get("signature_algorithm") != "Ed25519" or not isinstance(signature_text, str):
                        raise ValueError("Cloudflare authority signature is missing or unsupported")
                    signed_payload = dict(payload)
                    signed_payload.pop("signature", None)
                    public_der = base64.b64decode(public_key, validate=True)
                    signature_bytes = base64.b64decode(signature_text, validate=True)
                    verify_key = serialization.load_der_public_key(public_der)
                    verify_key.verify(
                        signature_bytes,
                        json.dumps(signed_payload, sort_keys=False, separators=(",", ":"), ensure_ascii=False).encode("utf-8"),
                    )
                    signature_verified = True
                except Exception as verify_exc:
                    signature_error = type(verify_exc).__name__
                result["signature_verified"] = signature_verified
                if signature_error:
                    result["signature_error_type"] = signature_error
                authority = payload.get("authority")
                readiness = payload.get("readiness")
                result["response"] = {
                    "ok": payload.get("ok") is True,
                    "service": str(payload.get("service", ""))[:100] or None,
                    "schema": payload.get("schema"),
                    "authority": ({
                        "state": authority.get("state"),
                        "active_wave": authority.get("active_wave"),
                        "epoch": authority.get("epoch"),
                        "execution_frozen": authority.get("execution_frozen"),
                        "routing_allowed": authority.get("routing_allowed"),
                        "reason": str(authority.get("reason", ""))[:300],
                    } if isinstance(authority, dict) else None),
                    "readiness": ({
                        "ready": readiness.get("ready"),
                        "reason": str(readiness.get("reason", ""))[:300],
                    } if isinstance(readiness, dict) else None),
                    "signature_algorithm": payload.get("signature_algorithm"),
                    "signature_present": isinstance(payload.get("signature"), str),
                }
            else:
                result["response_body_excerpt"] = raw.decode("utf-8", errors="replace")[:2000]
            result["ok"] = status == 200 and signature_verified
            if status != 200:
                result["error"] = "Cloudflare returned a non-200 HTTP response."
            elif not signature_verified:
                result["error_type"] = "SignatureVerificationError"
                result["error"] = "Cloudflare returned HTTP 200, but its Ed25519 authority signature did not verify."
        except urllib.error.HTTPError as exc:
            result["http_status"] = int(exc.code)
            result["response_headers"] = {
                name: str(exc.headers.get(name))[:256]
                for name in safe_header_names if exc.headers and exc.headers.get(name) is not None
            }
            try:
                raw = exc.read(8193)
            except Exception:
                raw = b""
            if len(raw) > 8192:
                raw = raw[:8192]
                result["response_truncated"] = True
            result["response_body_excerpt"] = raw.decode("utf-8", errors="replace")[:2000]
            result["error_type"] = "HTTPError"
            result["error"] = "Cloudflare rejected the request with HTTP %s." % int(exc.code)
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            result["error_type"] = type(reason).__name__
            result["error"] = str(reason)[:500]
        except Exception as exc:
            result["error_type"] = type(exc).__name__
            result["error"] = str(exc)[:500]

        result["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
        response = jsonify(result)
        response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response, 200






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
            mfa_row = con.execute("SELECT owner_mfa_enabled,owner_mfa_enabled_at,owner_mfa_pin_hash FROM users WHERE id=%s", (str(actor.id),)).fetchone()
            recovery_row = con.execute("SELECT COUNT(*) AS remaining FROM owner_mfa_recovery_codes WHERE user_id=%s AND used_at IS NULL", (str(actor.id),)).fetchone()
        app.logger.info("OWNER_MFA_STATUS_READ actor_id=%s mfa_enabled=%s pin_configured=%s",
                        str(actor.id)[:80], bool(mfa_row and mfa_row["owner_mfa_enabled"]),
                        bool(mfa_row and mfa_row.get("owner_mfa_pin_hash")))
        return jsonify({
            "authorized": True,
            "owner": {"id": str(actor.id), "email": str(actor.email), "role": str(actor.role)},
            "mfa_enabled": bool(mfa_row and mfa_row["owner_mfa_enabled"]),
            "mfa_enabled_at": mfa_row["owner_mfa_enabled_at"] if mfa_row else None,
            "pin_configured": bool(mfa_row and mfa_row.get("owner_mfa_pin_hash")),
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

    @app.post("/api/auth/mfa/pin")
    def owner_mfa_set_pin():
        started = time.monotonic()
        stage = "authorize_owner"
        actor, denied = owner_admin_or_response()
        if denied:
            app.logger.warning("OWNER_MFA_PIN_REJECTED stage=%s status=authorization_denied elapsed_ms=%s",
                               stage, int((time.monotonic() - started) * 1000))
            return denied

        data = request.get_json(silent=True) or {}
        proof = str(data.get("authenticator_code", "")).strip()
        pin = str(data.get("pin", "")).strip()
        actor_id = str(actor.id)
        # Never log the PIN or authenticator proof, even on validation failure.
        if not re.fullmatch(r"\d{6}", pin):
            app.logger.warning("OWNER_MFA_PIN_REJECTED stage=validate_pin status=400 actor_id=%s",
                               actor_id[:80])
            return jsonify({"error": "Choose a PIN containing exactly six digits."}), 400

        stage = "rate_limit"
        try:
            if not rate_limit("owner-mfa-pin:" + actor_id, 5, 900):
                app.logger.warning("OWNER_MFA_PIN_REJECTED stage=%s status=429 actor_id=%s",
                                   stage, actor_id[:80])
                return jsonify({"error": "Too many PIN setup attempts. Try again later."}), 429

            stage = "database_lock_and_verify"
            with db() as con:
                # A stuck row lock should produce a controlled response instead
                # of leaving the browser waiting until its generic request timeout.
                con.execute("SET LOCAL lock_timeout = '5s'")
                con.execute("SET LOCAL statement_timeout = '12s'")
                row = con.execute(
                    "SELECT owner_mfa_enabled,owner_mfa_secret_enc,owner_mfa_last_counter FROM users WHERE id=%s FOR UPDATE",
                    (actor_id,),
                ).fetchone()
                if not row or not row["owner_mfa_enabled"] or not row["owner_mfa_secret_enc"]:
                    app.logger.warning("OWNER_MFA_PIN_REJECTED stage=%s status=409 actor_id=%s reason=mfa_not_enabled",
                                       stage, actor_id[:80])
                    return jsonify({"error": "Enable authenticator MFA before setting an owner PIN."}), 409

                stage = "decrypt_authenticator_secret"
                try:
                    secret = decrypt_owner_mfa_secret(row["owner_mfa_secret_enc"])
                except ValueError:
                    app.logger.exception("OWNER_MFA_PIN_FAILED stage=%s actor_id=%s", stage, actor_id[:80])
                    return jsonify({"error": "The saved authenticator configuration could not be verified. Contact the administrator before retrying."}), 500

                stage = "verify_authenticator_code"
                counter = verify_totp(secret, proof)
                if counter is None or counter <= int(row["owner_mfa_last_counter"] or -1):
                    app.logger.warning("OWNER_MFA_PIN_REJECTED stage=%s status=401 actor_id=%s reason=invalid_or_replayed_code",
                                       stage, actor_id[:80])
                    return jsonify({"error": "Enter a fresh, current authenticator code to set or change the PIN."}), 401

                stage = "hash_pin"
                pin_hash = generate_password_hash(pin, method="scrypt")
                stage = "persist_pin_and_audit"
                updated = con.execute(
                    "UPDATE users SET owner_mfa_pin_hash=%s,owner_mfa_last_counter=%s WHERE id=%s AND owner_mfa_enabled=TRUE",
                    (pin_hash, counter, actor_id),
                )
                if updated.rowcount != 1:
                    raise RuntimeError("Owner PIN update did not affect exactly one enabled owner row")
                record_owner_audit(con, actor, "owner_mfa_pin_set", "owner", actor_id,
                                   {"pin_configured": True})

            elapsed_ms = int((time.monotonic() - started) * 1000)
            app.logger.info("OWNER_MFA_PIN_SAVED actor_id=%s elapsed_ms=%s", actor_id[:80], elapsed_ms)
            return jsonify({"ok": True, "pin_configured": True})

        except (pg_errors.DeadlockDetected, pg_errors.LockNotAvailable, pg_errors.QueryCanceled) as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            app.logger.exception("OWNER_MFA_PIN_DATABASE_WAIT_FAILED stage=%s actor_id=%s elapsed_ms=%s sqlstate=%s",
                                 stage, actor_id[:80], elapsed_ms, getattr(exc, "sqlstate", None))
            return jsonify({"error": "The Owner security record is busy. No success was confirmed; check Owner MFA status before trying again."}), 503
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            app.logger.exception("OWNER_MFA_PIN_FAILED stage=%s actor_id=%s elapsed_ms=%s error_type=%s",
                                 stage, actor_id[:80], elapsed_ms, type(exc).__name__)
            return jsonify({"error": "Owner PIN setup could not be confirmed. Check Owner MFA status before retrying."}), 500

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
        # The Windows connector is the sole execution provider by default. Keep
        # the legacy WIX EA implementation available for a separately operated
        # product, but fail closed unless an owner explicitly enables it.
        wix_enabled = os.environ.get("WIX_EA_AUTHORIZATION_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
        if not wix_enabled:
            disabled_response, _ = wix_public_result(False, "wix_ea_authorization_disabled")
            return disabled_response, 410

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
