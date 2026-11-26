// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { signSession } from './auth'
import { handle, type Env } from './index'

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

function fakeAssets() {
  return {
    fetch: vi.fn(async (input: RequestInfo | URL) => {
      const url = new URL(input instanceof Request ? input.url : String(input))
      const body = url.pathname.startsWith('/assets/') ? 'asset' : `<html>shell:${url.pathname}</html>`
      return new Response(body, { headers: { 'content-type': url.pathname.startsWith('/assets/') ? 'text/javascript' : 'text/html' } })
    }),
  }
}

let env: Env & { LOGIN_LIMITER: ReturnType<typeof fakeLimiter>; ASSETS: ReturnType<typeof fakeAssets> }

beforeEach(() => {
  env = {
    ASSETS: fakeAssets(),
    LOGIN_LIMITER: fakeLimiter(),
    CONSOLE_PASSWORD_HASH: HASH,
    SESSION_SECRET: SECRET,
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

  it('lets a signed-in user through to /api/* (404 until the backend exists)', async () => {
    const res = await handle(req('/api/projects', { cookie: await validCookie() }), env, NOW)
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
})
