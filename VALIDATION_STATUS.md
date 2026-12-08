
# GOLD MOBILE EA — Validation Status

## Source inspection

- Original Bolt source archive inspected and used as the frontend design baseline.
- Frontend files reviewed for integration with the GOLD SCALPER BOT and WEB bridge.
- Frontend API paths and request/response handling reviewed against the supplied BOT integration requirements.
- Obsolete paid-plan, subscription and payment references identified and removed from the updated frontend documentation.

## Code changes

- API base URL configuration updated so the frontend does not call the BOT directly.
- Settings page dependencies simplified to avoid imports that are not present in the supplied WEB ZIP.
- README updated for the current licence-only model:
  - `BOSSMODE98`
  - `BOSSMODE99`
  - `BOSSMODE01D`
- Paid subscriptions and payment activation documentation removed.

## Build verification

- TypeScript parser check: previously reported no syntax diagnostics for the inspected source.
- Full TypeScript typecheck: NOT VERIFIED.
- ESLint: NOT VERIFIED.
- Vite production build: NOT VERIFIED.
- Cloudflare Pages deployment: NOT VERIFIED.

The full build checks must be run against the completed replacement files and the actual project dependencies. A parser check alone does not establish that the project compiles.

## Integration verification

The following have NOT been verified against a deployed WEB backend and connected BOT:

- Registration, login, email verification and password reset.
- JWT refresh and logout.
- Licence activation, expiry and revocation.
- Demo and live account registration.
- Encrypted MT5 credential handling.
- Account status and telemetry synchronization.
- START, STOP, CLOSE_ALL, EMERGENCY_STOP and RESET.
- Broker-confirmed command completion.
- Multi-account operation and connector communication.
- Live MT5 execution and recovery after disconnection.

## Required final checks

Run these commands from the WEB project directory:

```bash
npm ci
npm run typecheck
npm run lint
npm run build
```

Then test the deployed WEB backend, bridge, BOT and Windows connector using a demo MT5 account before considering live deployment.

## Verification statement

This document records source review and the remaining verification work. It does not claim a successful production build, Cloudflare deployment, broker connection or live trading test.
