import {
  clearSessionCookie,
  readCookie,
  SESSION_COOKIE,
  sessionCookie,
  signSession,
  verifyPassword,
  timingSafeEqual,
  verifySession,
} from './auth'
import { sha256Hex } from './cmux/mediaRelay'
import { ASK_ID_RE, MEDIA_REF_RE, parseConsoleCommand, SESSION_ID_RE, STREAM_ID_RE, UPLOAD_ID_RE, type ConsoleCommand } from './cmux/protocol'
import { clearStepUpCookie, signStepUp, STEPUP_COOKIE, STEPUP_TTL_SECONDS, stepUpCookie, verifyStepUp } from './stepup'
import { verifyTotp } from './totp'

export { RunnerHub } from './cmux/RunnerHub'

export interface Env {
  /** Static assets from ./dist (wrangler `assets.binding`). */
  ASSETS: Fetcher
  /** Workers Rate Limiting binding: 5 login attempts per 60 s per IP. */
  LOGIN_LIMITER: RateLimit
  /** Secret. JSON `{alg, iter, salt, hash}` (base64). */
  CONSOLE_PASSWORD_HASH: string
  /** Secret. HMAC key for the session cookie. Rotate it to log out every session. */
  SESSION_SECRET: string
  /** Durable Object namespace of RunnerHub (one instance named "default"). */
  RUNNER_HUB: DurableObjectNamespace
  /** Secret. Bearer token of the Mac soda-runner (>= 32 chars). Separate from the login. */
  RUNNER_TOKEN: string
  /** Secret. Base32 TOTP key for the step-up before write actions (`scripts/totp-setup.mjs`). */
  TOTP_SECRET?: string
}

// Not exported: the Worker entry module may export only handlers and classes.
const MIN_RUNNER_TOKEN_CHARS = 32

const MAX_LOGIN_BODY = 4096
/** Write bodies: a 16 KiB message or prompt plus JSON overhead. */
const MAX_WRITE_BODY = 64 * 1024
/** One attachment chunk: 512 KiB as base64 plus JSON framing. */
const MAX_CHUNK_BODY = 720 * 1024

/**
 * Files served before sign-in: the SPA bundle (the login screen is part of it) and what a
 * browser fetches without cookies to install the app (manifest, icons, service worker).
 * Exact names only; anything else is the login shell.
 */
const PUBLIC_FILES: Record<string, Record<string, string>> = {
  '/robots.txt': {},
  '/favicon.svg': { 'content-type': 'image/svg+xml' },
  '/favicon-32.png': { 'content-type': 'image/png' },
  '/apple-touch-icon.png': { 'content-type': 'image/png' },
  '/icons/icon-192.png': { 'content-type': 'image/png' },
  '/icons/icon-512.png': { 'content-type': 'image/png' },
  '/icons/icon-maskable-512.png': { 'content-type': 'image/png' },
  '/manifest.webmanifest': { 'content-type': 'application/manifest+json; charset=utf-8' },
  // Browsers check the worker script on every navigation; never let a cache pin an old one.
  '/sw.js': {
    'content-type': 'text/javascript; charset=utf-8',
    'cache-control': 'no-cache',
    'service-worker-allowed': '/',
  },
}

/** Hashed build output: /assets/<name>-<hash>.<ext>, no subfolders. */
const BUNDLE_ASSET = /^\/assets\/[A-Za-z0-9._-]+\.(?:js|css|woff2?|png|svg|webp)$/

export function publicFileHeaders(pathname: string): Record<string, string> | undefined {
  if (Object.hasOwn(PUBLIC_FILES, pathname)) return PUBLIC_FILES[pathname]
  if (BUNDLE_ASSET.test(pathname) && !pathname.includes('..')) return {}
  return undefined
}

/**
 * `connect-src` names this host's WebSocket origin explicitly: `'self'` alone does not
 * cover ws/wss in older Safari. `ws://` only when the site itself is plain http (local dev).
 */
export function contentSecurityPolicy(origin?: string): string {
  let connect = "'self'"
  if (origin) {
    const u = new URL(origin)
    connect += ` ${u.protocol === 'https:' ? 'wss' : 'ws'}://${u.host}`
  }
  return (
    // blob: = object URLs this page made itself (attachment thumbnails, fetched media); never remote.
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; " +
    "media-src 'self' blob:; " +
    `connect-src ${connect}; worker-src 'self'; manifest-src 'self'; frame-ancestors 'none'; base-uri 'none'; ` +
    "form-action 'self'"
  )
}

const SECURITY_HEADERS: Record<string, string> = {
  'x-content-type-options': 'nosniff',
  'x-frame-options': 'DENY',
  'referrer-policy': 'no-referrer',
  'permissions-policy': 'camera=(), microphone=(), geolocation=()',
}

function withHeaders(res: Response, extra: Record<string, string> = {}, origin?: string): Response {
  const out = new Response(res.body, res)
  const headers = { ...SECURITY_HEADERS, 'content-security-policy': contentSecurityPolicy(origin), ...extra }
  for (const [k, v] of Object.entries(headers)) out.headers.set(k, v)
  return out
}

function json(body: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return withHeaders(
    new Response(JSON.stringify(body), {
      status,
      headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store', ...headers },
    }),
  )
}

const enc = new TextEncoder()

async function sha256(text: string): Promise<Uint8Array> {
  return new Uint8Array(await crypto.subtle.digest('SHA-256', enc.encode(text)))
}

/** `Authorization: Bearer <RUNNER_TOKEN>`, compared in constant time (hashes hide the length). */
export async function verifyRunnerToken(header: string | null, secret: string | undefined): Promise<boolean> {
  if (!secret || secret.length < MIN_RUNNER_TOKEN_CHARS || !header) return false
  const m = /^Bearer ([\x21-\x7e]{1,512})$/.exec(header)
  if (!m) return false
  return timingSafeEqual(await sha256(m[1]), await sha256(secret))
}

function isHtml(res: Response): boolean {
  return (res.headers.get('content-type') ?? '').startsWith('text/html')
}

function isWebSocketUpgrade(request: Request): boolean {
  return request.headers.get('upgrade')?.toLowerCase() === 'websocket'
}

function hub(env: Env): DurableObjectStub {
  return env.RUNNER_HUB.get(env.RUNNER_HUB.idFromName('default'))
}

/** `GET /runner/connect`: the Mac runner's WebSocket. Token checked before the upgrade. */
async function runnerConnect(request: Request, env: Env): Promise<Response> {
  if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
  if (!(await verifyRunnerToken(request.headers.get('authorization'), env.RUNNER_TOKEN))) {
    return json({ error: 'unauthorized' }, 401)
  }
  if (!isWebSocketUpgrade(request)) return json({ error: 'upgrade_required' }, 426, { upgrade: 'websocket' })
  return hub(env).fetch(new Request('https://hub/runner', request))
}

const STREAM_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/stream$/
const MESSAGES_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/messages$/
const SLASH_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/slash$/
/** Terminal screen of interactive commands: read it again, or press Esc (step-up like every cmux action). */
const SCREEN_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/(screen|key)$/
const PERMISSION_PATH = /^\/api\/cmux\/permissions\/([^/]+)$/
const SESSION_ACTION_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/(trust|close)$/
const DOWNLOAD_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/downloads$/
const ATTACH_BEGIN_PATH = /^\/api\/cmux\/sessions\/([^/]+)\/attachments$/
const ATTACH_STEP_PATH = /^\/api\/cmux\/attachments\/([^/]+)\/(chunks|end|abort)$/

/** Cookie-authed cmux routes. Returns null when the path is not one of them. */
async function cmuxApi(request: Request, env: Env, url: URL, nowMs: number): Promise<Response | null> {
  if (url.pathname === '/api/cmux/sessions') {
    if (request.method === 'POST') return writeCommand(request, env, url, nowMs, 'create_session', {})
    if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET, POST' })
    const res = await hub(env).fetch('https://hub/sessions')
    return withHeaders(res, { 'cache-control': 'no-store' })
  }
  if (url.pathname === '/api/cmux/workspaces') {
    if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
    return withHeaders(await hub(env).fetch('https://hub/workspaces'), { 'cache-control': 'no-store' })
  }
  if (url.pathname === '/api/projects') {
    if (request.method === 'POST') return writeCommand(request, env, url, nowMs, 'create_project', {})
    if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET, POST' })
    return withHeaders(await hub(env).fetch('https://hub/projects'), { 'cache-control': 'no-store' })
  }
  const msg = MESSAGES_PATH.exec(url.pathname)
  if (msg) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(msg[1])) return json({ error: 'bad_session_id' }, 400)
    return writeCommand(request, env, url, nowMs, 'send_message', { sessionId: msg[1] })
  }
  // A slash command is typed into the session's terminal prompt (a message would arrive quoted).
  const slash = SLASH_PATH.exec(url.pathname)
  if (slash) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(slash[1])) return json({ error: 'bad_session_id' }, 400)
    return writeCommand(request, env, url, nowMs, 'send_slash', { sessionId: slash[1] })
  }
  // Downloads of a file Claude referenced: "a file leaves the Mac", so same origin + step-up like a
  // write. The answer is a one-use ticket for the stream socket's fetch_file (see cmux/mediaRelay.ts).
  const dl = DOWNLOAD_PATH.exec(url.pathname)
  if (dl) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(dl[1])) return json({ error: 'bad_session_id' }, 400)
    if (!strictSameOrigin(request, url)) return json({ error: 'forbidden' }, 403)
    if ((await stepUpExpiry(request, env, nowMs)) === null) return json({ error: 'stepup_required' }, 401)
    const body = await readJson(request)
    if (body instanceof Response) return body
    const ref = (body as { ref?: unknown } | null)?.ref
    if (typeof ref !== 'string' || !MEDIA_REF_RE.test(ref)) return json({ error: 'bad_request' }, 400)
    // The ticket is bound to this login (session cookie hash), the step-up (cookie hash, expiry), the session and the ref.
    const stepUpExp = (await stepUpExpiry(request, env, nowMs)) as number
    const res = await hub(env).fetch('https://hub/download_grant', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({
        sessionId: dl[1],
        ref,
        console: await sha256Hex(sessionToken(request) ?? ''),
        stepUp: await sha256Hex(readCookie(request.headers.get('cookie'), STEPUP_COOKIE) ?? ''),
        stepUpExp,
      }),
    })
    return withHeaders(res, { 'cache-control': 'no-store' })
  }
  const scr = SCREEN_PATH.exec(url.pathname)
  if (scr) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(scr[1])) return json({ error: 'bad_session_id' }, 400)
    return writeCommand(request, env, url, nowMs, scr[2] === 'screen' ? 'read_screen' : 'send_key', { sessionId: scr[1] })
  }
  // Attachments: begin → chunks (one POST per 512 KiB, each forwarded to the runner at once, never
  // stored) → end, or abort. Every step is a write: same origin + step-up, like messages.
  const attach = ATTACH_BEGIN_PATH.exec(url.pathname)
  if (attach) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(attach[1])) return json({ error: 'bad_session_id' }, 400)
    return writeCommand(request, env, url, nowMs, 'attach_begin', { sessionId: attach[1] })
  }
  const step = ATTACH_STEP_PATH.exec(url.pathname)
  if (step) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!UPLOAD_ID_RE.test(step[1])) return json({ error: 'bad_request' }, 400)
    const type = step[2] === 'chunks' ? 'attach_chunk' : step[2] === 'end' ? 'attach_end' : 'attach_abort'
    return writeCommand(request, env, url, nowMs, type, { uploadId: step[1] }, (b) => b, type === 'attach_chunk' ? MAX_CHUNK_BODY : MAX_WRITE_BODY)
  }
  const action = SESSION_ACTION_PATH.exec(url.pathname)
  if (action) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!SESSION_ID_RE.test(action[1])) return json({ error: 'bad_session_id' }, 400)
    return writeCommand(request, env, url, nowMs, action[2] === 'trust' ? 'trust_folder' : 'close_session', { sessionId: action[1] })
  }
  const perm = PERMISSION_PATH.exec(url.pathname)
  if (perm) {
    if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!ASK_ID_RE.test(perm[1])) return json({ error: 'bad_ask_id' }, 400)
    return writeCommand(request, env, url, nowMs, 'permission_decision', { askId: perm[1] }, (body) => {
      const d = (body as { decision?: unknown }).decision
      return d === 'allow' || d === 'deny' ? { allow: d === 'allow' } : null
    })
  }
  if (url.pathname === '/api/cmux/live') {
    if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
    if (request.headers.get('origin') !== url.origin) return json({ error: 'forbidden' }, 403)
    if (!isWebSocketUpgrade(request)) return json({ error: 'upgrade_required' }, 426, { upgrade: 'websocket' })
    return hub(env).fetch(new Request('https://hub/live', request))
  }
  const m = STREAM_PATH.exec(url.pathname)
  if (!m) return null
  if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
  // Browsers always send Origin on WebSocket upgrades; a missing one is not a browser on this site.
  if (request.headers.get('origin') !== url.origin) return json({ error: 'forbidden' }, 403)
  if (!isWebSocketUpgrade(request)) return json({ error: 'upgrade_required' }, 426, { upgrade: 'websocket' })
  // Ids are [A-Za-z0-9-]; anything percent-encoded is not one.
  const id = m[1]
  if (!STREAM_ID_RE.test(id)) return json({ error: 'bad_session_id' }, 400) // a session or `<id>.agent.<hex>`
  const target = new URL('https://hub/stream')
  target.searchParams.set('session', id)
  target.searchParams.set('since', url.searchParams.get('since') ?? '0')
  // Which login this socket is (download tickets are bound to it). Never the cookie itself.
  target.searchParams.set('console', await sha256Hex(sessionToken(request) ?? ''))
  return hub(env).fetch(new Request(target, request))
}

/** Blocks cross-site POSTs even if a browser ignores SameSite. Requests without Origin (curl) pass. */
function sameOrigin(request: Request, url: URL): boolean {
  const origin = request.headers.get('origin')
  return !origin || origin === url.origin
}

/**
 * Write actions need positive proof of the same origin: an `Origin` equal to this site,
 * or (no Origin) `Sec-Fetch-Site: same-origin`. A request with neither is refused.
 */
export function strictSameOrigin(request: Request, url: URL): boolean {
  const origin = request.headers.get('origin')
  if (origin) return origin === url.origin
  return request.headers.get('sec-fetch-site') === 'same-origin'
}

function sessionToken(request: Request): string | undefined {
  return readCookie(request.headers.get('cookie'), SESSION_COOKIE)
}

/** The step-up cookie's expiry (ms) when it is valid for this session, else null. */
export async function stepUpExpiry(request: Request, env: Env, nowMs: number): Promise<number | null> {
  if (!env.SESSION_SECRET) return null
  try {
    const p = await verifyStepUp(readCookie(request.headers.get('cookie'), STEPUP_COOKIE), env.SESSION_SECRET, sessionToken(request), nowMs)
    return p ? p.exp * 1000 : null
  } catch {
    return null
  }
}

async function readJson(request: Request, maxBody = MAX_WRITE_BODY): Promise<unknown | Response> {
  const length = Number(request.headers.get('content-length') ?? '0')
  if (length > maxBody) return json({ error: 'too_large' }, 413)
  const text = await request.text()
  if (text.length > maxBody) return json({ error: 'too_large' }, 413)
  try {
    return JSON.parse(text) as unknown
  } catch {
    return json({ error: 'bad_request' }, 400)
  }
}

/**
 * Every write: same origin, a valid step-up for this session (the session itself was checked
 * before), a validated body, then the RunnerHub forwards it to the runner and waits.
 */
async function writeCommand(
  request: Request,
  env: Env,
  url: URL,
  nowMs: number,
  type: ConsoleCommand['type'],
  fromPath: Record<string, unknown>,
  mapBody: (body: Record<string, unknown>) => Record<string, unknown> | null = (b) => b,
  maxBody = MAX_WRITE_BODY,
): Promise<Response> {
  if (!strictSameOrigin(request, url)) return json({ error: 'forbidden' }, 403)
  if ((await stepUpExpiry(request, env, nowMs)) === null) return json({ error: 'stepup_required' }, 401)
  const body = await readJson(request, maxBody)
  if (body instanceof Response) return body
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return json({ error: 'bad_request' }, 400)
  const mapped = mapBody(body as Record<string, unknown>)
  if (!mapped) return json({ error: 'bad_request' }, 400)
  const cmd = parseConsoleCommand(type, { ...mapped, ...fromPath })
  if ('error' in cmd) return json({ error: cmd.error }, 400)
  const res = await hub(env).fetch('https://hub/command', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify(cmd),
  })
  return withHeaders(res, { 'cache-control': 'no-store' })
}

/** Lock or logout: the hub forgets the login's step-up, so its download tickets stop working. */
async function forgetStepUp(env: Env, request: Request): Promise<void> {
  const token = sessionToken(request)
  if (!token) return
  try {
    await hub(env).fetch('https://hub/stepup/current', {
      method: 'POST',
      headers: { 'content-type': 'application/json' },
      body: JSON.stringify({ console: await sha256Hex(token), clear: true }),
    })
  } catch {
    // the cookie is cleared anyway; tickets also end with the step-up's own expiry
  }
}

/** `GET /api/stepup`: state. `POST /api/stepup {code}`: verify a TOTP code. `POST {lock:true}`: forget it. */
async function stepUp(request: Request, env: Env, url: URL, nowMs: number): Promise<Response> {
  if (request.method === 'GET') {
    const exp = await stepUpExpiry(request, env, nowMs)
    return json({
      configured: !!env.TOTP_SECRET,
      active: exp !== null,
      expiresAt: exp ? new Date(exp).toISOString() : null,
    })
  }
  if (request.method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET, POST' })
  if (!strictSameOrigin(request, url)) return json({ error: 'forbidden' }, 403)
  const body = await readJson(request)
  if (body instanceof Response) return body
  const { code, lock } = (body ?? {}) as { code?: unknown; lock?: unknown }
  if (lock === true) {
    await forgetStepUp(env, request) // outstanding download tickets die with it
    return json({ ok: true, active: false }, 200, { 'set-cookie': clearStepUpCookie() })
  }

  const ip = request.headers.get('cf-connecting-ip') ?? 'unknown'
  const { success } = await env.LOGIN_LIMITER.limit({ key: `stepup:${ip}` })
  if (!success) return json({ error: 'rate_limited' }, 429, { 'retry-after': '60' })
  if (!env.TOTP_SECRET) return json({ error: 'not_configured' }, 503)
  if (typeof code !== 'string' || !/^\d{6}$/.test(code)) return json({ error: 'bad_code' }, 400)
  let step: number | null
  try {
    step = await verifyTotp(env.TOTP_SECRET, code, nowMs)
  } catch {
    return json({ error: 'not_configured' }, 503)
  }
  if (step === null) return json({ error: 'invalid_code' }, 401)
  const claim = await hub(env).fetch('https://hub/stepup/claim', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ step }),
  })
  if (claim.status === 409) return json({ error: 'code_reused' }, 401)
  if (!claim.ok) return json({ error: 'unavailable' }, 503)
  const token = await signStepUp(env.SESSION_SECRET, sessionToken(request)!, nowMs)
  const exp = (Math.floor(nowMs / 1000) + STEPUP_TTL_SECONDS) * 1000
  // The hub only honours download tickets made under the login's current step-up (hashes only).
  await hub(env).fetch('https://hub/stepup/current', {
    method: 'POST',
    headers: { 'content-type': 'application/json' },
    body: JSON.stringify({ console: await sha256Hex(sessionToken(request)!), stepUp: await sha256Hex(token), exp }),
  })
  return json({ ok: true, active: true, expiresAt: new Date(exp).toISOString() }, 200, { 'set-cookie': stepUpCookie(token) })
}

export async function isAuthenticated(request: Request, env: Env, nowMs: number): Promise<boolean> {
  const token = readCookie(request.headers.get('cookie'), SESSION_COOKIE)
  if (!token || !env.SESSION_SECRET) return false
  try {
    return (await verifySession(token, env.SESSION_SECRET, nowMs)) !== null
  } catch {
    return false
  }
}

async function login(request: Request, env: Env, url: URL, nowMs: number): Promise<Response> {
  if (!sameOrigin(request, url)) return json({ error: 'forbidden' }, 403)

  const ip = request.headers.get('cf-connecting-ip') ?? 'unknown'
  const { success } = await env.LOGIN_LIMITER.limit({ key: `login:${ip}` })
  if (!success) return json({ error: 'rate_limited' }, 429, { 'retry-after': '60' })

  const length = Number(request.headers.get('content-length') ?? '0')
  if (length > MAX_LOGIN_BODY) return json({ error: 'too_large' }, 413)
  let password: unknown
  try {
    const text = await request.text()
    if (text.length > MAX_LOGIN_BODY) return json({ error: 'too_large' }, 413)
    password = (JSON.parse(text) as { password?: unknown }).password
  } catch {
    return json({ error: 'bad_request' }, 400)
  }
  if (typeof password !== 'string' || password.length === 0 || password.length > 1024) {
    return json({ error: 'bad_request' }, 400)
  }

  let ok: boolean
  try {
    ok = await verifyPassword(password, env.CONSOLE_PASSWORD_HASH)
  } catch {
    // Missing or malformed secret. Do not say which.
    return json({ error: 'not_configured' }, 500)
  }
  if (!ok) return json({ error: 'invalid_password' }, 401)

  let token: string
  try {
    token = await signSession(env.SESSION_SECRET, nowMs)
  } catch {
    return json({ error: 'not_configured' }, 500)
  }
  return json({ ok: true }, 200, { 'set-cookie': sessionCookie(token) })
}

async function api(request: Request, env: Env, url: URL, nowMs: number): Promise<Response> {
  const { pathname } = url
  const method = request.method

  if (pathname === '/api/login') {
    if (method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    return login(request, env, url, nowMs)
  }
  if (pathname === '/api/logout') {
    if (method !== 'POST') return json({ error: 'method_not_allowed' }, 405, { allow: 'POST' })
    if (!sameOrigin(request, url)) return json({ error: 'forbidden' }, 403)
    await forgetStepUp(env, request)
    const out = json({ ok: true }, 200, { 'set-cookie': clearSessionCookie() })
    out.headers.append('set-cookie', clearStepUpCookie())
    return out
  }
  if (pathname === '/api/session') {
    if (method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
    return json({ authenticated: await isAuthenticated(request, env, nowMs) })
  }

  if (!(await isAuthenticated(request, env, nowMs))) return json({ error: 'unauthorized' }, 401)
  if (pathname === '/api/stepup') return stepUp(request, env, url, nowMs)
  const cmux = await cmuxApi(request, env, url, nowMs)
  if (cmux) return cmux
  // Sprint routes arrive with the SprintHub backend; the console mocks them for now.
  return json({ error: 'not_found' }, 404)
}

export async function handle(request: Request, env: Env, nowMs = Date.now()): Promise<Response> {
  const url = new URL(request.url)
  // Outside the cookie gate, but behind its own token.
  if (url.pathname === '/runner/connect') return runnerConnect(request, env)
  if (url.pathname === '/api' || url.pathname.startsWith('/api/')) return api(request, env, url, nowMs)

  const publicHeaders = publicFileHeaders(url.pathname)
  if (publicHeaders && (request.method === 'GET' || request.method === 'HEAD')) {
    const res = await env.ASSETS.fetch(request)
    // A missing file falls back to the SPA shell (not_found_handling); keep its own type then.
    return withHeaders(res, res.ok && !isHtml(res) ? publicHeaders : {}, url.origin)
  }
  if (await isAuthenticated(request, env, nowMs)) {
    // SPA fallback for unknown paths comes from `not_found_handling`.
    return withHeaders(await env.ASSETS.fetch(request), {}, url.origin)
  }
  // Signed out: every page gets the app shell, which routes to /login.
  const shell = await env.ASSETS.fetch(new Request(new URL('/', url), { headers: request.headers }))
  return withHeaders(shell, { 'cache-control': 'no-store' }, url.origin)
}

export default {
  fetch: (request, env) => handle(request, env),
} satisfies ExportedHandler<Env>
