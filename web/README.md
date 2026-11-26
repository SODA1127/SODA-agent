# SODA console (`web/`)

Web console for SODA-agent: projects, new sprint, live session, permission approvals, results.
React 18 + Vite + Tailwind, served by one Cloudflare Worker (`soda-console`) that adds a password login.
Design: `../docs/plans/2026-11-26-web-console-design.md`.

The app runs on `MockApi` for now (seeded projects and five scripted scenarios). `HttpApi` is a typed stub for the later Worker → Durable Object → `soda-runner` backend.

## Run

Node 22, npm.

```bash
npm ci
npm run dev            # http://localhost:5173 — mock data, login gate off
```

URL options (mock mode):

- `?speed=4` plays scenarios 4× faster.
- `?mock=1` forces MockApi when built with `VITE_API=http`.
- New sprint → "mock 시나리오" picks one of: success, retry, permission ask, cancel, handoff.
- Settings → "연결 끊김 시뮬레이션" drops all streams for 4 s (disconnect banner + resume with `since`).

### With the Worker and login (local)

```bash
cp .dev.vars.example .dev.vars   # password: soda-local-dev  (never commit .dev.vars)
npm run worker:dev               # build + wrangler dev → http://localhost:8787
```

## Test

```bash
npm test         # Vitest: reducer, MockApi, stream hub, components, Worker auth
npm run e2e      # Playwright: 390×844 and 1440×900 smoke + screenshots → screenshots/
npm run build    # typecheck + production build → dist/
```

First Playwright run: `npx playwright install chromium`.

## Deploy

One-time secrets (do not commit them):

```bash
# 1. Password hash (PBKDF2-SHA256, 100 000 rounds, 16-byte salt). Keep the local copy at 600.
npm run hash-password -- --out ~/.config/soda-console/password.json
npx wrangler secret put CONSOLE_PASSWORD_HASH < ~/.config/soda-console/password.json

# 2. Session signing key (>= 32 chars). Changing it logs out every session.
openssl rand -base64 48 | npx wrangler secret put SESSION_SECRET
```

Then:

```bash
npm run deploy   # npm run build && wrangler deploy
```

`wrangler.jsonc`: Worker `soda-console`, assets `./dist` (`ASSETS`, `run_worker_first`, SPA fallback),
rate limit `LOGIN_LIMITER` (5 requests / 60 s per IP on `POST /api/login`).

## Auth routes

| Route | |
|---|---|
| `POST /api/login {password}` | 200 + `soda_session` cookie (HttpOnly, Secure, SameSite=Strict, 30 days) · 401 wrong password · 429 rate limit |
| `POST /api/logout` | clears the cookie |
| `GET /api/session` | `{authenticated}` |
| other `/api/*` | 401 without a session |
| any other path | SPA (signed out → `/login`) |

The login gate is off only in `vite` dev mode and the e2e build (`--mode e2e`). `npm run build` always keeps it on.
