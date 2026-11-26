#!/usr/bin/env node
// Enrol the TOTP step-up for the SODA console.
//
//   node scripts/totp-setup.mjs <qr.png> [--force] [--out ~/.config/soda-console/totp.json]
//
// 1. Makes a random 160-bit secret (base32, RFC 6238 SHA-1 / 30 s / 6 digits).
// 2. Writes {secret, issuer, account, algorithm, digits, period, createdAt} to
//    ~/.config/soda-console/totp.json with mode 600 (the folder 700). An existing file is
//    kept unless --force.
// 3. Prints the otpauth:// URI (issuer SODA, account console) and writes a QR PNG for an
//    authenticator app to the path you give.
// Then give the same secret to the Worker:
//   node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).secret)' \
//     ~/.config/soda-console/totp.json | npx wrangler secret put TOTP_SECRET
// The PNG shows the secret: delete it after scanning.

import { randomBytes } from 'node:crypto'
import { chmodSync, existsSync, mkdirSync, writeFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, resolve } from 'node:path'
import QRCode from 'qrcode'

const ISSUER = 'SODA'
const ACCOUNT = 'console'
const B32 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZ234567'

export function base32(bytes) {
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

export function otpauthUri(secret, issuer = ISSUER, account = ACCOUNT) {
  const label = `${encodeURIComponent(issuer)}:${encodeURIComponent(account)}`
  const q = new URLSearchParams({ secret, issuer, algorithm: 'SHA1', digits: '6', period: '30' })
  return `otpauth://totp/${label}?${q}`
}

function usage(msg) {
  if (msg) console.error(`totp-setup: ${msg}`)
  console.error('usage: node scripts/totp-setup.mjs <qr.png> [--force] [--out <totp.json>]')
  process.exit(2)
}

function parseArgs(argv) {
  const args = { force: false, out: resolve(homedir(), '.config/soda-console/totp.json'), png: undefined }
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i]
    if (a === '--force') args.force = true
    else if (a === '--out') args.out = resolve((argv[++i] ?? usage('--out needs a path')).replace(/^~(?=\/)/, homedir()))
    else if (a === '-h' || a === '--help') usage()
    else if (a.startsWith('-')) usage(`unknown option ${a}`)
    else if (!args.png) args.png = resolve(a.replace(/^~(?=\/)/, homedir()))
    else usage('only one PNG path')
  }
  if (!args.png) usage('give the path for the QR PNG')
  if (!args.png.endsWith('.png')) usage('the QR path must end in .png')
  return args
}

async function main() {
  const { force, out, png } = parseArgs(process.argv.slice(2))
  if (existsSync(out) && !force) {
    console.error(`totp-setup: ${out} already exists. Re-run with --force to replace it (the old codes stop working).`)
    process.exit(1)
  }
  const secret = base32(randomBytes(20))
  const uri = otpauthUri(secret)

  mkdirSync(dirname(out), { recursive: true, mode: 0o700 })
  chmodSync(dirname(out), 0o700)
  const record = { secret, issuer: ISSUER, account: ACCOUNT, algorithm: 'SHA1', digits: 6, period: 30, createdAt: new Date().toISOString() }
  // wx: fail if the file appeared meanwhile, unless --force asked to replace it.
  writeFileSync(out, JSON.stringify(record, null, 2) + '\n', { mode: 0o600, flag: force ? 'w' : 'wx' })
  chmodSync(out, 0o600)

  mkdirSync(dirname(png), { recursive: true })
  await QRCode.toFile(png, uri, { type: 'png', errorCorrectionLevel: 'M', margin: 2, width: 512 })
  chmodSync(png, 0o600)

  console.log(`secret file: ${out} (600)`)
  console.log(`QR code:     ${png} (600; delete it after scanning)`)
  console.log(`otpauth URI: ${uri}`)
  console.log('')
  console.log('Next: give the secret to the Worker (from web/):')
  console.log(`  node -e 'console.log(JSON.parse(require("fs").readFileSync(process.argv[1])).secret)' ${out} | npx wrangler secret put TOTP_SECRET`)
}

if (import.meta.url === `file://${process.argv[1]}`) {
  main().catch((e) => {
    console.error(`totp-setup: ${e instanceof Error ? e.message : e}`)
    process.exit(1)
  })
}
