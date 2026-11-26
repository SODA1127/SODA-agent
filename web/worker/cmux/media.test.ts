// @vitest-environment node
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HUB_PER_MINUTE, MEDIA_IDLE_MS, MEDIA_MAX_ACTIVE, MEDIA_PER_MINUTE } from './mediaRelay'
import { ATTACH_CHUNK_B64_CHARS, MAX_FRAME_BYTES, parseMediaRequest, parseRunnerMessage } from './protocol'
import { RunnerHub, type HubState } from './RunnerHub'

const SID = '30e0516d-0000-4000-8000-000000000001'
const SID2 = '30e0516d-0000-4000-8000-000000000002'

class FakeSocket {
  sent: string[] = []
  readyState = 1
  att: unknown = null
  serializeAttachment(v: unknown) {
    this.att = structuredClone(v)
  }
  deserializeAttachment() {
    return structuredClone(this.att)
  }
  send(s: string) {
    if (this.readyState !== 1) throw new Error('closed')
    this.sent.push(s)
  }
  close() {
    this.readyState = 3
  }
  messages() {
    return this.sent.map((s) => JSON.parse(s) as Record<string, unknown>)
  }
}

function fakeState() {
  const sockets = new Map<FakeSocket, string[]>()
  const storage = new Map<string, unknown>()
  return {
    stored: storage,
    storage: {
      get: vi.fn(async (k: string) => storage.get(k)),
      put: vi.fn(async (k: string, v: unknown) => void storage.set(k, v)),
      delete: vi.fn(async (k: string) => storage.delete(k)),
      list: vi.fn(async ({ prefix = '' }: { prefix?: string } = {}) => new Map([...storage].filter(([k]) => k.startsWith(prefix)))),
    },
    acceptWebSocket: (ws: FakeSocket, tags: string[]) => void sockets.set(ws, tags),
    getWebSockets: (tag?: string) =>
      [...sockets.entries()].filter(([w, t]) => w.readyState === 1 && (!tag || t.includes(tag))).map(([w]) => w),
    getTags: (ws: FakeSocket) => sockets.get(ws) ?? [],
    setWebSocketAutoResponse: vi.fn(),
    getWebSocketAutoResponseTimestamp: () => null,
  }
}

const asWs = (s: FakeSocket) => s as unknown as WebSocket
const b64 = (n: number) => 'A'.repeat(n)

describe('media protocol', () => {
  it('validates runner media frames', () => {
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_begin', reqId: 'abcdef123456', ref: '3:0', mime: 'image/png', size: 10 }))).toEqual({
      type: 'media_begin', reqId: 'abcdef123456', ref: '3:0', mime: 'image/png', size: 10,
    })
    // Any well-formed type parses (downloads); the relay holds previews to image/video.
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_begin', reqId: 'abcdef123456', ref: '3:0', mime: 'image/svg+xml', size: 10 }))).toMatchObject({ mime: 'image/svg+xml' })
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_begin', reqId: 'abcdef123456', ref: '3:0', mime: 'text/html; x=<b>', size: 10 }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_begin', reqId: 'abcdef123456', ref: '/etc/x', mime: 'image/png', size: 10 }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_begin', reqId: 'abcdef123456', ref: '3:0', mime: 'video/mp4', size: 101 * 2 ** 20 }))).toBeNull()
    const full = b64(ATTACH_CHUNK_B64_CHARS)
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_chunk', reqId: 'abcdef123456', index: 0, data: full }))).toMatchObject({ index: 0 })
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_chunk', reqId: 'abcdef123456', index: 0, data: full + 'AAAA' }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_chunk', reqId: 'abcdef123456', index: 0, data: '<svg>' }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_end', reqId: 'abcdef123456', sha256: 'f'.repeat(64) }))).toBeTruthy()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_end', reqId: 'abcdef123456', sha256: 'nope' }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'media_error', reqId: 'abcdef123456', reason: '<b>' }))).toMatchObject({ reason: 'runner_error' })
  })

  it('validates console media requests', () => {
    expect(parseMediaRequest(JSON.stringify({ type: 'fetch_media', reqId: 'c1234567', sessionId: SID, ref: 'p:0123456789abcdef', variant: 'poster' }))).toEqual({
      type: 'fetch_media', reqId: 'c1234567', sessionId: SID, ref: 'p:0123456789abcdef', variant: 'poster',
    })
    expect(parseMediaRequest(JSON.stringify({ type: 'fetch_media', reqId: 'c1234567', sessionId: SID, ref: '~/.ssh/id_rsa' }))).toBeNull()
    expect(parseMediaRequest(JSON.stringify({ type: 'fetch_media', reqId: 'c1234567', sessionId: SID, ref: '1:0', variant: 'raw' }))).toBeNull()
    expect(parseMediaRequest(JSON.stringify({ type: 'media_ack', reqId: 'c1234567', index: 2 }))).toEqual({ type: 'media_ack', reqId: 'c1234567', index: 2 })
    expect(parseMediaRequest('{"type":"ping"}')).toBeNull()
    expect(parseMediaRequest('x'.repeat(5000))).toBeNull()
  })

  it('keeps media events and drops malformed ones', () => {
    const t = (e: Record<string, unknown>) =>
      parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: SID, cursor: 1, events: [{ seq: 1, sub: 0, ...e }] })) as { events: unknown[] }
    expect(t({ kind: 'media', ref: '1:0', mime: 'image/png', source: 'inline', role: 'assistant', toolId: 'toolu_1' }).events).toEqual([
      { seq: 1, sub: 0, kind: 'media', ref: '1:0', mime: 'image/png', source: 'inline', role: 'assistant', toolId: 'toolu_1' },
    ])
    expect(t({ kind: 'media', ref: '1:0', mime: 'text/html', source: 'inline', role: 'assistant' }).events).toEqual([])
    expect(t({ kind: 'media', ref: 'p:zz', mime: 'image/png', source: 'file', role: 'assistant' }).events).toEqual([])
    expect(t({ kind: 'media', ref: '1:0', mime: 'image/png', source: 'inline', role: 'assistant', data: 'iVBOR' }).events[0]).not.toHaveProperty('data')
  })
})

describe('RunnerHub media relay', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  let now: number

  beforeEach(() => {
    state = fakeState()
    now = 1_000_000
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })
  afterEach(() => vi.useRealTimers())

  async function connectRunner() {
    const runner = new FakeSocket()
    await hub.acceptRunner(asWs(runner))
    await hub.webSocketMessage(asWs(runner), '{"type":"hello","version":"0.1.0"}')
    return runner
  }
  function view(sessionId = SID) {
    const ws = new FakeSocket()
    hub.acceptConsole(asWs(ws), sessionId, 0)
    return ws
  }
  const fetchMsg = (reqId: string, ref = '3:0', sessionId = SID) => JSON.stringify({ type: 'fetch_media', reqId, sessionId, ref })
  const fromRunner = (runner: FakeSocket, msg: Record<string, unknown>) => hub.webSocketMessage(asWs(runner), JSON.stringify(msg))
  const lastToRunner = (runner: FakeSocket) => runner.messages().at(-1) as Record<string, unknown>

  it('forwards a fetch to the runner and every frame back to the asking console only, storing nothing', async () => {
    const runner = await connectRunner()
    const a = view()
    const b = view()
    const putsBefore = state.storage.put.mock.calls.length
    await hub.webSocketMessage(asWs(a), fetchMsg('console-1'))
    const asked = lastToRunner(runner)
    expect(asked).toMatchObject({ type: 'fetch_media', sessionId: SID, ref: '3:0' })
    expect(asked.reqId).not.toBe('console-1') // the hub's own id
    const hubReq = asked.reqId as string
    const data = b64(ATTACH_CHUNK_B64_CHARS)
    await fromRunner(runner, { type: 'media_begin', reqId: hubReq, ref: '3:0', mime: 'image/png', size: 10 })
    await fromRunner(runner, { type: 'media_chunk', reqId: hubReq, index: 0, data })
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'media_ack', reqId: 'console-1', index: 0 }))
    expect(lastToRunner(runner)).toEqual({ type: 'media_ack', reqId: hubReq, index: 0 })
    await fromRunner(runner, { type: 'media_end', reqId: hubReq, sha256: 'a'.repeat(64) })
    const got = a.messages().filter((m) => String(m.type).startsWith('media_'))
    expect(got.map((m) => [m.type, m.reqId])).toEqual([
      ['media_begin', 'console-1'],
      ['media_chunk', 'console-1'],
      ['media_end', 'console-1'],
    ])
    expect(a.sent.every((s) => s.length < MAX_FRAME_BYTES)).toBe(true)
    expect(b.messages().some((m) => String(m.type).startsWith('media_'))).toBe(false)
    expect(state.storage.put.mock.calls.slice(putsBefore).map(([k]) => k)).not.toContain(hubReq)
    expect(JSON.stringify([...state.stored.values()])).not.toContain(data.slice(0, 64))
    expect(hub.media.activeCount).toBe(0)
    // A late frame for a finished transfer makes the runner stop.
    await fromRunner(runner, { type: 'media_chunk', reqId: hubReq, index: 1, data: 'AAAA' })
    expect(lastToRunner(runner)).toEqual({ type: 'media_cancel', reqId: hubReq })
  })

  it('refuses another session, an offline runner and more than the rate limit', async () => {
    const a = view()
    await hub.webSocketMessage(asWs(a), fetchMsg('console-1'))
    expect(a.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'console-1', reason: 'runner_offline' })
    const runner = await connectRunner()
    await hub.webSocketMessage(asWs(a), fetchMsg('console-2', '3:0', SID2))
    expect(a.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'console-2', reason: 'bad_request' })
    const before = runner.messages().length
    for (let i = 0; i < MEDIA_MAX_ACTIVE + 1; i++) await hub.webSocketMessage(asWs(a), fetchMsg(`conc-${i}xxx`))
    expect(runner.messages().length - before).toBe(MEDIA_MAX_ACTIVE)
    expect(a.messages().at(-1)).toEqual({ type: 'media_error', reqId: `conc-${MEDIA_MAX_ACTIVE}xxx`, reason: 'rate_limited' })
    // Per-minute cap: finish each at once.
    const c = view()
    let refused = 0
    for (let i = 0; i < MEDIA_PER_MINUTE + 5; i++) {
      await hub.webSocketMessage(asWs(c), fetchMsg(`min-${i}xxxx`))
      const last = c.messages().at(-1)
      if (last?.reason === 'rate_limited') refused++
      else await fromRunner(runner, { type: 'media_error', reqId: lastToRunner(runner).reqId, reason: 'not_found' })
    }
    expect(refused).toBe(5)
    now += 61_000
    await hub.webSocketMessage(asWs(c), fetchMsg('later-1xxx'))
    expect(lastToRunner(runner)).toMatchObject({ type: 'fetch_media' })
  })

  it('cancels on console close, on media_cancel and after idle; fails all when the runner leaves', async () => {
    vi.useFakeTimers()
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(a), fetchMsg('console-1'))
    const r1 = lastToRunner(runner).reqId
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'media_cancel', reqId: 'console-1' }))
    expect(lastToRunner(runner)).toEqual({ type: 'media_cancel', reqId: r1 })
    await hub.webSocketMessage(asWs(a), fetchMsg('console-2'))
    const r2 = lastToRunner(runner).reqId
    a.readyState = 3
    await hub.webSocketClose(asWs(a), 1001, 'bye')
    expect(runner.messages()).toContainEqual({ type: 'media_cancel', reqId: r2 })
    const b = view()
    await hub.webSocketMessage(asWs(b), fetchMsg('console-3'))
    vi.advanceTimersByTime(MEDIA_IDLE_MS + 1)
    expect(b.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'console-3', reason: 'timeout' })
    await hub.webSocketMessage(asWs(b), fetchMsg('console-4'))
    runner.readyState = 3
    await hub.webSocketClose(asWs(runner), 1006, '')
    expect(b.messages()).toContainEqual({ type: 'media_error', reqId: 'console-4', reason: 'runner_offline' })
    expect(hub.media.activeCount).toBe(0)
  })
})

describe('RunnerHub downloads and hibernation', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  const now = 1_000_000

  beforeEach(() => {
    state = fakeState()
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })

  async function setup() {
    const runner = new FakeSocket()
    await hub.acceptRunner(asWs(runner))
    await hub.webSocketMessage(asWs(runner), '{"type":"hello","version":"0.1.0"}')
    const ws = new FakeSocket()
    hub.acceptConsole(asWs(ws), SID, 0, 'a'.repeat(64))
    // The worker recorded this login's step-up when it was verified.
    await hub.fetch(new Request('https://hub/stepup/current', { method: 'POST', body: JSON.stringify({ console: 'a'.repeat(64), stepUp: 'f'.repeat(64), exp: now + 3_600_000 }) }))
    return { runner, ws }
  }
  const grant = async (ref: string, sessionId = SID) =>
    (await (
      await hub.fetch(
        new Request('https://hub/download_grant', {
          method: 'POST',
          body: JSON.stringify({ sessionId, ref, console: 'a'.repeat(64), stepUp: 'f'.repeat(64), stepUpExp: now + 3_600_000 }),
        }),
      )
    ).json()) as { ticket: string }
  const fileMsg = (reqId: string, ref: string, ticket: string) => JSON.stringify({ type: 'fetch_file', reqId, sessionId: SID, ref, ticket })
  const REF = 'p:0123456789abcdef'

  it('fetch_file needs a one-use ticket for that session and ref; only then stepUp: true goes out', async () => {
    const { runner, ws } = await setup()
    await hub.webSocketMessage(asWs(ws), fileMsg('dl-000001', REF, 'a'.repeat(32)))
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'dl-000001', reason: 'stepup_required' })
    const other = await grant('p:ffffffffffffffff')
    await hub.webSocketMessage(asWs(ws), fileMsg('dl-000002', REF, other.ticket))
    expect(ws.messages().at(-1)).toMatchObject({ reason: 'stepup_required' })
    const { ticket } = await grant(REF)
    await hub.webSocketMessage(asWs(ws), fileMsg('dl-000003', REF, ticket))
    const sent = runner.messages().at(-1)!
    expect(sent).toMatchObject({ type: 'fetch_file', sessionId: SID, ref: REF, stepUp: true })
    expect(sent).not.toHaveProperty('ticket')
    await hub.webSocketMessage(asWs(ws), fileMsg('dl-000004', REF, ticket)) // spent
    expect(ws.messages().at(-1)).toMatchObject({ reqId: 'dl-000004', reason: 'stepup_required' })
    // A console can never set stepUp itself.
    const before = runner.messages().length
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_file', reqId: 'dl-000005', sessionId: SID, ref: REF, stepUp: true }))
    expect(runner.messages().length).toBe(before)
    // Any type may come back for a download (not for a preview).
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'media_begin', reqId: sent.reqId, ref: REF, mime: 'application/pdf', size: 3 }))
    expect(ws.messages().at(-1)).toMatchObject({ type: 'media_begin', reqId: 'dl-000003', mime: 'application/pdf' })
  })

  it('a preview that answers with another type is cut off', async () => {
    const { runner, ws } = await setup()
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_media', reqId: 'pv-000001', sessionId: SID, ref: '3:0' }))
    const req = runner.messages().at(-1)!.reqId
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'media_begin', reqId: req, ref: '3:0', mime: 'text/html', size: 3 }))
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'pv-000001', reason: 'bad_type' })
    expect(runner.messages().at(-1)).toEqual({ type: 'media_cancel', reqId: req })
  })

  it('a frame after the hub woke up (new instance, same sockets) still reaches the asking socket', async () => {
    const { runner, ws } = await setup()
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_media', reqId: 'pv-000002', sessionId: SID, ref: '3:0' }))
    const req = runner.messages().at(-1)!.reqId as string
    const woken = new RunnerHub(state as unknown as HubState, {}, () => now) // in-memory maps gone
    await woken.webSocketMessage(asWs(runner), JSON.stringify({ type: 'media_begin', reqId: req, ref: '3:0', mime: 'image/png', size: 3 }))
    expect(ws.messages().at(-1)).toMatchObject({ type: 'media_begin', reqId: 'pv-000002' })
    await woken.webSocketMessage(asWs(runner), JSON.stringify({ type: 'media_chunk', reqId: req, index: 0, data: 'AAAA' }))
    await woken.webSocketMessage(asWs(ws), JSON.stringify({ type: 'media_ack', reqId: 'pv-000002', index: 0 }))
    expect(runner.messages().at(-1)).toEqual({ type: 'media_ack', reqId: req, index: 0 })
    await woken.webSocketMessage(asWs(runner), JSON.stringify({ type: 'media_end', reqId: req, sha256: 'a'.repeat(64) }))
    expect(ws.messages().at(-1)).toMatchObject({ type: 'media_end', reqId: 'pv-000002' })
    expect(ws.att).toMatchObject({ console: 'a'.repeat(64), media: {} })
  })
})

describe('security review: hub side (I1, M1, M4)', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  let now = 1_000_000

  beforeEach(() => {
    state = fakeState()
    now = 1_000_000
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })

  async function runner() {
    const r = new FakeSocket()
    await hub.acceptRunner(asWs(r))
    await hub.webSocketMessage(asWs(r), '{"type":"hello","version":"0.1.0"}')
    return r
  }
  function viewer(consoleId = 'c'.repeat(64), sessionId = SID) {
    const ws = new FakeSocket()
    hub.acceptConsole(asWs(ws), sessionId, 0, consoleId)
    return ws
  }
  const preview = (reqId: string) => JSON.stringify({ type: 'fetch_media', reqId, sessionId: SID, ref: '3:0' })
  const chunk = (reqId: unknown, index: number) => JSON.stringify({ type: 'media_chunk', reqId, index, data: 'AAAA' })
  const ack = (reqId: string, index: number) => JSON.stringify({ type: 'media_ack', reqId, index })

  it('I1: an ack beyond the chunks forwarded is dropped, and a chunk past the window ends the transfer', async () => {
    const r = await runner()
    const ws = viewer()
    await hub.webSocketMessage(asWs(ws), preview('pv-000001'))
    const req = r.messages().at(-1)!.reqId
    await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_begin', reqId: req, ref: '3:0', mime: 'image/png', size: 9 }))
    const before = r.messages().length
    await hub.webSocketMessage(asWs(ws), ack('pv-000001', 10_000)) // nothing forwarded yet
    await hub.webSocketMessage(asWs(ws), ack('pv-000001', 0))
    expect(r.messages().length).toBe(before)
    await hub.webSocketMessage(asWs(r), chunk(req, 0))
    await hub.webSocketMessage(asWs(ws), ack('pv-000001', 5)) // only chunk 0 exists
    await hub.webSocketMessage(asWs(ws), ack('pv-000001', 0))
    expect(r.messages().slice(before)).toEqual([{ type: 'media_ack', reqId: req, index: 0 }])
    // The runner may be at most 4 chunks ahead of the last ack the hub passed on: 1..4 pass, 5 is cut.
    for (const i of [1, 2, 3, 4]) await hub.webSocketMessage(asWs(r), chunk(req, i))
    expect(ws.messages().filter((m) => m.type === 'media_chunk')).toHaveLength(5)
    await hub.webSocketMessage(asWs(r), chunk(req, 5))
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'pv-000001', reason: 'bad_frame' })
    expect(r.messages().at(-1)).toEqual({ type: 'media_cancel', reqId: req })
    expect(hub.media.activeCount).toBe(0)
  })

  it('I1: the forwarded count survives a wake, so acks keep flowing', async () => {
    const r = await runner()
    const ws = viewer()
    await hub.webSocketMessage(asWs(ws), preview('pv-000002'))
    const req = r.messages().at(-1)!.reqId
    await hub.webSocketMessage(asWs(r), chunk(req, 0))
    const woken = new RunnerHub(state as unknown as HubState, {}, () => now)
    await woken.webSocketMessage(asWs(ws), ack('pv-000002', 0))
    expect(r.messages().at(-1)).toEqual({ type: 'media_ack', reqId: req, index: 0 })
  })

  it('M4: at most 6 transfers across all sockets, and a per-minute cap for the whole hub', async () => {
    const r = await runner()
    const sockets = [viewer(), viewer(), viewer()]
    let n = 0
    for (const ws of sockets) for (let i = 0; i < 3; i++) await hub.webSocketMessage(asWs(ws), preview(`hub-cap-${n++}`))
    const fetches = r.messages().filter((m) => m.type === 'fetch_media')
    expect(fetches).toHaveLength(6)
    expect(sockets[2].messages().filter((m) => m.reason === 'rate_limited')).toHaveLength(3)
    // Finish them all, then hammer from fresh sockets: the hub-wide minute cap holds.
    for (const f of fetches) await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_error', reqId: f.reqId, reason: 'not_found' }))
    const count = () => r.messages().filter((m) => m.type === 'fetch_media').length
    for (let s = 0; s < 60; s++) {
      const ws = viewer()
      for (let i = 0; i < 3; i++) {
        const before = count()
        await hub.webSocketMessage(asWs(ws), preview(`burst-${s}-${i}x`))
        if (count() > before) {
          await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_error', reqId: r.messages().at(-1)!.reqId, reason: 'not_found' }))
        }
      }
    }
    expect(count()).toBe(HUB_PER_MINUTE)
  })

  it('M1: a ticket only works on a socket of the same console login, while the step-up lasts', async () => {
    const r = await runner()
    const mine = viewer('a'.repeat(64))
    const other = viewer('b'.repeat(64))
    await hub.fetch(new Request('https://hub/stepup/current', { method: 'POST', body: JSON.stringify({ console: 'a'.repeat(64), stepUp: 'f'.repeat(64), exp: now + 3_600_000 }) }))
    const grant = async (exp = now + 3_600_000) =>
      ((await (
        await hub.fetch(new Request('https://hub/download_grant', {
          method: 'POST',
          body: JSON.stringify({ sessionId: SID, ref: 'p:0123456789abcdef', console: 'a'.repeat(64), stepUp: 'f'.repeat(64), stepUpExp: exp }),
        }))
      ).json()) as { ticket: string }).ticket
    const use = (ws: FakeSocket, reqId: string, ticket: string) =>
      hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_file', reqId, sessionId: SID, ref: 'p:0123456789abcdef', ticket }))
    await use(other, 'dl-other-1', await grant())
    expect(other.messages().at(-1)).toMatchObject({ reqId: 'dl-other-1', reason: 'stepup_required' })
    await use(mine, 'dl-mine-01', await grant(now + 10_000))
    expect(r.messages().at(-1)).toMatchObject({ type: 'fetch_file', stepUp: true })
    const late = await grant(now + 10_000)
    now += 20_000 // the step-up ran out before the ticket was used
    await use(mine, 'dl-mine-02', late)
    expect(mine.messages().at(-1)).toMatchObject({ reqId: 'dl-mine-02', reason: 'stepup_required' })
    const bad = await hub.fetch(new Request('https://hub/download_grant', { method: 'POST', body: JSON.stringify({ sessionId: SID, ref: 'p:0123456789abcdef' }) }))
    expect(bad.status).toBe(400) // no console binding: no ticket
  })
})

describe('subagent chats cannot fetch', () => {
  it('a sub-session socket gets bad_request for fetch_media and fetch_file; nothing reaches the runner', async () => {
    const state = fakeState()
    const hub = new RunnerHub(state as unknown as HubState, {}, () => 1_000_000)
    const r = new FakeSocket()
    await hub.acceptRunner(asWs(r))
    await hub.webSocketMessage(asWs(r), '{"type":"hello","version":"0.1.0"}')
    const sub = `${SID}.agent.a1b2c3d4e5f6a7b8`
    const ws = new FakeSocket()
    hub.acceptConsole(asWs(ws), sub, 0, 'a'.repeat(64))
    const before = r.messages().length
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_media', reqId: 'sub-00001', sessionId: SID, ref: '3:0' }))
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_file', reqId: 'sub-00002', sessionId: SID, ref: '3:0', ticket: 'a'.repeat(32) }))
    expect(ws.messages().filter((m) => m.type === 'media_error').map((m) => [m.reqId, m.reason])).toEqual([
      ['sub-00001', 'bad_request'],
      ['sub-00002', 'bad_request'],
    ])
    expect(r.messages().slice(before).filter((m) => m.type === 'fetch_media' || m.type === 'fetch_file')).toEqual([])
    expect(parseMediaRequest(JSON.stringify({ type: 'fetch_media', reqId: 'sub-00003', sessionId: sub, ref: '3:0' }))).toBeNull()
  })
})

describe('re-review N2, N3, N5', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  let now = 1_000_000
  const LOGIN = 'a'.repeat(64)
  const STEP = 'f'.repeat(64)
  const REF = 'p:0123456789abcdef'

  beforeEach(() => {
    state = fakeState()
    now = 1_000_000
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })

  async function runner(h = hub) {
    const r = new FakeSocket()
    await h.acceptRunner(asWs(r))
    await h.webSocketMessage(asWs(r), '{"type":"hello","version":"0.1.0"}')
    return r
  }
  function viewer(h = hub) {
    const ws = new FakeSocket()
    h.acceptConsole(asWs(ws), SID, 0, LOGIN)
    return ws
  }
  const preview = (reqId: string) => JSON.stringify({ type: 'fetch_media', reqId, sessionId: SID, ref: '3:0' })
  const post = (h: RunnerHub, path: string, body: unknown) => h.fetch(new Request(`https://hub${path}`, { method: 'POST', body: JSON.stringify(body) }))
  const finishAll = async (h: RunnerHub, r: FakeSocket, from: number) => {
    for (const m of r.messages().slice(from)) {
      if (m.type === 'fetch_media') await h.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_error', reqId: m.reqId, reason: 'not_found' }))
    }
  }

  it('N2: the per-socket minute count survives hibernation', async () => {
    const r = await runner()
    const ws = viewer()
    for (let i = 0; i < MEDIA_PER_MINUTE; i++) {
      const from = r.messages().length
      await hub.webSocketMessage(asWs(ws), preview(`min-${i}-xxxx`))
      await finishAll(hub, r, from)
    }
    const woken = new RunnerHub(state as unknown as HubState, {}, () => now)
    await woken.webSocketMessage(asWs(ws), preview('after-wake'))
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'after-wake', reason: 'rate_limited' })
  })

  it('N2: the hub-wide minute count survives hibernation', async () => {
    const r = await runner()
    let started = 0
    while (started < HUB_PER_MINUTE) {
      const ws = viewer()
      for (let i = 0; i < 3 && started < HUB_PER_MINUTE; i++, started++) {
        const from = r.messages().length
        await hub.webSocketMessage(asWs(ws), preview(`hub-${started}-xx`))
        await finishAll(hub, r, from)
      }
    }
    const woken = new RunnerHub(state as unknown as HubState, {}, () => now)
    const ws = viewer(woken)
    await woken.webSocketMessage(asWs(ws), preview('hub-after-wake'))
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'hub-after-wake', reason: 'rate_limited' })
    now += 61_000
    await woken.webSocketMessage(asWs(ws), preview('next-minute'))
    expect(r.messages().at(-1)).toMatchObject({ type: 'fetch_media' })
  })

  it('N3: a socket shares one credit of 4 chunks: the first transfer gets window 4, the next ones 1, enforced per chunk', async () => {
    const r = await runner()
    const ws = viewer()
    for (const id of ['credit-01', 'credit-02', 'credit-03']) await hub.webSocketMessage(asWs(ws), preview(id))
    const asks = r.messages().filter((m) => m.type === 'fetch_media')
    expect(asks.map((m) => m.window)).toEqual([4, 1, 1])
    const second = asks[1].reqId
    await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_chunk', reqId: second, index: 0, data: 'AAAA' }))
    await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_chunk', reqId: second, index: 1, data: 'AAAA' })) // before an ack
    expect(ws.messages().at(-1)).toEqual({ type: 'media_error', reqId: 'credit-02', reason: 'bad_frame' })
    // Its credit is free again: a new transfer may take it.
    await hub.webSocketMessage(asWs(ws), preview('credit-04'))
    expect(r.messages().at(-1)).toMatchObject({ type: 'fetch_media', window: 1 })
  })

  it('N3: undelivered bytes per socket are counted and drop as the console acks', async () => {
    const r = await runner()
    const ws = viewer()
    await hub.webSocketMessage(asWs(ws), preview('bytes-01'))
    const req = r.messages().at(-1)!.reqId
    const data = 'A'.repeat(4 * 1000)
    for (const i of [0, 1, 2]) await hub.webSocketMessage(asWs(r), JSON.stringify({ type: 'media_chunk', reqId: req, index: i, data }))
    expect(hub.media.undeliveredBytes(asWs(ws))).toBe(3 * 3000)
    await hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'media_ack', reqId: 'bytes-01', index: 1 }))
    expect(hub.media.undeliveredBytes(asWs(ws))).toBe(3000)
  })

  it('N5: a ticket needs the step-up that made it, still current; lock and expiry void it', async () => {
    const r = await runner()
    const ws = viewer()
    const grant = async () => post(hub, '/download_grant', { sessionId: SID, ref: REF, console: LOGIN, stepUp: STEP, stepUpExp: now + 3_600_000 })
    expect((await grant()).status).toBe(401) // no step-up recorded for this login
    await post(hub, '/stepup/current', { console: LOGIN, stepUp: STEP, exp: now + 3_600_000 })
    const use = async (reqId: string) => {
      const res = await grant()
      const { ticket } = (await res.json()) as { ticket: string }
      return async () => hub.webSocketMessage(asWs(ws), JSON.stringify({ type: 'fetch_file', reqId, sessionId: SID, ref: REF, ticket }))
    }
    const ok = await use('dl-current')
    await ok()
    expect(r.messages().at(-1)).toMatchObject({ type: 'fetch_file', stepUp: true })

    const locked = await use('dl-locked')
    await post(hub, '/stepup/current', { console: LOGIN, clear: true }) // 즉시 잠금 or logout
    await locked()
    expect(ws.messages().at(-1)).toMatchObject({ reqId: 'dl-locked', reason: 'stepup_required' })

    await post(hub, '/stepup/current', { console: LOGIN, stepUp: STEP, exp: now + 3_600_000 })
    const replaced = await use('dl-replaced')
    await post(hub, '/stepup/current', { console: LOGIN, stepUp: 'e'.repeat(64), exp: now + 3_600_000 }) // a new step-up
    await replaced()
    expect(ws.messages().at(-1)).toMatchObject({ reqId: 'dl-replaced', reason: 'stepup_required' })

    await post(hub, '/stepup/current', { console: LOGIN, stepUp: STEP, exp: now + 1_000 })
    const expiring = await use('dl-expired')
    now += 2_000
    await expiring()
    expect(ws.messages().at(-1)).toMatchObject({ reqId: 'dl-expired', reason: 'stepup_required' })
  })
})
