// Pure auth helpers for the console Worker. WebCrypto only, so they run in Workers and in Node 22.

export const SESSION_COOKIE = 'soda_session'
export const SESSION_TTL_SECONDS = 30 * 24 * 60 * 60
export const PBKDF2_ALG = 'PBKDF2-SHA256'
/** Workers caps PBKDF2 at 100 000 iterations. */
export const PBKDF2_MAX_ITER = 100_000

export interface PasswordHash {
  alg: typeof PBKDF2_ALG
  iter: number
  /** base64 */
  salt: string
  /** base64 */
  hash: string
}

export interface SessionPayload {
  iat: number
  exp: number
}

const enc = new TextEncoder()

// ---- encoding -------------------------------------------------------------

export function bytesToBase64(bytes: Uint8Array): string {
  let s = ''
  for (const b of bytes) s += String.fromCharCode(b)
  return btoa(s)
}

export function base64ToBytes(b64: string): Uint8Array {
  const s = atob(b64)
  const out = new Uint8Array(s.length)
  for (let i = 0; i < s.length; i++) out[i] = s.charCodeAt(i)
  return out
}

export function bytesToBase64Url(bytes: Uint8Array): string {
  return bytesToBase64(bytes).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '')
}

export function base64UrlToBytes(s: string): Uint8Array {
  if (!/^[A-Za-z0-9_-]*$/.test(s)) throw new Error('invalid base64url')
  const b64 = s.replace(/-/g, '+').replace(/_/g, '/')
  return base64ToBytes(b64 + '='.repeat((4 - (b64.length % 4)) % 4))
}

/** Compares in time that depends only on the longer length, not on where bytes differ. */
export function timingSafeEqual(a: Uint8Array, b: Uint8Array): boolean {
  const len = Math.max(a.length, b.length)
  let diff = a.length ^ b.length
  for (let i = 0; i < len; i++) diff |= (a[i] ?? 0) ^ (b[i] ?? 0)
  return diff === 0
}

// ---- password -------------------------------------------------------------

/** Parses the `CONSOLE_PASSWORD_HASH` secret. Throws on anything unexpected. */
export function parsePasswordHash(json: string | undefined): PasswordHash & { saltBytes: Uint8Array; hashBytes: Uint8Array } {
  if (!json) throw new Error('CONSOLE_PASSWORD_HASH is not set')
  const v = JSON.parse(json) as Partial<PasswordHash>
  if (v.alg !== PBKDF2_ALG) throw new Error(`unsupported alg: ${String(v.alg)}`)
  if (!Number.isInteger(v.iter) || v.iter! < 1 || v.iter! > PBKDF2_MAX_ITER) throw new Error('iter out of range')
  if (typeof v.salt !== 'string' || typeof v.hash !== 'string') throw new Error('salt and hash must be base64 strings')
  const saltBytes = base64ToBytes(v.salt)
  const hashBytes = base64ToBytes(v.hash)
  if (saltBytes.length < 16) throw new Error('salt must be at least 16 bytes')
  if (hashBytes.length < 16 || hashBytes.length > 64) throw new Error('hash must be 16..64 bytes')
  return { alg: v.alg, iter: v.iter!, salt: v.salt, hash: v.hash, saltBytes, hashBytes }
}

export async function pbkdf2(password: string, salt: Uint8Array, iter: number, lengthBytes: number): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey('raw', enc.encode(password), 'PBKDF2', false, ['deriveBits'])
  const bits = await crypto.subtle.deriveBits(
    { name: 'PBKDF2', hash: 'SHA-256', salt: salt as BufferSource, iterations: iter },
    key,
    lengthBytes * 8,
  )
  return new Uint8Array(bits)
}

/** Builds the JSON stored in `CONSOLE_PASSWORD_HASH`. */
export async function hashPassword(
  password: string,
  opts: { iter?: number; salt?: Uint8Array } = {},
): Promise<PasswordHash> {
  const iter = opts.iter ?? PBKDF2_MAX_ITER
  const salt = opts.salt ?? crypto.getRandomValues(new Uint8Array(16))
  const hash = await pbkdf2(password, salt, iter, 32)
  return { alg: PBKDF2_ALG, iter, salt: bytesToBase64(salt), hash: bytesToBase64(hash) }
}

/** Constant-time check of `password` against the stored secret JSON. */
export async function verifyPassword(password: string, storedJson: string): Promise<boolean> {
  const stored = parsePasswordHash(storedJson)
  const derived = await pbkdf2(password, stored.saltBytes, stored.iter, stored.hashBytes.length)
  return timingSafeEqual(derived, stored.hashBytes)
}

// ---- session cookie -------------------------------------------------------

async function hmacKey(secret: string): Promise<CryptoKey> {
  if (!secret || secret.length < 32) throw new Error('SESSION_SECRET must be at least 32 characters')
  return crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify'])
}

/** `base64url(JSON{iat, exp}).base64url(HMAC-SHA256)` */
export async function signSession(secret: string, nowMs: number, ttlSeconds = SESSION_TTL_SECONDS): Promise<string> {
  const iat = Math.floor(nowMs / 1000)
  const payload: SessionPayload = { iat, exp: iat + ttlSeconds }
  const body = bytesToBase64Url(enc.encode(JSON.stringify(payload)))
  const sig = await crypto.subtle.sign('HMAC', await hmacKey(secret), enc.encode(body))
  return `${body}.${bytesToBase64Url(new Uint8Array(sig))}`
}

/** Returns the payload when the signature is valid and the session has not expired. */
export async function verifySession(token: string | undefined, secret: string, nowMs: number): Promise<SessionPayload | null> {
  if (!token) return null
  const parts = token.split('.')
  if (parts.length !== 2) return null
  const [body, sig] = parts
  let sigBytes: Uint8Array
  try {
    sigBytes = base64UrlToBytes(sig)
  } catch {
    return null
  }
  // crypto.subtle.verify compares in constant time.
  const ok = await crypto.subtle.verify('HMAC', await hmacKey(secret), sigBytes as BufferSource, enc.encode(body))
  if (!ok) return null
  let payload: SessionPayload
  try {
    payload = JSON.parse(new TextDecoder().decode(base64UrlToBytes(body))) as SessionPayload
  } catch {
    return null
  }
  if (!Number.isInteger(payload.exp) || !Number.isInteger(payload.iat)) return null
  const now = Math.floor(nowMs / 1000)
  if (payload.exp <= now) return null
  if (payload.iat > now + 60) return null // issued in the future: clock skew or forgery
  return payload
}

export function sessionCookie(token: string, maxAge = SESSION_TTL_SECONDS): string {
  return `${SESSION_COOKIE}=${token}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=${maxAge}`
}

export function clearSessionCookie(): string {
  return `${SESSION_COOKIE}=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0`
}

export function readCookie(header: string | null, name: string): string | undefined {
  if (!header) return undefined
  for (const part of header.split(';')) {
    const i = part.indexOf('=')
    if (i === -1) continue
    if (part.slice(0, i).trim() === name) return part.slice(i + 1).trim()
  }
  return undefined
}
