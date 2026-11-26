#!/usr/bin/env node
// Prints the CONSOLE_PASSWORD_HASH JSON for a password: PBKDF2-SHA256, 100 000 rounds, 16-byte salt.
// Usage:
//   npm run hash-password                 # prompts (input hidden)
//   npm run hash-password -- --out ~/.config/soda-console/password.json
// The password itself is never written anywhere.
import { mkdirSync, writeFileSync, chmodSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { homedir } from 'node:os'

const ITER = 100_000

async function readHidden(prompt) {
  const { stdin, stderr } = process
  if (!stdin.isTTY) {
    let data = ''
    for await (const chunk of stdin) data += chunk
    return data.replace(/\r?\n$/, '')
  }
  stderr.write(prompt)
  stdin.setRawMode(true)
  stdin.resume()
  stdin.setEncoding('utf8')
  return new Promise((done, fail) => {
    let value = ''
    stdin.on('data', (ch) => {
      if (ch === '\u0003') {
        stdin.setRawMode(false)
        fail(new Error('cancelled'))
      } else if (ch === '\r' || ch === '\n' || ch === '\u0004') {
        stdin.setRawMode(false)
        stdin.pause()
        stderr.write('\n')
        done(value)
      } else if (ch === '\u007f') {
        value = value.slice(0, -1)
      } else {
        value += ch
      }
    })
  })
}

const b64 = (bytes) => Buffer.from(bytes).toString('base64')

async function main() {
  const outIdx = process.argv.indexOf('--out')
  const out = outIdx !== -1 ? process.argv[outIdx + 1]?.replace(/^~(?=$|\/)/, homedir()) : undefined
  const password = await readHidden('Console password: ')
  if (password.length < 12) throw new Error('use at least 12 characters')
  const salt = crypto.getRandomValues(new Uint8Array(16))
  const key = await crypto.subtle.importKey('raw', new TextEncoder().encode(password), 'PBKDF2', false, ['deriveBits'])
  const bits = await crypto.subtle.deriveBits({ name: 'PBKDF2', hash: 'SHA-256', salt, iterations: ITER }, key, 256)
  const json = JSON.stringify({ alg: 'PBKDF2-SHA256', iter: ITER, salt: b64(salt), hash: b64(new Uint8Array(bits)) })
  if (out) {
    const path = resolve(out)
    mkdirSync(dirname(path), { recursive: true, mode: 0o700 })
    writeFileSync(path, json + '\n', { mode: 0o600 })
    chmodSync(path, 0o600)
    process.stderr.write(`wrote ${path} (600)\n`)
  } else {
    process.stdout.write(json + '\n')
  }
}

main().catch((e) => {
  process.stderr.write(`error: ${e.message}\n`)
  process.exit(1)
})
