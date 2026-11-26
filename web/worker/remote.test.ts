// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { signSession } from './auth'
import { sha256Hex } from './cmux/mediaRelay'
import { parseConsoleCommand } from './cmux/protocol'
import { handle, type Env } from './index'
import { sessionBinding, signStepUp, STEPUP_TTL_SECONDS, verifyStepUp } from './stepup'
import { base32Decode, base32Encode, hotp, totpStep, verifyTotp } from './totp'

const SECRET = 'test-secret-test-secret-test-secret-0123'
const NOW = Date.UTC(2026, 10, 26, 12, 0, 0)
const ORIGIN = 'https://soda-console.example.workers.dev'
const SID = '30e0516d-0000-4000-8000-000000000001'
const ASK = 'a1b2c3d4e5f6a1b2c3d4e5f6'
// RFC 6238 appendix B: the SHA-1 seed is the ASCII string "12345678901234567890".
const RFC_SEED = base32Encode(new TextEncoder().encode('12345678901234567890'))

describe('TOTP (RFC 6238 / RFC 4226)', () => {
  it('matches the RFC 6238 SHA-1 test vectors (8 digits)', async () => {
    const key = base32Decode(RFC_SEED)
    const vectors: [number, string][] = [
      [59, '94287082'],
      [1111111109, '07081804'],
      [1111111111, '14050471'],
      [1234567890, '89005924'],
      [2000000000, '69279037'],
      [20000000000, '65353130'],
    ]
    for (const [t, code] of vectors) expect(await hotp(key, totpStep(t * 1000), 8), String(t)).toBe(code)
  })

  it('matches RFC 4226 appendix D HOTP values (6 digits)', async () => {
    const key = new TextEncoder().encode('12345678901234567890')
    const expected = ['755224', '287082', '359152', '969429', '338314', '254676', '287922', '162583', '399871', '520489']
    for (let i = 0; i < expected.length; i++) expect(await hotp(key, i)).toBe(expected[i])
  })

  it('base32 round-trips and ignores case, spaces and padding', () => {
    expect(RFC_SEED).toBe('GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ')
    expect(new TextDecoder().decode(base32Decode('gezd gnbv-gy3t qojq gezd gnbv gy3t qojq=='))).toBe('12345678901234567890')
    expect(() => base32Decode('GEZD1')).toThrow()
  })

  it('accepts ±1 step and returns the matched step', async () => {
    const t = 1111111111 * 1000
    const step = totpStep(t)
    const key = base32Decode(RFC_SEED)
    expect(await verifyTotp(RFC_SEED, (await hotp(key, step)).slice(-6), t)).toBe(step)
    expect(await verifyTotp(RFC_SEED, await hotp(key, step - 1), t)).toBe(step - 1)
    expect(await verifyTotp(RFC_SEED, await hotp(key, step + 1), t)).toBe(step + 1)
    expect(await verifyTotp(RFC_SEED, await hotp(key, step - 2), t)).toBeNull()
    expect(await verifyTotp(RFC_SEED, await hotp(key, step + 2), t)).toBeNull()
    for (const bad of ['', '12345', '1234567', 'abcdef', '12 456']) expect(await verifyTotp(RFC_SEED, bad, t)).toBeNull()
  })
})

describe('step-up token', () => {
  it('lasts 1 hour and belongs to one session', async () => {
    const token = await signStepUp(SECRET, 'session-a', NOW)
    expect(await verifyStepUp(token, SECRET, 'session-a', NOW + 60_000)).toMatchObject({ sid: await sessionBinding('session-a') })
    expect(await verifyStepUp(token, SECRET, 'session-a', NOW + STEPUP_TTL_SECONDS * 1000)).toBeNull() // expired
    expect(await verifyStepUp(token, SECRET, 'session-b', NOW)).toBeNull() // other session
    expect(await verifyStepUp(token, SECRET + 'x', 'session-a', NOW)).toBeNull() // other key
    expect(await verifyStepUp(token.slice(0, -2) + 'AA', SECRET, 'session-a', NOW)).toBeNull()
    expect(await verifyStepUp(undefined, SECRET, 'session-a', NOW)).toBeNull()
  })

  it('uses its own key: a session token is not a step-up token', async () => {
    const session = await signSession(SECRET, NOW)
    expect(await verifyStepUp(session, SECRET, session, NOW)).toBeNull()
  })
})

describe('console command validation', () => {
  it('checks every field', () => {
    expect(parseConsoleCommand('send_message', { sessionId: SID, text: 'hi' })).toEqual({ type: 'send_message', sessionId: SID, text: 'hi' })
    expect(parseConsoleCommand('send_message', { sessionId: SID, text: '가'.repeat(6000) })).toEqual({ error: 'too_large' })
    expect(parseConsoleCommand('send_message', { sessionId: '../x', text: 'hi' })).toEqual({ error: 'bad_session_id' })
    expect(parseConsoleCommand('create_project', { name: 'Bad Name' })).toEqual({ error: 'bad_name' })
    expect(parseConsoleCommand('create_project', { name: 'ok-name', description: '', initPrompt: ' ' })).toEqual({
      type: 'create_project',
      name: 'ok-name',
    })
    expect(parseConsoleCommand('create_session', { projectPath: 'relative', prompt: 'x' })).toEqual({ error: 'bad_path' })
    expect(parseConsoleCommand('create_session', { projectPath: '/a', prompt: 'x', name: 'a\nb' })).toEqual({ error: 'bad_input' })
    expect(parseConsoleCommand('permission_decision', { askId: ASK, allow: 'yes' })).toEqual({ error: 'bad_request' })
  })
})

// ---- HTTP: write endpoints need session + step-up + same origin --------------------------

function fakeLimiter(limit = 5) {
  const counts = new Map<string, number>()
  return {
    limit: vi.fn(async ({ key }: { key: string }) => {
      const n = (counts.get(key) ?? 0) + 1
      counts.set(key, n)
      return { success: n <= limit }
    }),
  }
}

/** Hub stub: records commands, keeps the last TOTP step like RunnerHub.claimTotpStep. */
function fakeHub() {
  const commands: unknown[] = []
  let lastStep = -1
  const stub = {
    fetch: vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const r = input instanceof Request ? input : new Request(String(input), init)
      const path = new URL(r.url).pathname
      if (path === '/command') {
        commands.push(await r.json())
        return Response.json({ ok: true, data: { sessionId: SID } })
      }
      if (path === '/stepup/claim') {
        const { step } = (await r.json()) as { step: number }
        if (step <= lastStep) return Response.json({ ok: false }, { status: 409 })
        lastStep = step
        return Response.json({ ok: true })
      }
      if (path === '/projects') return Response.json({ runnerOnline: true, items: [] })
      return new Response(`hub${path}`)
    }),
  }
  return { commands, stub, idFromName: vi.fn(() => ({})), get: vi.fn(() => stub) }
}

let env: Env & { RUNNER_HUB: ReturnType<typeof fakeHub> }
let session: string

beforeEach(async () => {
  env = {
    ASSETS: { fetch: vi.fn() },
    LOGIN_LIMITER: fakeLimiter(),
    CONSOLE_PASSWORD_HASH: '{}',
    SESSION_SECRET: SECRET,
    RUNNER_HUB: fakeHub(),
    RUNNER_TOKEN: 'r'.repeat(40),
    TOTP_SECRET: RFC_SEED,
  } as unknown as typeof env
  session = await signSession(SECRET, NOW)
})

async function cookies({ stepUpAt = NOW as number | null } = {}) {
  let c = `soda_session=${session}`
  if (stepUpAt !== null) c += `; soda_stepup=${await signStepUp(SECRET, session, stepUpAt)}`
  return c
}

function post(path: string, body: unknown, { cookie = '', origin = ORIGIN as string | null, fetchSite = null as string | null } = {}) {
  const headers = new Headers({ 'content-type': 'application/json', cookie })
  if (origin) headers.set('origin', origin)
  if (fetchSite) headers.set('sec-fetch-site', fetchSite)
  return new Request(ORIGIN + path, { method: 'POST', headers, body: JSON.stringify(body) })
}

const UPLOAD = '0123456789abcdef0123456789abcdef'
const WRITES: [string, unknown][] = [
  ['/api/cmux/sessions', { projectPath: '/Users/me/Documents/git/alpha', prompt: 'hi' }],
  [`/api/cmux/sessions/${SID}/messages`, { text: 'hello' }],
  ['/api/projects', { name: 'beta', description: 'd' }],
  [`/api/cmux/permissions/${ASK}`, { decision: 'allow' }],
  [`/api/cmux/sessions/${SID}/trust`, {}],
  [`/api/cmux/sessions/${SID}/close`, {}],
  [`/api/cmux/sessions/${SID}/attachments`, { uploadId: UPLOAD, name: 'a.png', mime: 'image/png', size: 10, sha256: 'f'.repeat(64) }],
  [`/api/cmux/attachments/${UPLOAD}/chunks`, { index: 0, data: 'iVBORw0KGgo=' }],
  [`/api/cmux/attachments/${UPLOAD}/end`, {}],
  [`/api/cmux/attachments/${UPLOAD}/abort`, {}],
  [`/api/cmux/sessions/${SID}/slash`, { text: '/compact keep the plan ' }],
  [`/api/cmux/sessions/${SID}/screen`, {}],
  [`/api/cmux/sessions/${SID}/key`, { key: 'escape' }],
]

describe('write endpoints', () => {
  it('each one refuses without a step-up (401 stepup_required)', async () => {
    for (const [path, body] of WRITES) {
      const res = await handle(post(path, body, { cookie: await cookies({ stepUpAt: null }) }), env, NOW)
      expect(res.status, path).toBe(401)
      expect(await res.json(), path).toEqual({ error: 'stepup_required' })
    }
    expect(env.RUNNER_HUB.commands).toEqual([])
  })

  it('each one refuses an expired step-up', async () => {
    for (const [path, body] of WRITES) {
      const res = await handle(post(path, body, { cookie: await cookies({ stepUpAt: NOW - STEPUP_TTL_SECONDS * 1000 }) }), env, NOW)
      expect(res.status, path).toBe(401)
    }
  })

  it('each one refuses a step-up of another session', async () => {
    const other = `soda_session=${session}; soda_stepup=${await signStepUp(SECRET, 'another-session-token', NOW)}`
    for (const [path, body] of WRITES) expect((await handle(post(path, body, { cookie: other }), env, NOW)).status, path).toBe(401)
  })

  it('each one refuses cross-site or origin-less requests (403), even with a step-up', async () => {
    const cookie = await cookies()
    for (const [path, body] of WRITES) {
      expect((await handle(post(path, body, { cookie, origin: 'https://evil.example' }), env, NOW)).status, path).toBe(403)
      expect((await handle(post(path, body, { cookie, origin: null }), env, NOW)).status, path).toBe(403)
      expect((await handle(post(path, body, { cookie, origin: null, fetchSite: 'cross-site' }), env, NOW)).status, path).toBe(403)
    }
    expect(env.RUNNER_HUB.commands).toEqual([])
  })

  it('each one needs the session cookie first (401 unauthorized)', async () => {
    const onlyStepUp = `soda_stepup=${await signStepUp(SECRET, session, NOW)}`
    for (const [path, body] of WRITES) {
      const res = await handle(post(path, body, { cookie: onlyStepUp }), env, NOW)
      expect(res.status, path).toBe(401)
      expect(await res.json()).toEqual({ error: 'unauthorized' })
    }
  })

  it('with session + step-up + same origin, forwards a validated command to the hub', async () => {
    const cookie = await cookies()
    for (const [path, body] of WRITES) expect((await handle(post(path, body, { cookie }), env, NOW + 60_000)).status, path).toBe(200)
    // Sec-Fetch-Site alone is enough when a browser leaves Origin out.
    expect((await handle(post(WRITES[1][0], WRITES[1][1], { cookie, origin: null, fetchSite: 'same-origin' }), env, NOW)).status).toBe(200)
    expect(env.RUNNER_HUB.commands.slice(0, 5)).toEqual([
      { type: 'create_session', projectPath: '/Users/me/Documents/git/alpha', prompt: 'hi' },
      { type: 'send_message', sessionId: SID, text: 'hello' },
      { type: 'create_project', name: 'beta', description: 'd' },
      { type: 'permission_decision', askId: ASK, allow: true },
      { type: 'trust_folder', sessionId: SID },
    ])
    expect(env.RUNNER_HUB.commands[5]).toEqual({ type: 'close_session', sessionId: SID })
    expect(env.RUNNER_HUB.commands.slice(6, 10)).toEqual([
      { type: 'attach_begin', uploadId: UPLOAD, sessionId: SID, name: 'a.png', mime: 'image/png', size: 10, sha256: 'f'.repeat(64) },
      { type: 'attach_chunk', uploadId: UPLOAD, index: 0, data: 'iVBORw0KGgo=' },
      { type: 'attach_end', uploadId: UPLOAD },
      { type: 'attach_abort', uploadId: UPLOAD },
    ])
    // Trailing spaces from the menu are dropped.
    expect(env.RUNNER_HUB.commands[10]).toEqual({ type: 'send_slash', sessionId: SID, text: '/compact keep the plan' })
    expect(env.RUNNER_HUB.commands.slice(11, 13)).toEqual([
      { type: 'read_screen', sessionId: SID },
      { type: 'send_key', sessionId: SID, key: 'escape' },
    ])
  })

  it('send_key: only the panel keys', async () => {
    const cookie = await cookies()
    for (const key of ['ctrl+c', 'c-c', 'ESCAPE', 'escape ', 'space', 'a', '', undefined, 7]) {
      const res = await handle(post(`/api/cmux/sessions/${SID}/key`, { key }, { cookie }), env, NOW)
      expect(res.status, String(key)).toBe(400)
      expect(await res.json()).toEqual({ error: 'bad_key' })
    }
    expect(env.RUNNER_HUB.commands).toEqual([])
    for (const key of ['escape', 'left', 'right', 'up', 'down', 'tab', 'enter']) {
      expect((await handle(post(`/api/cmux/sessions/${SID}/key`, { key, sessionId: 'other-1234567' }, { cookie }), env, NOW)).status, key).toBe(200)
    }
    // The session comes from the path, never the body.
    expect(env.RUNNER_HUB.commands.map((c) => (c as { sessionId: string }).sessionId)).toEqual(Array(7).fill(SID))
    expect((await handle(post(`/api/cmux/sessions/${SID}/key`, { key: 'left' }, { cookie: await cookies({ stepUpAt: null }) }), env, NOW)).status).toBe(401)
  })

  it('slash commands: one plain line of at most 2 KiB that starts with /name', async () => {
    const cookie = await cookies()
    const path = `/api/cmux/sessions/${SID}/slash`
    for (const text of ['compact', '/', '/ compact', '/compact\nrm -rf ~', '/compact\r', '/x\ty', '/x \u001b[2J', '/x a\\nb', '/x \u2028', '/-x', 7]) {
      const res = await handle(post(path, { text }, { cookie }), env, NOW)
      expect(res.status, String(text)).toBe(400)
      expect(await res.json()).toEqual({ error: 'bad_input' })
    }
    expect((await handle(post(path, { text: '/x ' + 'a'.repeat(2100) }, { cookie }), env, NOW)).status).toBe(400)
    expect((await handle(post(`/api/cmux/sessions/..%2Fx/slash`, { text: '/x' }, { cookie }), env, NOW)).status).toBe(400)
    expect((await handle(new Request(ORIGIN + path, { headers: { cookie } }), env, NOW)).status).toBe(405)
    expect(env.RUNNER_HUB.commands).toEqual([])
    expect((await handle(post(path, { text: '/superpowers:brainstorming 한글 인자' }, { cookie }), env, NOW)).status).toBe(200)
    expect(parseConsoleCommand('send_slash', { sessionId: SID, text: '/x ' + 'a'.repeat(2100) })).toEqual({ error: 'too_large' })
  })

  it('attachment chunks: up to 512 KiB of base64 passes, bigger or malformed is refused', async () => {
    const cookie = await cookies()
    const full = 'A'.repeat(Math.ceil((512 * 1024) / 3) * 4)
    expect((await handle(post(`/api/cmux/attachments/${UPLOAD}/chunks`, { index: 3, data: full }, { cookie }), env, NOW)).status).toBe(200)
    expect((await handle(post(`/api/cmux/attachments/${UPLOAD}/chunks`, { index: 3, data: full + 'AAAA' }, { cookie }), env, NOW)).status).toBe(400)
    expect((await handle(post(`/api/cmux/attachments/${UPLOAD}/chunks`, { index: 0, data: 'x'.repeat(800_000) }, { cookie }), env, NOW)).status).toBe(413)
    expect((await handle(post(`/api/cmux/attachments/${UPLOAD}/chunks`, { index: 0, data: '<script>' }, { cookie }), env, NOW)).status).toBe(400)
    expect((await handle(post('/api/cmux/attachments/NOT-AN-ID/end', {}, { cookie }), env, NOW)).status).toBe(400)
    const svg = { uploadId: UPLOAD, name: 'x.svg', mime: 'image/svg+xml', size: 10, sha256: 'f'.repeat(64) }
    expect((await handle(post(`/api/cmux/sessions/${SID}/attachments`, svg, { cookie }), env, NOW)).status).toBe(400)
    const huge = { ...svg, mime: 'video/mp4', size: 201 * 1024 * 1024 }
    expect((await handle(post(`/api/cmux/sessions/${SID}/attachments`, huge, { cookie }), env, NOW)).status).toBe(400)
    expect(env.RUNNER_HUB.commands).toHaveLength(1)
  })

  it('rejects bad bodies before the hub', async () => {
    const cookie = await cookies()
    const bad: [string, unknown][] = [
      ['/api/projects', { name: '../etc' }],
      [`/api/cmux/sessions/${SID}/messages`, { text: '' }],
      [`/api/cmux/permissions/${ASK}`, { decision: 'maybe' }],
      ['/api/cmux/permissions/not-an-ask', { decision: 'allow' }],
      ['/api/cmux/sessions/..%2Fx/messages', { text: 'x' }],
    ]
    for (const [path, body] of bad) expect((await handle(post(path, body, { cookie }), env, NOW)).status, path).toBe(400)
    const big = await handle(post(`/api/cmux/sessions/${SID}/messages`, { text: 'x'.repeat(70_000) }, { cookie }), env, NOW)
    expect(big.status).toBe(413)
    expect(env.RUNNER_HUB.commands).toEqual([])
  })

  it('GET /api/cmux/workspaces reads the hub with the session only', async () => {
    const res = await handle(new Request(ORIGIN + '/api/cmux/workspaces', { headers: { cookie: `soda_session=${session}` } }), env, NOW)
    expect(res.status).toBe(200)
    expect(await res.text()).toBe('hub/workspaces')
    expect((await handle(new Request(ORIGIN + '/api/cmux/workspaces'), env, NOW)).status).toBe(401)
  })

  it('GET /api/projects needs only the session', async () => {
    const res = await handle(new Request(ORIGIN + '/api/projects', { headers: { cookie: `soda_session=${session}` } }), env, NOW)
    expect(res.status).toBe(200)
    expect(await res.json()).toEqual({ runnerOnline: true, items: [] })
  })
})

describe('/api/stepup', () => {
  const key = base32Decode(RFC_SEED)
  const codeAt = async (ms: number) => hotp(key, totpStep(ms))

  it('a valid code sets a hardened 1-hour cookie bound to the session', async () => {
    const res = await handle(post('/api/stepup', { code: await codeAt(NOW) }, { cookie: `soda_session=${session}` }), env, NOW)
    expect(res.status).toBe(200)
    const set = res.headers.get('set-cookie')!
    expect(set).toMatch(/^soda_stepup=[\w-]+\.[\w-]+; HttpOnly; Secure; SameSite=Strict; Path=\/; Max-Age=3600$/)
    const token = /^soda_stepup=([^;]+)/.exec(set)![1]
    expect(await verifyStepUp(token, SECRET, session, NOW)).not.toBeNull()
    const state = await handle(new Request(ORIGIN + '/api/stepup', { headers: { cookie: `soda_session=${session}; soda_stepup=${token}` } }), env, NOW + 1000)
    expect(await state.json()).toEqual({ configured: true, active: true, expiresAt: new Date(NOW + 3_600_000).toISOString() })
  })

  it('refuses a replayed code (same time step), and older steps', async () => {
    const cookie = `soda_session=${session}`
    const code = await codeAt(NOW)
    expect((await handle(post('/api/stepup', { code }, { cookie }), env, NOW)).status).toBe(200)
    const again = await handle(post('/api/stepup', { code }, { cookie }), env, NOW + 5_000)
    expect(again.status).toBe(401)
    expect(await again.json()).toEqual({ error: 'code_reused' })
    const older = await handle(post('/api/stepup', { code: await codeAt(NOW - 30_000) }, { cookie }), env, NOW + 5_000)
    expect(await older.json()).toEqual({ error: 'code_reused' })
    // The next step works.
    expect((await handle(post('/api/stepup', { code: await codeAt(NOW + 30_000) }, { cookie }), env, NOW + 30_000)).status).toBe(200)
  })

  it('a wrong code is 401 and the rate limit stops guessing (429 on the 6th try)', async () => {
    const cookie = `soda_session=${session}`
    const statuses = []
    for (let i = 0; i < 6; i++) statuses.push((await handle(post('/api/stepup', { code: '000000' }, { cookie }), env, NOW)).status)
    expect(statuses).toEqual([401, 401, 401, 401, 401, 429])
    // Even the right code is refused while limited.
    expect((await handle(post('/api/stepup', { code: await codeAt(NOW) }, { cookie }), env, NOW)).status).toBe(429)
    expect(env.LOGIN_LIMITER.limit).toHaveBeenLastCalledWith({ key: 'stepup:unknown' })
  })

  it('lock clears the cookie; signed-out and cross-site requests are refused', async () => {
    const lock = await handle(post('/api/stepup', { lock: true }, { cookie: await cookies() }), env, NOW)
    expect(lock.headers.get('set-cookie')).toBe('soda_stepup=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0')
    expect((await handle(post('/api/stepup', { code: '123456' }), env, NOW)).status).toBe(401)
    expect((await handle(post('/api/stepup', { code: '123456' }, { cookie: `soda_session=${session}`, origin: 'https://evil.example' }), env, NOW)).status).toBe(403)
  })

  it('reports not configured without TOTP_SECRET', async () => {
    delete env.TOTP_SECRET
    const state = await handle(new Request(ORIGIN + '/api/stepup', { headers: { cookie: `soda_session=${session}` } }), env, NOW)
    expect(await state.json()).toEqual({ configured: false, active: false, expiresAt: null })
    expect((await handle(post('/api/stepup', { code: '123456' }, { cookie: `soda_session=${session}` }), env, NOW)).status).toBe(503)
  })

  it('logout also clears the step-up cookie', async () => {
    const res = await handle(post('/api/logout', {}, { cookie: await cookies() }), env, NOW)
    expect(res.headers.getSetCookie()).toEqual([
      'soda_session=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0',
      'soda_stepup=; HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=0',
    ])
  })
})

describe('download route (Claude → console files)', () => {
  const path = `/api/cmux/sessions/${SID}/downloads`
  const REF = 'p:0123456789abcdef'

  it('needs the step-up, same origin and a valid ref; then asks the hub for a ticket', async () => {
    const noStep = await handle(post(path, { ref: REF }, { cookie: await cookies({ stepUpAt: null }) }), env, NOW)
    expect(noStep.status).toBe(401)
    expect(await noStep.json()).toEqual({ error: 'stepup_required' })
    const cookie = await cookies()
    expect((await handle(post(path, { ref: REF }, { cookie, origin: 'https://evil.example' }), env, NOW)).status).toBe(403)
    expect((await handle(post(path, { ref: '/Users/me/.env' }, { cookie }), env, NOW)).status).toBe(400)
    expect((await handle(post('/api/cmux/sessions/..%2Fx/downloads', { ref: REF }, { cookie }), env, NOW)).status).toBe(400)
    expect(env.RUNNER_HUB.stub.fetch).not.toHaveBeenCalled()
    const ok = await handle(post(path, { ref: REF }, { cookie }), env, NOW)
    expect(ok.status).toBe(200)
    const [input, init] = env.RUNNER_HUB.stub.fetch.mock.calls[0] as [string, RequestInit]
    expect(String(input)).toBe('https://hub/download_grant')
    const sent = JSON.parse(String(init.body)) as Record<string, unknown>
    expect(sent).toMatchObject({ sessionId: SID, ref: REF, stepUpExp: NOW + STEPUP_TTL_SECONDS * 1000 })
    // Bound to this login and this step-up, by hash only: no cookie leaves the worker.
    expect(sent.console).toMatch(/^[a-f0-9]{64}$/)
    expect(sent.stepUp).toMatch(/^[a-f0-9]{64}$/)
    expect(String(init.body)).not.toContain(session)
  })
})

describe('download route refuses subagent chat ids', () => {
  it('400 for <sid>.agent.<id>', async () => {
    const res = await handle(post(`/api/cmux/sessions/${SID}.agent.a1b2c3d4e5f6a7b8/downloads`, { ref: 'p:0123456789abcdef' }, { cookie: await cookies() }), env, NOW)
    expect(res.status).toBe(400)
    expect(env.RUNNER_HUB.stub.fetch).not.toHaveBeenCalled()
  })
})

describe('step-up record for download tickets (re-review N5)', () => {
  const key = base32Decode(RFC_SEED)
  const hubCalls = (path: string) =>
    env.RUNNER_HUB.stub.fetch.mock.calls
      .map(([input, init]) => [String(input instanceof Request ? input.url : input), init] as [string, RequestInit | undefined])
      .filter(([u]) => u === `https://hub${path}`)
      .map(([, init]) => JSON.parse(String(init?.body)) as Record<string, unknown>)

  it('a verified step-up records the login and the cookie hash; lock and logout clear it', async () => {
    const res = await handle(post('/api/stepup', { code: await hotp(key, totpStep(NOW)) }, { cookie: `soda_session=${session}` }), env, NOW)
    expect(res.status).toBe(200)
    const token = /^soda_stepup=([^;]+)/.exec(res.headers.get('set-cookie')!)![1]
    const [rec] = hubCalls('/stepup/current')
    expect(rec).toEqual({ console: await sha256Hex(session), stepUp: await sha256Hex(token), exp: NOW + STEPUP_TTL_SECONDS * 1000 })
    await handle(post('/api/stepup', { lock: true }, { cookie: `soda_session=${session}; soda_stepup=${token}` }), env, NOW)
    expect(hubCalls('/stepup/current').at(-1)).toEqual({ console: await sha256Hex(session), clear: true })
    await handle(post('/api/logout', {}, { cookie: `soda_session=${session}; soda_stepup=${token}` }), env, NOW)
    expect(hubCalls('/stepup/current')).toHaveLength(3)
    expect(hubCalls('/stepup/current').at(-1)).toEqual({ console: await sha256Hex(session), clear: true })
  })
})
