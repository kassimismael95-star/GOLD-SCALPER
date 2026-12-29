#!/usr/bin/env python3
"""Read-only WEB/BOT deployment smoke test for Gold Scalper AI.

Required environment variables:
  WEB_BASE_URL  active Render WEB service origin
  BOT_BASE_URL  active paired Render BOT service origin

Optional:
  EXPECTED_WAVE  1, 2, or 3 (if omitted, WEB authority selects the wave)

This checks public health, database, wave identity, and connector-provider
authority. It does not connect to Windows, MT5, or place broker orders.
"""
from __future__ import annotations
import json
import os
import sys
import urllib.error
import urllib.request
from urllib.parse import urlsplit

TIMEOUT = 12

def fail(message: str) -> None:
    print(f"FAIL: {message}")
    raise SystemExit(1)

def base(name: str) -> str:
    value = os.environ.get(name, "").strip().rstrip("/")
    if not value:
        fail(f"{name} is required")
    parts = urlsplit(value)
    if parts.scheme != "https" or not parts.netloc or parts.path not in ("", "/") or parts.query or parts.fragment:
        fail(f"{name} must be an HTTPS origin without a path, query, or fragment")
    return value

def get_json(origin: str, path: str) -> tuple[int, dict]:
    req = urllib.request.Request(origin + path, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as response:
            raw = response.read(1024 * 1024 + 1)
            if len(raw) > 1024 * 1024:
                fail(f"{path} returned an oversized response")
            status = response.status
    except urllib.error.HTTPError as exc:
        raw = exc.read(65537)
        fail(f"GET {path} returned HTTP {exc.code}: {raw[:500].decode('utf-8', 'replace')}")
    except Exception as exc:
        fail(f"GET {path} failed: {type(exc).__name__}: {exc}")
    try:
        payload = json.loads(raw.decode("utf-8"))
    except Exception:
        fail(f"GET {path} did not return valid JSON")
    if not isinstance(payload, dict):
        fail(f"GET {path} returned a non-object JSON payload")
    return status, payload

def check(condition: bool, message: str) -> None:
    if not condition:
        fail(message)
    print(f"PASS: {message}")

def main() -> None:
    web = base("WEB_BASE_URL")
    bot = base("BOT_BASE_URL")
    expected = os.environ.get("EXPECTED_WAVE", "").strip()
    if expected and expected not in ("1", "2", "3"):
        fail("EXPECTED_WAVE must be 1, 2, or 3")

    _, wh = get_json(web, "/api/health")
    check(wh.get("status") == "ok" and wh.get("database") == "connected", "WEB health and PostgreSQL are healthy")

    _, authority = get_json(web, "/api/wave/current")
    auth = authority.get("authority") if isinstance(authority.get("authority"), dict) else {}
    wave = auth.get("active_wave")
    check(authority.get("ok") is True and authority.get("routing_allowed") is True, "WEB execution authority permits routing")
    check(auth.get("state") == "ACTIVE" and auth.get("selected_provider") == "connector", "WEB authority selects the connector provider")
    check(isinstance(wave, int) and not isinstance(wave, bool) and wave in (1, 2, 3), "WEB authority has a valid active wave")
    if expected:
        check(str(wave) == expected, f"active wave matches EXPECTED_WAVE={expected}")

    _, readiness = get_json(web, "/api/wave/readiness")
    check(readiness.get("database_ready") is True and readiness.get("identity_configured") is True, "WEB instance identity and database are ready")
    check(readiness.get("paired_bot_service_id") == f"BOT{wave}", "WEB is paired with the BOT for the active wave")

    _, bh = get_json(bot, "/health")
    check(bh.get("status") == "ok", "BOT HTTP health endpoint is healthy")
    _, bd = get_json(bot, "/api/v1/diagnostics/health")
    check(bd.get("status") == "ok" and bd.get("database") == "ok", "BOT diagnostics and database are healthy")
    _, bi = get_json(bot, "/api/v1/wave/identity")
    check(bi.get("ready") is True and bi.get("identity_ok") is True and bi.get("database_ready") is True, "BOT wave identity and database are ready")
    check(bi.get("configured_wave") == wave and bi.get("service_id") == f"BOT{wave}", "BOT identity matches the active WEB wave")
    check(bi.get("connector_ready") is False and bi.get("mt5_ready") is False and bi.get("trading_ready") is False, "BOT readiness is correctly scoped; it does not falsely claim MT5 readiness")

    print("PASS: WEB/BOT deployment smoke test complete.")
    print("LIMIT: This test does not verify connector registration, MT5 connectivity, broker execution, live position management, or order outcomes.")

if __name__ == "__main__":
    main()
