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
import { SESSION_ID_RE } from './cmux/protocol'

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
}

// Not exported: the Worker entry module may export only handlers and classes.
const MIN_RUNNER_TOKEN_CHARS = 32

const MAX_LOGIN_BODY = 4096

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
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; " +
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

/** Cookie-authed cmux routes. Returns null when the path is not one of them. */
async function cmuxApi(request: Request, env: Env, url: URL): Promise<Response | null> {
  if (url.pathname === '/api/cmux/sessions') {
    if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
    const res = await hub(env).fetch('https://hub/sessions')
    return withHeaders(res, { 'cache-control': 'no-store' })
  }
  const m = STREAM_PATH.exec(url.pathname)
  if (!m) return null
  if (request.method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
  // Browsers always send Origin on WebSocket upgrades; a missing one is not a browser on this site.
  if (request.headers.get('origin') !== url.origin) return json({ error: 'forbidden' }, 403)
  if (!isWebSocketUpgrade(request)) return json({ error: 'upgrade_required' }, 426, { upgrade: 'websocket' })
  // Ids are [A-Za-z0-9-]; anything percent-encoded is not one.
  const id = m[1]
  if (!SESSION_ID_RE.test(id)) return json({ error: 'bad_session_id' }, 400)
  const target = new URL('https://hub/stream')
  target.searchParams.set('session', id)
  target.searchParams.set('since', url.searchParams.get('since') ?? '0')
  return hub(env).fetch(new Request(target, request))
}

/** Blocks cross-site POSTs even if a browser ignores SameSite. Requests without Origin (curl) pass. */
function sameOrigin(request: Request, url: URL): boolean {
  const origin = request.headers.get('origin')
  return !origin || origin === url.origin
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
    return json({ ok: true }, 200, { 'set-cookie': clearSessionCookie() })
  }
  if (pathname === '/api/session') {
    if (method !== 'GET') return json({ error: 'method_not_allowed' }, 405, { allow: 'GET' })
    return json({ authenticated: await isAuthenticated(request, env, nowMs) })
  }

  if (!(await isAuthenticated(request, env, nowMs))) return json({ error: 'unauthorized' }, 401)
  const cmux = await cmuxApi(request, env, url)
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
