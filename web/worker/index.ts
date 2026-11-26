import {
  clearSessionCookie,
  readCookie,
  SESSION_COOKIE,
  sessionCookie,
  signSession,
  verifyPassword,
  verifySession,
} from './auth'

export interface Env {
  /** Static assets from ./dist (wrangler `assets.binding`). */
  ASSETS: Fetcher
  /** Workers Rate Limiting binding: 5 login attempts per 60 s per IP. */
  LOGIN_LIMITER: RateLimit
  /** Secret. JSON `{alg, iter, salt, hash}` (base64). */
  CONSOLE_PASSWORD_HASH: string
  /** Secret. HMAC key for the session cookie. Rotate it to log out every session. */
  SESSION_SECRET: string
}

const MAX_LOGIN_BODY = 4096

/** Files the login screen needs before the user is signed in (the whole SPA bundle is one app). */
function isPublicAsset(pathname: string): boolean {
  return pathname.startsWith('/assets/') || pathname === '/favicon.svg' || pathname === '/robots.txt'
}

const SECURITY_HEADERS: Record<string, string> = {
  'x-content-type-options': 'nosniff',
  'x-frame-options': 'DENY',
  'referrer-policy': 'no-referrer',
  'permissions-policy': 'camera=(), microphone=(), geolocation=()',
  'content-security-policy':
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; " +
    "connect-src 'self' wss:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}

function withHeaders(res: Response, extra: Record<string, string> = {}): Response {
  const out = new Response(res.body, res)
  for (const [k, v] of Object.entries({ ...SECURITY_HEADERS, ...extra })) out.headers.set(k, v)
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
  // The console runs on MockApi for now. Sprint routes arrive with the Durable Object backend.
  return json({ error: 'not_found' }, 404)
}

export async function handle(request: Request, env: Env, nowMs = Date.now()): Promise<Response> {
  const url = new URL(request.url)
  if (url.pathname === '/api' || url.pathname.startsWith('/api/')) return api(request, env, url, nowMs)

  if (isPublicAsset(url.pathname) || (await isAuthenticated(request, env, nowMs))) {
    // SPA fallback for unknown paths comes from `not_found_handling`.
    return withHeaders(await env.ASSETS.fetch(request))
  }
  // Signed out: every page gets the app shell, which routes to /login.
  const shell = await env.ASSETS.fetch(new Request(new URL('/', url), { headers: request.headers }))
  return withHeaders(shell, { 'cache-control': 'no-store' })
}

export default {
  fetch: (request, env) => handle(request, env),
} satisfies ExportedHandler<Env>
