# SODA console (`web/`)

Web console for SODA-agent: projects, new sprint, live session, permission approvals, results.
React 18 + Vite + Tailwind, served by one Cloudflare Worker (`soda-console`) that adds a password login.
Design: `../docs/plans/2026-11-26-web-console-design.md`.

Sprint screens run on `MockApi` for now (seeded projects and five scripted scenarios).
The **cmux** tab and the **projects** list are real in deploy builds: they show the Claude Code sessions that cmux runs
on the Mac and the git repos under the runner's roots, through Worker → `RunnerHub` Durable Object ← `soda-runner`
(see "cmux session viewer" and "Remote control" below). Writes (send a message, new session, new project, approve a
permission) need a TOTP step-up.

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
- `?stepup=1` starts with the mock step-up done; otherwise the code modal opens on the first write. Any 6 digits pass
  once; `000000` is wrong.
- `?ask=1` raises a mock cmux permission ask; `?remote=off` acts as if the Mac had `remote.disabled`.
- `?slashbusy=1` makes the first mock slash command answer `busy`.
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

# 4. TOTP step-up key for write actions. Makes ~/.config/soda-console/totp.json (600) and a QR PNG for the
#    authenticator app (issuer SODA, account console). Refuses to overwrite without --force.
npm run totp-setup -- ~/Desktop/soda-totp.png
node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).secret)' \
  ~/.config/soda-console/totp.json | npx wrangler secret put TOTP_SECRET
rm ~/Desktop/soda-totp.png        # after scanning: the PNG shows the secret
```

Then:

```bash
npm run deploy   # npm run build && wrangler deploy
```

`wrangler.jsonc`: Worker `soda-console`, assets `./dist` (`ASSETS`, `run_worker_first`, SPA fallback),
rate limit `LOGIN_LIMITER` (5 requests / 60 s per IP on `POST /api/login`),
Durable Object `RUNNER_HUB` → class `RunnerHub` (migration `v1`, SQLite-backed).

Secrets: `CONSOLE_PASSWORD_HASH`, `SESSION_SECRET`, `RUNNER_TOKEN`, `TOTP_SECRET`.
The step-up cookie key is derived from `SESSION_SECRET` (HMAC with a fixed label), so there is no extra secret for it.

After pulling runner changes, **re-run the installer** so launchd runs the new code (the config and its token are kept;
an old `{url, token}` file gets the default `roots`):

```bash
../runner/install.sh             # copies sodarun/ and soda-hook to ~/.local/share/soda-runner/app, restarts com.soda.runner
tail -f ~/Library/Logs/soda-runner.log   # expect "hook socket …/runner.sock" and "projects changed: N"
```

## Auth routes

| Route | |
|---|---|
| `POST /api/login {password}` | 200 + `soda_session` cookie (HttpOnly, Secure, SameSite=Strict, 30 days) · 401 wrong password · 429 rate limit |
| `POST /api/logout` | clears the cookie |
| `GET /api/session` | `{authenticated}` |
| `GET /api/cmux/sessions` | `{runnerOnline, lastSeen, items, remote}` (cookie) |
| `GET /api/cmux/workspaces` | cmux sidebar mirror `{runnerOnline, lastSeen, items}` (cookie) |
| `WS /api/cmux/sessions/:id/stream?since=` | chat events of one session (cookie, same Origin required) |
| `WS /api/cmux/live` | runner state + every open permission ask on connect, then updates (cookie, same Origin) |
| `GET /api/projects` | `{runnerOnline, items:[{name, path, branch, dirty, lastCommitAt, sessions}], remote}` (cookie) |
| `GET /api/stepup` | `{configured, active, expiresAt}` |
| `POST /api/stepup {code}` | TOTP (SHA-1, 30 s, 6 digits, ±1 step) → `soda_stepup` cookie (HttpOnly, Secure, SameSite=Strict, 1 hour, bound to the session). A reused step → 401 `code_reused`; 5 tries / 60 s per IP (`LOGIN_LIMITER`) |
| `POST /api/stepup {lock:true}` | clears the step-up cookie ("지금 잠금") |
| `POST /api/projects {name, description?, initPrompt?}` | write: `git init -b main` under the first root, README, first commit; `initPrompt` starts a session |
| `POST /api/cmux/sessions {projectPath, prompt, name?}` | write: new cmux workspace running Claude Code |
| `POST /api/cmux/sessions/:id/messages {text}` | write: `cmux agent message --json` (16 KiB max) → `{data: {sessionId, messageId, state}}` (`queued`/`delivered`) |
| `POST /api/cmux/sessions/:id/slash {text}` | write: types `/name args` into the session's prompt (see "Slash commands") → `{data: {sessionId, command, confirmed}}`; 409 `busy` while Claude works |
| `POST /api/cmux/sessions/:id/screen` | write (step-up, though read only): the session's visible terminal screen, redacted, ≤ 120 lines / 16 KiB → `{data: {screen, screenAt}}` |
| `POST /api/cmux/sessions/:id/key {key}` | write: `key` ∈ `escape left right up down tab enter`, 10 per 5 s per session (429 `rate_limited`); `cmux send-key` to the session's own surface (no `--force`), then the screen again; the audit log keeps the key name only |
| `POST /api/cmux/permissions/:askId {decision}` | write: answer a permission ask (`allow`/`deny`) |

A sent message shows at once as a bubble ("보내는 중" → "전달 대기"/"전달됨", or "전송 실패" with a retry). The runner maps
the `[cmux agent message] … --- end of message <id> ---` block in the transcript to a user message with `via: "cmux"`,
`from` and the same `messageId`, which replaces the bubble. Messages from other agents show with "<from>에서 보냄".
Pending bubbles live in memory and `sessionStorage` (24 h).

Writes need the session cookie, a valid step-up cookie (else 401 `stepup_required`) and the same origin (`Origin`, or
`Sec-Fetch-Site: same-origin`; else 403).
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
- Background tasks panel: the runner follows background `Agent`/`Bash`/`Workflow` launches and their
  `<task-notification>` lines over the whole transcript (`runner/sodarun/tasks.py`) and sends a `tasks` snapshot
  event with every subscribe answer and on each change. Only the redacted description (≤ 120 chars) is sent.
- Subagent chats: a subagent row in the tasks panel (or an Agent tool card) opens `/cmux/<id>/agent/<agentId>`,
  a view-only stream of `<id>.agent.<agentId>`. The runner reads only `<session>/subagents/agent-<hex>.jsonl` next to
  the parent transcript (realpath, no symlinks, `runner/sodarun/subagents.py`); write commands never take that id.

### Install the runner on the Mac

```bash
../runner/install.sh            # venv, launchd agent com.soda.runner, config with a new token
# then put the same token into the Worker (step 3 under Deploy) and deploy
tail -f ~/Library/Logs/soda-runner.log
../runner/uninstall.sh          # remove (keeps runner.json unless --purge-config)
```

**cmux socket access.** cmux's default socket mode ("cmux processes only") lets only processes
started inside cmux terminals write to cmux. The runner runs from launchd, so `agent message`,
new/close workspace and send-key fail with "액세스 거부됨". Switch cmux to **Password mode**:
add `"automation": {"socketControlMode": "password", "socketPassword": "<random>"}` to
`~/.config/cmux/cmux.json` (back it up first), run `cmux reload-config`, and put the same value in
`runner.json` as `cmuxPassword`. The runner exports it as `CMUX_SOCKET_PASSWORD` and never logs it.
Processes inside cmux terminals keep working without a password.

Local end-to-end: put `RUNNER_TOKEN` in `.dev.vars`, `npm run worker:dev`, and point a runner config at
`ws://localhost:8787/runner/connect` with the same token.

## Remote control

```
console ─POST + step-up─▶ Worker ─▶ RunnerHub ─{type, reqId, …}─▶ soda-runner ─▶ cmux / git
soda-hook ─unix socket─▶ soda-runner ─permission_ask─▶ RunnerHub ─WS /api/cmux/live─▶ PermissionSheet
```

The runner does not trust the Worker. It checks every write again (`runner/sodarun/remote.py`):

- paths must resolve (`realpath`) inside `roots` from `runner.json` (default `["~/Documents/git"]`); `..` and symlinks
  that leave the root are refused. New project names match `^[a-z0-9][a-z0-9._-]{0,63}$`.
- `touch ~/.config/soda-console/remote.disabled` refuses every write (viewing stays). Settings shows the state.
- Every command goes to `~/Library/Logs/soda-runner-audit.jsonl` (600, redacted).
- Sessions open with `cmux new-workspace --name <name> --cwd <path> --command <launcher>`. The launcher
  (`~/.config/soda-console/remote/launch/<uuid>/run.sh`, 700) reads the prompt from a 600 file, deletes it, and runs
  `claude --session-id <uuid> --settings ~/.config/soda-console/remote/claude-settings.json -n <name> -- <prompt>`.
  User text never becomes shell text. The console knows the session id at once and opens `/cmux/<uuid>`.
- Remote sessions get one `PermissionRequest` hook (exec form, `timeout` 135 s, `onFailure: block`) that runs
  `soda-hook`. It asks the runner on `~/.config/soda-console/runner.sock` (600 in a 700 folder; the peer uid is checked
  with `LOCAL_PEERCRED`) and waits. No answer in 120 s, a dropped hub link, a socket error or a crash → deny.
  `~/.claude/settings.json` is never changed.
- Folder trust: a folder Claude Code never trusted (every new project) opens with its trust dialog. The runner reads
  the new workspace's screen and the console shows "신뢰 확인 필요" with **이 폴더 신뢰** / **세션 닫기**
  (`POST /api/cmux/sessions/:id/trust|close`, step-up). Trust re-reads that surface, checks it is the dialog for the
  session's own folder, moves from "No, exit" to "Yes, I trust this folder" (one Down), presses one Enter and confirms
  the dialog is gone within 3 s. Only for sessions the runner created; `~/.claude.json` is never edited by the runner.
- Slash commands: a message goes through `cmux agent message`, which hands it to Claude as a quoted message, so
  `/compact` would not run. Typing `/` in the composer opens a menu of the session's built-ins, skills and commands
  (`runner/sodarun/catalog.py`: `~/.claude/{skills,commands}`, `<cwd>/.claude/{skills,commands}`, enabled plugins as
  `<plugin>:<name>`; frontmatter `description` only, redacted, ≤ 500 entries and 64 KiB, cached per cwd for 60 s,
  sent as a `catalog` frame on subscribe). A message that starts with a known `/name` goes to `send_slash`: one line,
  ≤ 2 KiB, no control characters or `\` (cmux would turn `\n` into Enter). The runner checks the name against the
  catalog, reads `sidebar-state` (only idle/waiting/done; `busy` while running), runs
  `cmux send --workspace <ws> --surface <stored surface> -- <text>` (no `--force`: cmux refuses over a draft or a
  dialog), then `send-key enter`, and reads the screen for up to 2 s to see the prompt clear (`confirmed`). An
  unknown `/word` is sent as a normal message after a confirm.
  Built-ins follow code.claude.com/docs/en/commands; `/logout`, `/exit`, `/quit`, `/bug`, `/terminal-setup`, `/vim` and
  `/upgrade` are never offered or typed. Interactive ones (`/status`, `/usage`, `/model`, `/config` …) open a panel
  that writes nothing to the transcript, so the runner reads the screen 1.2 s after Enter (`cmux read-screen`,
  viewport only) and the console shows a "터미널 화면" card (memory only). When the screen shows a panel or picker
  ("Esc to close", "←/→", "Enter to select" …; or switched on by hand) the card has a keypad (← → ↑ ↓ Tab, 패널 닫기
  (Esc), Enter (선택) with a second tap to confirm; arrows/Esc/Enter while the card has focus on desktop), re-reads the
  screen after each key and every 2 s (stops after 5 min idle or when the panel is gone), and says "패널 열림 · 채팅 갱신
  멈춤" on the card and above the composer: Claude Code holds background updates while a panel is open. Hiding the card
  with a panel open asks "터미널 패널도 닫을까요?".
  The catalog reaches the console on subscribe, every 60 s, on `{type:'catalog_request'}` (the composer asks when `/`
  is typed without one; 1 per 10 s per socket) and from DO storage after hibernation; until then the menu shows the
  built-ins with "명령 목록 불러오는 중…". A fullwidth `／` (Korean iOS keyboard) counts as `/`.
- cmux tab: the runner mirrors the cmux sidebar (`workspace list`, `sidebar-state`, `--json list-notifications`) as
  `workspaces{items}` every 5 s (about 0.5 s for 14 workspaces); `GET /api/cmux/workspaces` and the live socket carry it.

### Older history

The stream starts with the last 200 transcript lines. Scrolling near the top (or "이전 대화 불러오기") sends
`{type:'history', beforeSeq, limit≤200}` on the chat socket; the hub forwards it to the runner and returns
`{type:'history', events, fromSeq, toSeq, hasMore, final}` to that socket only (never into its live buffer). The runner keeps
a per-file index of line offsets (`runner/sodarun/history.py`), so a page reads only its own bytes; one page is at most 200
lines and 4 MiB of events. Older items are prepended with the first visible item kept in place; "대화의 시작" shows when
`hasMore` is false. A short tail (tool-heavy) is filled with up to two older pages. Loaded history stays in memory per
session while the app is open; a reload starts from the tail again.

### Attachments (📎)

Up to 4 images (png, jpeg, webp, gif, heic; 20 MB) or videos (mp4, mov; 200 MB) per message. Each file goes
`POST /api/cmux/sessions/:id/attachments {uploadId, name, mime, size, sha256}` → `POST /api/cmux/attachments/:uploadId/chunks
{index, data}` (512 KiB raw, base64; one request per chunk, forwarded to the runner at once, never stored) → `…/end`, or `…/abort`.
All four are writes (step-up, same origin). The runner (`runner/sodarun/attachments.py`) writes to
`<session cwd>/.soda-attachments/<yyyymmdd-hhmmss>-<rand>.<ext>` (never the user's file name), checks size, sha256 and magic
bytes, converts HEIC to JPEG (`sips`), and extracts up to 8 frames of a video (`ffprobe`/`ffmpeg`, optional). It adds
`.soda-attachments/` to the repo's `info/exclude`; partial files go on abort, after 2 min idle and at runner start. The message
then ends with a `첨부:` block of paths relative to the cwd, which Claude Code reads; the chat shows it as thumbnails/chips.

### Claude's images, videos and files (Claude → console)

The runner maps what Claude shows or makes to events without bytes (`runner/sodarun/mediarefs.py`):
`{kind:"media", ref, mime, source, role, name?, toolId?}` for base64 images in the transcript (`<line>:<index>`) and
image/video paths (`p:<sha1(path)[:16]>`) in Read/Write/Edit `file_path`, Bash commands and output, and assistant text;
`{kind:"file", ref, name, ext}` for any other file path there. Per session the runner keeps the map
`ref → (line, index) | path`, built from the whole transcript on subscribe: only refs in it can be fetched.

- **View** (password session): the chat socket sends `fetch_media{reqId, sessionId, ref, variant?:"poster"}`; the hub
  forwards with its own reqId and passes back `media_begin{ref, mime, size}` → `media_chunk{index, data}` (≤ 512 KiB,
  each acked with `media_ack`, at most 4 ahead) → `media_end{sha256}` | `media_error{reason}`. Nothing is stored.
  Images over 1.5 MB or 2048 px and HEIC become a 1600 px JPEG (`sips`); videos stream as they are, posters come from
  `ffmpeg` (`no_poster` without it). Console: lazy thumbnails, a 100 MB blob LRU per session, a zoom viewer.
- **Download** (step-up): `POST /api/cmux/sessions/:id/downloads {ref}` → a one-use 60 s ticket; then
  `fetch_file{reqId, sessionId, ref, ticket}` on the chat socket. Only the hub sets `stepUp: true` toward the runner.
  The original bytes, up to 100 MB; 500 MB per hour. Saving an image/video from the viewer is a download too.
- **Where files may come from** (an allowlist, `runner/sodarun/media.py`): downloads only from `roots` in
  `runner.json`; previews also from Claude's scratch `/private/tmp/claude-<uid>`, `~/Desktop` and
  `~/Pictures/Screenshots`. `/`, the home folder and its ancestors never count, and the session cwd adds nothing.
- **Runner checks**: the ref is in the map; no symlink in any component (`O_NOFOLLOW_ANY`); then on the open fd its
  kernel path (`F_GETPATH`) is checked again against the allowlist and a name denylist on every component (`.env*`,
  keys, `id_rsa*`, `*cred*`, `*secret*`, `*token*`, `*_history`, `.git-credentials`, `.pgpass`, `auth.json`, `oauth*`,
  `cookies*`, `login data`, `*.db`, `*.sqlite*`, `*.keychain*`, `.git/`, `.ssh/`, `.aws/`, `.gnupg/`, `.config/`,
  `.codex/`, `.gemini/`, `.m2/`, `.claude/projects/`…); a regular file with one link (no hardlinks); previews also need
  image/video magic bytes and ≤ 20 MB (image) / 100 MB (video). ffmpeg reads the checked fd (`/dev/fd/N`); tool stderr
  is never logged. `remote.disabled` refuses every download (viewing the transcript's own images stays). Audit: ref,
  mime or ext, size, sha256 prefix, result; never content or the path.
- **Flow control and limits**: at most 4 chunks past the last ack; the runner caps an ack at the last chunk sent and the
  hub drops acks above the chunks it forwarded and cuts a runner that runs ahead. Per chat socket 3 at once and 60 a
  minute; for the whole hub 6 at once and 120 a minute. 25 s without a runner frame ends a transfer in the hub, 30 s in
  the console. Open transfers live in the `media` field of each socket's attachment, so they survive hibernation.
- **Tickets** are bound to the login (sha256 of the session cookie, put on the stream socket by the worker), the session,
  the ref and the step-up (cookie hash; a ticket never outlives it). The hub keeps each login's current step-up (`su:<login>`,
  recorded when a code is verified, cleared on 즉시 잠금 and logout): a ticket is granted and redeemed only under that
  same step-up, so a lock or an expiry voids every outstanding ticket.
- **Buffering**: Workers has no `bufferedAmount`, so each chat socket gets 4 chunks of credit; a transfer's runner
  window is the free credit (at least 1), acks pass one for one, and undelivered bytes per socket are counted and capped.
  The per-minute counts live in the socket attachment and DO storage, so a wake does not reset them.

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
