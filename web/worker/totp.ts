// RFC 6238 TOTP (HMAC-SHA-1, 30 s steps, 6 digits) with RFC 4226 dynamic truncation.
// WebCrypto only, so it runs in Workers and in Node 22.

import { timingSafeEqual } from './auth'

export const TOTP_STEP_SECONDS = 30
export const TOTP_DIGITS = 6
/** Steps accepted on each side of "now" (clock skew). */
export const TOTP_WINDOW = 1

const B32 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'

/** RFC 4648 base32. Case-insensitive; spaces, dashes and `=` padding are ignored. Throws on other characters. */
export function base32Decode(input: string): Uint8Array {
  const s = input.toUpperCase().replace(/[\s=-]/g, '')
  const out: number[] = []
  let bits = 0
  let value = 0
  for (const ch of s) {
    const v = B32.indexOf(ch)
    if (v === -1) throw new Error('invalid base32')
    value = (value << 5) | v
    bits += 5
    if (bits >= 8) {
      bits -= 8
      out.push((value >>> bits) & 0xff)
    }
  }
  return new Uint8Array(out)
}

export function base32Encode(bytes: Uint8Array): string {
  let out = ''
  let bits = 0
  let value = 0
  for (const b of bytes) {
    value = (value << 8) | b
    bits += 8
    while (bits >= 5) {
      bits -= 5
      out += B32[(value >>> bits) & 31]
    }
  }
  if (bits > 0) out += B32[(value << (5 - bits)) & 31]
  return out
}

/** RFC 4226 HOTP value for `counter`, left-padded to `digits`. */
export async function hotp(key: Uint8Array, counter: number, digits = TOTP_DIGITS): Promise<string> {
  const msg = new Uint8Array(8)
  const view = new DataView(msg.buffer)
  view.setUint32(0, Math.floor(counter / 2 ** 32))
  view.setUint32(4, counter >>> 0)
  const k = await crypto.subtle.importKey('raw', key as BufferSource, { name: 'HMAC', hash: 'SHA-1' }, false, ['sign'])
  const mac = new Uint8Array(await crypto.subtle.sign('HMAC', k, msg))
  const offset = mac[mac.length - 1] & 0x0f
  const bin =
    ((mac[offset] & 0x7f) << 24) | (mac[offset + 1] << 16) | (mac[offset + 2] << 8) | mac[offset + 3]
  return String(bin % 10 ** digits).padStart(digits, '0')
}

export function totpStep(nowMs: number, stepSeconds = TOTP_STEP_SECONDS): number {
  return Math.floor(nowMs / 1000 / stepSeconds)
}

/**
 * Checks `code` against steps now-window … now+window. Returns the matching step
 * (for replay protection: the caller refuses a step at or below the last one used), or null.
 * Every candidate is computed and compared, so timing does not reveal which step matched.
 */
export async function verifyTotp(
  secretBase32: string,
  code: string,
  nowMs: number,
  { window = TOTP_WINDOW, digits = TOTP_DIGITS, stepSeconds = TOTP_STEP_SECONDS } = {},
): Promise<number | null> {
  if (!new RegExp(`^\\d{${digits}}$`).test(code)) return null
  const key = base32Decode(secretBase32)
  if (key.length < 10) throw new Error('TOTP secret is too short')
  const now = totpStep(nowMs, stepSeconds)
  const enc = new TextEncoder()
  let matched: number | null = null
  for (let d = -window; d <= window; d++) {
    const candidate = await hotp(key, now + d, digits)
    if (timingSafeEqual(enc.encode(candidate), enc.encode(code)) && matched === null) matched = now + d
  }
  return matched
}
