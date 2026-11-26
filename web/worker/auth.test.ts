// @vitest-environment node
import { describe, expect, it } from 'vitest'
import {
  base64UrlToBytes,
  bytesToBase64Url,
  clearSessionCookie,
  hashPassword,
  parsePasswordHash,
  readCookie,
  sessionCookie,
  signSession,
  SESSION_TTL_SECONDS,
  timingSafeEqual,
  verifyPassword,
  verifySession,
} from './auth'

const SECRET = 'test-secret-test-secret-test-secret-0123'
const NOW = Date.UTC(2026, 10, 26, 12, 0, 0)
// Same fixture as .dev.vars.example (password: soda-local-dev).
const DEV_HASH =
  '{"alg":"PBKDF2-SHA256","iter":100000,"salt":"AwoRGB8mLTQ7QklQV15lbA==","hash":"4ZbvH6HyNTumS1K8smkxktIGmgIjIFwqdeZwBFYCCkE="}'

describe('timingSafeEqual', () => {
  const b = (...xs: number[]) => new Uint8Array(xs)
  it('is true only for equal bytes', () => {
    expect(timingSafeEqual(b(1, 2, 3), b(1, 2, 3))).toBe(true)
    expect(timingSafeEqual(b(1, 2, 3), b(1, 2, 4))).toBe(false)
    expect(timingSafeEqual(b(9, 2, 3), b(1, 2, 3))).toBe(false)
  })
  it('is false for different lengths, including a prefix', () => {
    expect(timingSafeEqual(b(1, 2), b(1, 2, 0))).toBe(false)
    expect(timingSafeEqual(b(), b(0))).toBe(false)
    expect(timingSafeEqual(b(), b())).toBe(true)
  })
})

describe('password hash', () => {
  it('verifies the .dev.vars.example fixture', async () => {
    expect(await verifyPassword('soda-local-dev', DEV_HASH)).toBe(true)
    expect(await verifyPassword('soda-local-dev ', DEV_HASH)).toBe(false)
    expect(await verifyPassword('', DEV_HASH)).toBe(false)
  })

  it('round-trips hashPassword → verifyPassword', async () => {
    const stored = JSON.stringify(await hashPassword('correct horse battery', { iter: 1000 }))
    expect(await verifyPassword('correct horse battery', stored)).toBe(true)
    expect(await verifyPassword('correct horse batterY', stored)).toBe(false)
  })

  it('uses PBKDF2-SHA256 with 100 000 rounds and a 16-byte salt by default', async () => {
    const h = await hashPassword('x')
    expect(h.alg).toBe('PBKDF2-SHA256')
    expect(h.iter).toBe(100_000)
    expect(atob(h.salt)).toHaveLength(16)
    expect(atob(h.hash)).toHaveLength(32)
  })

  it('rejects malformed or unsafe secrets', () => {
    const good = JSON.parse(DEV_HASH)
    expect(() => parsePasswordHash(undefined)).toThrow()
    expect(() => parsePasswordHash('not json')).toThrow()
    expect(() => parsePasswordHash(JSON.stringify({ ...good, alg: 'SHA1' }))).toThrow(/alg/)
    expect(() => parsePasswordHash(JSON.stringify({ ...good, iter: 100_001 }))).toThrow(/iter/)
    expect(() => parsePasswordHash(JSON.stringify({ ...good, iter: 0 }))).toThrow(/iter/)
    expect(() => parsePasswordHash(JSON.stringify({ ...good, salt: btoa('short') }))).toThrow(/salt/)
    expect(() => parsePasswordHash(JSON.stringify({ ...good, hash: 42 }))).toThrow()
    expect(parsePasswordHash(DEV_HASH).iter).toBe(100_000)
  })

  it('verifyPassword throws (not false) on a broken secret, so the Worker can answer 500', async () => {
    await expect(verifyPassword('x', '{}')).rejects.toThrow()
  })
})

describe('session cookie', () => {
  it('signs and verifies a 30-day session', async () => {
    const token = await signSession(SECRET, NOW)
    const payload = await verifySession(token, SECRET, NOW + 1000)
    expect(payload).toEqual({ iat: NOW / 1000, exp: NOW / 1000 + SESSION_TTL_SECONDS })
    expect(token).toMatch(/^[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+$/)
  })

  it('expires after 30 days', async () => {
    const token = await signSession(SECRET, NOW)
    const day = 86_400_000
    expect(await verifySession(token, SECRET, NOW + 30 * day - 1000)).not.toBeNull()
    expect(await verifySession(token, SECRET, NOW + 30 * day)).toBeNull()
  })

  it('rejects a tampered payload', async () => {
    const token = await signSession(SECRET, NOW)
    const [, sig] = token.split('.')
    const forged = bytesToBase64Url(new TextEncoder().encode(JSON.stringify({ iat: NOW / 1000, exp: NOW / 1000 + 10 * SESSION_TTL_SECONDS })))
    expect(await verifySession(`${forged}.${sig}`, SECRET, NOW)).toBeNull()
  })

  it('rejects a tampered signature', async () => {
    const token = await signSession(SECRET, NOW)
    const [body, sig] = token.split('.')
    const bytes = base64UrlToBytes(sig)
    bytes[0] ^= 1
    expect(await verifySession(`${body}.${bytesToBase64Url(bytes)}`, SECRET, NOW)).toBeNull()
    expect(await verifySession(`${body}.${sig.slice(0, -2)}`, SECRET, NOW)).toBeNull()
  })

  it('rejects a token signed with another secret (secret rotation logs everyone out)', async () => {
    const token = await signSession(SECRET, NOW)
    expect(await verifySession(token, SECRET + 'x', NOW)).toBeNull()
  })

  it('rejects garbage', async () => {
    for (const t of [undefined, '', 'a', 'a.b.c', '!!.??', '.']) {
      expect(await verifySession(t, SECRET, NOW)).toBeNull()
    }
  })

  it('rejects a validly signed payload with a future iat', async () => {
    const token = await signSession(SECRET, NOW + 3_600_000)
    expect(await verifySession(token, SECRET, NOW)).toBeNull()
  })

  it('refuses a short SESSION_SECRET', async () => {
    await expect(signSession('short', NOW)).rejects.toThrow(/SESSION_SECRET/)
  })

  it('builds hardened cookie headers', () => {
    expect(sessionCookie('tok')).toBe(
      'soda_session=tok; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=2592000',
    )
    expect(clearSessionCookie()).toContain('Max-Age=0')
    expect(clearSessionCookie()).toContain('soda_session=;')
  })

  it('reads a cookie by name', () => {
    expect(readCookie('a=1; soda_session=xyz.abc; b=2', 'soda_session')).toBe('xyz.abc')
    expect(readCookie('soda_session_old=1', 'soda_session')).toBeUndefined()
    expect(readCookie(null, 'soda_session')).toBeUndefined()
  })
})
