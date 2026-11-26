// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { signSession } from './auth'
import * as entry from './index'
import { contentSecurityPolicy, handle, verifyRunnerToken, type Env } from './index'

const SECRET = 'test-secret-test-secret-test-secret-0123'
const NOW = Date.UTC(2026, 10, 26, 12, 0, 0)
const HASH =
  '{"alg":"PBKDF2-SHA256","iter":100000,"salt":"AwoRGB8mLTQ7QklQV15lbA==","hash":"4ZbvH6HyNTumS1K8smkxktIGmgIjIFwqdeZwBFYCCkE="}'
const ORIGIN = 'https://soda-console.example.workers.dev'

/** Rate limiter that allows `limit` calls per key, like the real binding with simple:{limit:5}. */
function fakeLimiter(limit = 5) {
  const counts = new Map<string, number>()
  return {
    keys: counts,
    limit: vi.fn(async ({ key }: { key: string }) => {
      const n = (counts.get(key) ?? 0) + 1
      counts.set(key, n)
      return { success: n <= limit }
    }),
  }
}

/** Files that exist in ./dist besides /assets/*. Anything else gets the SPA shell (not_found_handling). */
const DIST_FILES = new Set([
  '/robots.txt',
  '/favicon.svg',
  '/favicon-32.png',
  '/apple-touch-icon.png',
  '/icons/icon-192.png',
  '/icons/icon-512.png',
  '/icons/icon-maskable-512.png',
  '/manifest.webmanifest',
  '/sw.js',
])

function fakeAssets() {
  return {
    fetch: vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input))
      if (url.pathname.startsWith('/assets/')) return new Response('asset', { headers: { 'content-type': 'text/javascript' } })
      if (DIST_FILES.has(url.pathname)) {
        // Like the assets binding: a generic type the Worker may correct.
        return new Response(`file:${url.pathname}`, { headers: { 'content-type': 'application/octet-stream', 'cache-control': 'public, max-age=14400' } })
      }
      return new Response(`<html>shell:${url.pathname}</html>`, { headers: { 'content-type': 'text/html' } })
    }),
  }
}

const RUNNER_TOKEN = 'runner-token-runner-token-runner-token-0123'

/** Durable Object namespace whose single stub records what reached it. */
function fakeHub() {
  const seen: { url: string; method: string; headers: Headers }[] = []
  const stub = {
    fetch: vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const r = input instanceof Request ? input : new Request(String(input), init)
      seen.push({ url: r.url, method: r.method, headers: r.headers })
      const path = new URL(r.url).pathname
      if (path === '/sessions') {
        return new Response(JSON.stringify({ runnerOnline: true, lastSeen: null, items: [] }), {
          headers: { 'content-type': 'application/json' },
        })
      }
      // Node cannot build a 101 response; a 200 marker stands in for the upgrade.
      return new Response(`hub${path}`, { status: 200 })
    }),
  }
  return {
    seen,
    stub,
    idFromName: vi.fn((name: string) => ({ name })),
    get: vi.fn(() => stub),
  }
}

let env: Env & {
  LOGIN_LIMITER: ReturnType<typeof fakeLimiter>
  ASSETS: ReturnType<typeof fakeAssets>
  RUNNER_HUB: ReturnType<typeof fakeHub>
}

beforeEach(() => {
  env = {
    ASSETS: fakeAssets(),
    LOGIN_LIMITER: fakeLimiter(),
    CONSOLE_PASSWORD_HASH: HASH,
    SESSION_SECRET: SECRET,
    RUNNER_HUB: fakeHub(),
    RUNNER_TOKEN,
  } as unknown as typeof env
})

function req(path: string, init: RequestInit & { ip?: string; cookie?: string } = {}) {
  const headers = new Headers(init.headers)
  if (init.ip) headers.set('cf-connecting-ip', init.ip)
  if (init.cookie) headers.set('cookie', init.cookie)
  return new Request(ORIGIN + path, { ...init, headers })
}

function loginReq(password: string, ip = '203.0.113.7', extra: HeadersInit = {}) {
  return req('/api/login', {
    method: 'POST',
    ip,
    headers: { 'content-type': 'application/json', origin: ORIGIN, ...extra },
    body: JSON.stringify({ password }),
  })
}

async function validCookie(now = NOW) {
  return `soda_session=${await signSession(SECRET, now)}`
}

describe('POST /api/login', () => {
  it('sets a hardened session cookie on the right password', async () => {
    const res = await handle(loginReq('soda-local-dev'), env, NOW)
    expect(res.status).toBe(200)
    const cookie = res.headers.get('set-cookie')!
    expect(cookie).toMatch(/^soda_session=[\w-]+\.[\w-]+; HttpOnly; Secure; SameSite=Strict; Path=\/; Max-Age=2592000$/)
    // The issued cookie authenticates the next request.
    const token = cookie.split(';')[0]
    const s = await handle(req('/api/session', { cookie: token }), env, NOW + 1000)
    expect(await s.json()).toEqual({ authenticated: true })
  })

  it('answers 401 without a cookie on a wrong password', async () => {
    const res = await handle(loginReq('nope'), env, NOW)
    expect(res.status).toBe(401)
    expect(res.headers.get('set-cookie')).toBeNull()
  })

  it('rate-limits per IP: the 6th attempt in a window gets 429', async () => {
    for (let i = 0; i < 5; i++) expect((await handle(loginReq('nope'), env, NOW)).status).toBe(401)
    const sixth = await handle(loginReq('soda-local-dev'), env, NOW)
    expect(sixth.status).toBe(429)
    expect(sixth.headers.get('retry-after')).toBe('60')
    expect(sixth.headers.get('set-cookie')).toBeNull() // even the right password
    // Another IP is not affected.
    expect((await handle(loginReq('soda-local-dev', '198.51.100.9'), env, NOW)).status).toBe(200)
    expect(env.LOGIN_LIMITER.limit).toHaveBeenCalledWith({ key: 'login:203.0.113.7' })
  })

  it('checks the rate limit before doing any PBKDF2 work', async () => {
    env.LOGIN_LIMITER.limit.mockResolvedValue({ success: false })
    env.CONSOLE_PASSWORD_HASH = 'broken' // would 500 if reached
    expect((await handle(loginReq('x'), env, NOW)).status).toBe(429)
  })

  it('rejects bad bodies', async () => {
    const bad = (body: string) =>
      handle(req('/api/login', { method: 'POST', ip: '1.1.1.1', headers: { origin: ORIGIN }, body }), env, NOW)
    expect((await bad('not json')).status).toBe(400)
    expect((await bad('{}')).status).toBe(400)
    expect((await bad('{"password":123}')).status).toBe(400)
    expect((await bad(JSON.stringify({ password: 'x'.repeat(5000) }))).status).toBe(413)
  })

  it('rejects cross-site posts', async () => {
    const res = await handle(loginReq('soda-local-dev', '1.1.1.1', { origin: 'https://evil.example' }), env, NOW)
    expect(res.status).toBe(403)
  })

  it('answers 500 without detail when the secret is missing', async () => {
    env.CONSOLE_PASSWORD_HASH = ''
    const res = await handle(loginReq('soda-local-dev'), env, NOW)
    expect(res.status).toBe(500)
    expect(await res.json()).toEqual({ error: 'not_configured' })
  })

  it('only accepts POST', async () => {
    expect((await handle(req('/api/login'), env, NOW)).status).toBe(405)
  })
})

describe('session and logout', () => {
  it('GET /api/session reports false without, with expired, or with tampered cookies', async () => {
    const check = async (cookie?: string, now = NOW) =>
      (await (await handle(req('/api/session', { cookie }), env, now)).json()) as { authenticated: boolean }
    expect(await check()).toEqual({ authenticated: false })
    expect(await check(await validCookie())).toEqual({ authenticated: true })
    expect(await check(await validCookie(), NOW + 31 * 86_400_000)).toEqual({ authenticated: false })
    const c = await validCookie()
    expect(await check(c.slice(0, -3) + 'AAA')).toEqual({ authenticated: false })
    expect(await check('soda_session=garbage')).toEqual({ authenticated: false })
  })

  it('rotating SESSION_SECRET signs everyone out', async () => {
    const cookie = await validCookie()
    env.SESSION_SECRET = 'another-secret-another-secret-another-1'
    const res = await handle(req('/api/session', { cookie }), env, NOW)
    expect(await res.json()).toEqual({ authenticated: false })
  })

  it('POST /api/logout clears the cookie', async () => {
    const res = await handle(req('/api/logout', { method: 'POST', headers: { origin: ORIGIN } }), env, NOW)
    expect(res.status).toBe(200)
    expect(res.headers.get('set-cookie')).toContain('Max-Age=0')
  })
})

describe('gate', () => {
  it('returns 401 for any other /api/* without a session', async () => {
    for (const path of ['/api/projects', '/api/sprints/sp-1', '/api/permissions/ask-1']) {
      const res = await handle(req(path), env, NOW)
      expect(res.status).toBe(401)
      expect(res.headers.get('content-type')).toContain('application/json')
    }
  })

  it('lets a signed-in user through to /api/* (sprint routes 404 until the backend exists)', async () => {
    const res = await handle(req('/api/skills', { cookie: await validCookie() }), env, NOW)
    expect(res.status).toBe(404)
  })

  it('serves the SPA shell for every page when signed out', async () => {
    for (const path of ['/', '/login', '/sprints/sp-1', '/settings?x=1']) {
      const res = await handle(req(path), env, NOW)
      expect(res.status).toBe(200)
      expect(await res.text()).toBe('<html>shell:/</html>')
      expect(res.headers.get('cache-control')).toBe('no-store')
    }
  })

  it('serves bundle assets to signed-out users (the login screen needs them)', async () => {
    const res = await handle(req('/assets/index-abc.js'), env, NOW)
    expect(await res.text()).toBe('asset')
  })

  it('passes signed-in page requests straight to assets (SPA fallback there)', async () => {
    const res = await handle(req('/sprints/sp-1', { cookie: await validCookie() }), env, NOW)
    expect(await res.text()).toBe('<html>shell:/sprints/sp-1</html>')
  })

  it('adds security headers', async () => {
    const res = await handle(req('/'), env, NOW)
    expect(res.headers.get('x-frame-options')).toBe('DENY')
    expect(res.headers.get('content-security-policy')).toContain("frame-ancestors 'none'")
    expect(res.headers.get('x-content-type-options')).toBe('nosniff')
  })

  it('lets object-URL previews load (attachment thumbnails, fetched media)', async () => {
    const csp = (await handle(req('/'), env, NOW)).headers.get('content-security-policy') ?? ''
    expect(csp).toMatch(/img-src 'self' data: blob:;/)
    expect(csp).toMatch(/media-src 'self' blob:;/)
    expect(csp).not.toMatch(/img-src[^;]*https?:/) // still no remote images
  })
})

const SID = '30e0516d-0000-4000-8000-000000000001'
const WS_HEADERS = { upgrade: 'websocket', connection: 'Upgrade' }

describe('GET /runner/connect (runner token, no cookie)', () => {
  const runnerReq = (auth?: string, headers: Record<string, string> = WS_HEADERS, method = 'GET') =>
    req('/runner/connect', { method, headers: { ...headers, ...(auth ? { authorization: auth } : {}) } })

  it('forwards the upgrade to the "default" hub with the right token', async () => {
    const res = await handle(runnerReq(`Bearer ${RUNNER_TOKEN}`), env, NOW)
    expect(await res.text()).toBe('hub/runner')
    expect(env.RUNNER_HUB.idFromName).toHaveBeenCalledWith('default')
    expect(env.RUNNER_HUB.seen[0].headers.get('upgrade')).toBe('websocket')
  })

  it('answers 401 before any upgrade for a missing, wrong or malformed token', async () => {
    for (const auth of [undefined, 'Bearer nope', `Bearer ${RUNNER_TOKEN}x`, `bearer ${RUNNER_TOKEN}`, RUNNER_TOKEN, `Basic ${RUNNER_TOKEN}`]) {
      const res = await handle(runnerReq(auth), env, NOW)
      expect(res.status, String(auth)).toBe(401)
    }
    expect(env.RUNNER_HUB.stub.fetch).not.toHaveBeenCalled()
  })

  it('a session cookie is not a runner token', async () => {
    const res = await handle(req('/runner/connect', { headers: WS_HEADERS, cookie: await validCookie() }), env, NOW)
    expect(res.status).toBe(401)
  })

  it('refuses everything while RUNNER_TOKEN is unset or too short', async () => {
    for (const secret of ['', 'short']) {
      env.RUNNER_TOKEN = secret
      expect((await handle(runnerReq(`Bearer ${secret}`), env, NOW)).status).toBe(401)
    }
  })

  it('needs GET and a websocket upgrade', async () => {
    expect((await handle(runnerReq(`Bearer ${RUNNER_TOKEN}`, {}), env, NOW)).status).toBe(426)
    expect((await handle(runnerReq(`Bearer ${RUNNER_TOKEN}`, WS_HEADERS, 'POST'), env, NOW)).status).toBe(405)
    expect(env.RUNNER_HUB.stub.fetch).not.toHaveBeenCalled()
  })

  it('verifyRunnerToken compares exactly', async () => {
    expect(await verifyRunnerToken(`Bearer ${RUNNER_TOKEN}`, RUNNER_TOKEN)).toBe(true)
    expect(await verifyRunnerToken(`Bearer ${RUNNER_TOKEN.slice(0, -1)}`, RUNNER_TOKEN)).toBe(false)
    expect(await verifyRunnerToken(null, RUNNER_TOKEN)).toBe(false)
    expect(await verifyRunnerToken(`Bearer ${RUNNER_TOKEN} extra`, RUNNER_TOKEN)).toBe(false)
  })
})

describe('cmux console routes (cookie)', () => {
  const stream = (path: string, init: { cookie?: string; origin?: string | null; headers?: Record<string, string> } = {}) =>
    req(path, {
      cookie: init.cookie,
      headers: { ...(init.headers ?? WS_HEADERS), ...(init.origin === null ? {} : { origin: init.origin ?? ORIGIN }) },
    })

  it('GET /api/cmux/sessions needs a session and returns the hub snapshot', async () => {
    expect((await handle(req('/api/cmux/sessions'), env, NOW)).status).toBe(401)
    expect((await handle(req('/api/cmux/sessions', { headers: { authorization: `Bearer ${RUNNER_TOKEN}` } }), env, NOW)).status).toBe(401)
    const res = await handle(req('/api/cmux/sessions', { cookie: await validCookie() }), env, NOW)
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ runnerOnline: true, lastSeen: null, items: [] })
    expect(res.headers.get('cache-control')).toBe('no-store')
    expect(res.headers.get('x-frame-options')).toBe('DENY')
  })

  it('opens a stream for a signed-in, same-origin websocket and passes id and since', async () => {
    const res = await handle(stream(`/api/cmux/sessions/${SID}/stream?since=42`, { cookie: await validCookie() }), env, NOW)
    expect(await res.text()).toBe('hub/stream')
    const u = new URL(env.RUNNER_HUB.seen[0].url)
    expect(u.searchParams.get('session')).toBe(SID)
    expect(u.searchParams.get('since')).toBe('42')
    // The login the socket belongs to, as a hash (download tickets are bound to it); never the cookie.
    expect(u.searchParams.get('console')).toMatch(/^[a-f0-9]{64}$/)
    expect(u.toString()).not.toContain('soda_session')
  })

  it('rejects the stream without a cookie, cross-origin, without Origin, or without upgrade', async () => {
    const cookie = await validCookie()
    const path = `/api/cmux/sessions/${SID}/stream`
    expect((await handle(stream(path), env, NOW)).status).toBe(401)
    expect((await handle(stream(path, { cookie, origin: 'https://evil.example' }), env, NOW)).status).toBe(403)
    expect((await handle(stream(path, { cookie, origin: null }), env, NOW)).status).toBe(403)
    expect((await handle(stream(path, { cookie, headers: {} }), env, NOW)).status).toBe(426)
    expect(env.RUNNER_HUB.stub.fetch).not.toHaveBeenCalled()
  })

  it('rejects malformed session ids', async () => {
    const cookie = await validCookie()
    for (const id of ['short', '..%2F..%2Fetc', 'a'.repeat(80), '%00abcdefgh', '%E0%A4%Aabcdefgh']) {
      const res = await handle(stream(`/api/cmux/sessions/${id}/stream`, { cookie }), env, NOW)
      expect(res.status, id).toBe(400)
    }
  })

  it('the runner path is not reachable under /api with a cookie', async () => {
    const res = await handle(req('/api/runner/connect', { cookie: await validCookie(), headers: WS_HEADERS }), env, NOW)
    expect(res.status).toBe(404)
  })
})

describe('CSP', () => {
  it('connect-src names the same-origin websocket', async () => {
    const res = await handle(req('/'), env, NOW)
    expect(res.headers.get('content-security-policy')).toContain(
      "connect-src 'self' wss://soda-console.example.workers.dev;",
    )
    expect(contentSecurityPolicy('http://localhost:8787')).toContain("connect-src 'self' ws://localhost:8787;")
    expect(contentSecurityPolicy()).toContain("connect-src 'self';")
  })
})

describe('entry module', () => {
  it('exports only functions, classes and the default handler (workerd rejects anything else)', () => {
    for (const [name, value] of Object.entries(entry)) {
      if (name === 'default') expect(typeof (value as { fetch?: unknown }).fetch).toBe('function')
      else expect(typeof value, name).toBe('function')
    }
    expect(typeof entry.RunnerHub).toBe('function')
  })
})

describe('public files before sign-in (PWA)', () => {
  const body = async (path: string, init: RequestInit = {}) => {
    const res = await handle(req(path, init), env, NOW)
    return { res, text: await res.text() }
  }

  it('serves the manifest, icons, favicons and sw.js with the right types', async () => {
    const expected: Record<string, string> = {
      '/manifest.webmanifest': 'application/manifest+json; charset=utf-8',
      '/sw.js': 'text/javascript; charset=utf-8',
      '/icons/icon-192.png': 'image/png',
      '/icons/icon-512.png': 'image/png',
      '/icons/icon-maskable-512.png': 'image/png',
      '/apple-touch-icon.png': 'image/png',
      '/favicon.svg': 'image/svg+xml',
      '/favicon-32.png': 'image/png',
    }
    for (const [path, type] of Object.entries(expected)) {
      const { res, text } = await body(path)
      expect(text, path).toBe(`file:${path}`)
      expect(res.headers.get('content-type'), path).toBe(type)
      expect(res.headers.get('x-content-type-options')).toBe('nosniff')
    }
  })

  it('sw.js is never cached and may control the whole origin', async () => {
    const { res } = await body('/sw.js')
    expect(res.headers.get('cache-control')).toBe('no-cache')
    expect(res.headers.get('service-worker-allowed')).toBe('/')
  })

  it('opens nothing else: other paths get the login shell, not the file', async () => {
    const closed = [
      '/icons/other.png',
      '/icons/',
      '/icons/icon-192.png.map',
      '/manifest.webmanifest/x',
      '/sw.js.map',
      '/favicon.ico',
      '/apple-touch-icon-precomposed.png',
      '/assets/../index.html',
      '/assets/sub/dir.js',
      '/assets/index.js.map',
      '/index.html',
      '/.dev.vars',
      '/wrangler.jsonc',
    ]
    for (const path of closed) {
      const { res, text } = await body(path)
      expect(text, path).toBe('<html>shell:/</html>')
      expect(res.headers.get('cache-control'), path).toBe('no-store')
    }
  })

  it('only GET and HEAD reach the public files', async () => {
    const { text } = await body('/manifest.webmanifest', { method: 'POST' })
    expect(text).toBe('<html>shell:/</html>')
  })

  it('CSP allows the same-origin worker and manifest', async () => {
    const { res } = await body('/')
    const csp = res.headers.get('content-security-policy')!
    expect(csp).toContain("worker-src 'self'")
    expect(csp).toContain("manifest-src 'self'")
  })
})
