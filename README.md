
# GOLD MOBILE EA — Frontend

This project preserves the original Bolt React/TypeScript/Vite mobile interface and connects it to the GOLD SCALPER BOT through the WEB backend and `web_bot_bridge.py`.

## Run locally

```bash
npm install
cp .env.example .env
npm run dev
```

## Production build

```bash
npm run typecheck
npm run lint
npm run build
```

Vite output: `dist/`.

## Cloudflare Pages

- Connect this repository to Cloudflare Pages.
- Framework preset: Vite.
- Build command: `npm run build`.
- Build output directory: `dist`.
- Configure `VITE_API_BASE_URL` only with the public WEB API origin if it is hosted separately.
- Leave `VITE_API_BASE_URL` empty when the WEB frontend and WEB backend share the same domain.

**Do not point the frontend directly at the BOT Render service.** The WEB backend handles browser authentication and communicates with the BOT through the signed bridge.

## Backend integration

The WEB backend must provide the frontend authentication endpoints and mount `web_bot_bridge.py` for BOT operations.

The backend is responsible for:

- User registration, login, email verification and password management.
- JWT access and refresh token handling.
- User and administrator authorization.
- Licence activation and entitlement checks.
- MT5 account registration and encrypted credential storage.
- Account commands and command-status polling.
- Secure communication with the BOT using the shared bridge secret.

Configure the deployed WEB origin in the backend's `CORS_ORIGINS` environment variable when cross-origin requests are required.

## Licence codes

The supported licence codes are:

- `BOSSMODE98`
- `BOSSMODE99`
- `BOSSMODE01D` — 24-hour trial, subject to the activation cooldown and activation limit.

There are no paid subscription plans, payment processing routes or Flutterwave activation flows in this project.

Expired or revoked licences must prevent new entries while allowing the BOT to continue managing existing broker-confirmed positions.

## MT5 account behaviour

- Account creation requires the MT5 login, server, password and account mode.
- MT5 passwords must be encrypted by the backend and must never be stored in browser storage.
- Existing account credential updates support password changes only.
- Login, server and symbol changes require registering a new account rather than editing those identity fields in place.
- The frontend must not assume that account creation returns an EA token unless the backend actually provides one.
- Command success must only be displayed after the BOT/connector confirms the action. A command being created or delivered is not proof of broker execution.

## Trading controls

The supported account commands are:

- `START`
- `STOP`
- `CLOSE_ALL`
- `EMERGENCY_STOP`
- `RESET`

`EMERGENCY_STOP` stops new entries. It is not the same as `CLOSE_ALL`.

The broker remains the source of truth for open positions and execution results.

Demo and live account permissions must be enforced by the backend and BOT. The frontend must never claim that live trading is enabled based only on a hardcoded response.

## Security

Never commit:

- `.env` files containing secrets.
- BOT shared secrets or API signing keys.
- MT5 passwords.
- JWT secrets or private tokens.
- Database credentials.

`VITE_*` variables are public because they are included in the browser bundle. Only public configuration, such as the WEB API base URL, belongs there.
