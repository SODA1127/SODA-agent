// `soda_stepup` cookie: proof of a fresh TOTP code, 15 minutes, bound to the session cookie.
// Signed with a key derived from SESSION_SECRET for this purpose only, so a session token
// can never pass as a step-up token (or the other way round).

import { base64UrlToBytes, bytesToBase64Url } from './auth'

export const STEPUP_COOKIE = 'soda_stepup'
export const STEPUP_TTL_SECONDS = 15 * 60
const DERIVATION_LABEL = 'soda-console/stepup/v1'

export interface StepUpPayload {
  iat: number
  exp: number
  /** First 128 bits of SHA-256(session token), base64url. */
  sid: string
}

const enc = new TextEncoder()

/** HMAC-SHA256(SESSION_SECRET, label) → the step-up signing key. */
async function stepUpKey(secret: string): Promise<CryptoKey> {
  if (!secret || secret.length < 32) throw new Error('SESSION_SECRET must be at least 32 characters')
  const master = await crypto.subtle.importKey('raw', enc.encode(secret), { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
  const derived = await crypto.subtle.sign('HMAC', master, enc.encode(DERIVATION_LABEL))
  return crypto.subtle.importKey('raw', derived, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign', 'verify'])
}

export async function sessionBinding(sessionToken: string): Promise<string> {
  const h = new Uint8Array(await crypto.subtle.digest('SHA-256', enc.encode(sessionToken)))
  return bytesToBase64Url(h.slice(0, 16))
}

export async function signStepUp(secret: string, sessionToken: string, nowMs: number, ttl = STEPUP_TTL_SECONDS): Promise<string> {
  const iat = Math.floor(nowMs / 1000)
  const payload: StepUpPayload = { iat, exp: iat + ttl, sid: await sessionBinding(sessionToken) }
  const body = bytesToBase64Url(enc.encode(JSON.stringify(payload)))
  const sig = await crypto.subtle.sign('HMAC', await stepUpKey(secret), enc.encode(body))
  return `${body}.${bytesToBase64Url(new Uint8Array(sig))}`
}

/** The payload when the signature is valid, it has not expired, and it belongs to this session. */
export async function verifyStepUp(
  token: string | undefined,
  secret: string,
  sessionToken: string | undefined,
  nowMs: number,
): Promise<StepUpPayload | null> {
  if (!token || !sessionToken) return null
  const parts = token.split('.')
  if (parts.length !== 2) return null
  const [body, sig] = parts
  let sigBytes: Uint8Array
  let payload: StepUpPayload
  try {
    sigBytes = base64UrlToBytes(sig)
    if (!(await crypto.subtle.verify('HMAC', await stepUpKey(secret), sigBytes as BufferSource, enc.encode(body)))) return null
    payload = JSON.parse(new TextDecoder().decode(base64UrlToBytes(body))) as StepUpPayload
  } catch {
    return null
  }
  if (!Number.isInteger(payload.exp) || !Number.isInteger(payload.iat) || typeof payload.sid !== 'string') return null
  const now = Math.floor(nowMs / 1000)
  if (payload.exp <= now || payload.iat > now + 60 || payload.exp - payload.iat > STEPUP_TTL_SECONDS) return null
  if (payload.sid !== (await sessionBinding(sessionToken))) return null
  return payload
}

export function stepUpCookie(token: string, maxAge = STEPUP_TTL_SECONDS): string {
  return `${STEPUP_COOKIE}=${token}; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=${maxAge}`
}

export function clearStepUpCookie(): string {
  return `${STEPUP_COOKIE}=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0`
}
