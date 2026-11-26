# SODA console (`web/`)

Web console for SODA-agent: projects, new sprint, live session, permission approvals, results.
React 18 + Vite + Tailwind, served by one Cloudflare Worker (`soda-console`) that adds a password login.
Design: `../docs/plans/2026-11-26-web-console-design.md`.

Sprint screens run on `MockApi` for now (seeded projects and five scripted scenarios).
The **cmux** tab is real in deploy builds: it shows the Claude Code sessions that cmux runs on the Mac, view-only,
through Worker → `RunnerHub` Durable Object ← `soda-runner` (see "cmux session viewer" below).

## Run

Node 22, npm.

```bash
npm ci
npm run dev            # http://localhost:5173 — mock data, login gate off
```

URL options (mock mode):

- `?speed=4` plays scenarios 4× faster.
- `?mock=1` forces MockApi for everything.
- `?cmux=mock|http` picks the cmux backend (deploy builds default to `http`, dev and e2e builds to `mock`).
- `?runner=offline` shows the mock cmux runner as offline.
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

# 3. soda-runner token (>= 32 chars). runner/install.sh writes it to ~/.config/soda-console/runner.json (600).
python3 -c 'import json,os;print(json.load(open(os.path.expanduser("~/.config/soda-console/runner.json")))["token"])' \
  | npx wrangler secret put RUNNER_TOKEN
```

Then:

```bash
npm run deploy   # npm run build && wrangler deploy
```

`wrangler.jsonc`: Worker `soda-console`, assets `./dist` (`ASSETS`, `run_worker_first`, SPA fallback),
rate limit `LOGIN_LIMITER` (5 requests / 60 s per IP on `POST /api/login`),
Durable Object `RUNNER_HUB` → class `RunnerHub` (migration `v1`, SQLite-backed).

Secrets: `CONSOLE_PASSWORD_HASH`, `SESSION_SECRET`, `RUNNER_TOKEN`.

## Auth routes

| Route | |
|---|---|
| `POST /api/login {password}` | 200 + `soda_session` cookie (HttpOnly, Secure, SameSite=Strict, 30 days) · 401 wrong password · 429 rate limit |
| `POST /api/logout` | clears the cookie |
| `GET /api/session` | `{authenticated}` |
| `GET /api/cmux/sessions` | `{runnerOnline, lastSeen, items}` (cookie) |
| `WS /api/cmux/sessions/:id/stream?since=` | chat events of one session (cookie, same Origin required) |
| `GET /runner/connect` | runner WebSocket; `Authorization: Bearer <RUNNER_TOKEN>`, 401 before upgrade (no cookie) |
| other `/api/*` | 401 without a session |
| any other path | SPA (signed out → `/login`) |

The login gate is off only in `vite` dev mode and the e2e build (`--mode e2e`). `npm run build` always keeps it on.

## cmux session viewer (view-only)

```
console ──cookie──▶ Worker ──▶ DO RunnerHub ("default") ◀──WS Bearer RUNNER_TOKEN── Mac soda-runner (../runner)
```

- `soda-runner` polls `cmux sessions list --json` every 5 s, tails `~/.claude/projects/*/<session-id>.jsonl`
  on demand, maps lines to chat events and **redacts every text field on the Mac** before sending.
- `RunnerHub` keeps transcripts in memory only (last 500 events per session). Storage holds `lastSeen` and the
  session list. Hibernation API; a viewer count per session drives `subscribe`/`unsubscribe` to the runner.
- Wire protocol: `runner/sodarun/protocol.py` (runner ↔ hub) and `worker/cmux/protocol.ts` (hub ↔ console).

### Install the runner on the Mac

```bash
../runner/install.sh            # venv, launchd agent com.soda.runner, config with a new token
# then put the same token into the Worker (step 3 under Deploy) and deploy
tail -f ~/Library/Logs/soda-runner.log
../runner/uninstall.sh          # remove (keeps runner.json unless --purge-config)
```

Local end-to-end: put `RUNNER_TOKEN` in `.dev.vars`, `npm run worker:dev`, and point a runner config at
`ws://localhost:8787/runner/connect` with the same token.

## PWA (home screen app)

- `public/manifest.webmanifest`: "SODA Console" / "SODA", `start_url` and `scope` `/`, `standalone`, light theme colours.
- Icons: `npm run icons` renders them from `scripts/icons/mark.mjs` (SVG sources `scripts/icons/soda-mark*.svg`):
  `public/icons/icon-192.png`, `icon-512.png`, `icon-maskable-512.png`, `public/apple-touch-icon.png` (180),
  `public/favicon.svg`, `public/favicon-32.png`.
- `public/sw.js` (hand-written): precaches only the app shell (`/` and the hashed `assets/*`; the build fills the list in,
  see `swPrecache` in `vite.config.ts`). It never handles `/api/*`, `/runner/*`, WebSockets or non-GET requests, so
  nothing behind the login is cached. Navigations are network-first with the cached shell as the offline fallback.
  A new version waits until the user taps **업데이트** in the top banner (SKIP_WAITING, then one reload).
- Registered only in deploy builds (`mode === 'production'`); `vite dev` and the e2e mock build run without it.
- The Worker serves these files before login, by exact name: `/manifest.webmanifest`, `/sw.js` (`Cache-Control: no-cache`,
  `Service-Worker-Allowed: /`), `/icons/icon-{192,512,maskable-512}.png`, `/apple-touch-icon.png`, `/favicon.svg`,
  `/favicon-32.png`, `/robots.txt`, and `/assets/<file>`. CSP adds `worker-src 'self'; manifest-src 'self'`.
- Install: iPhone Safari → Share → 홈 화면에 추가. Android Chrome → the install prompt (Settings → 앱 설치) or menu → 앱 설치.
  Settings shows whether the app runs installed (standalone) or in a browser tab.
