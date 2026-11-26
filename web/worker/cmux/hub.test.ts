// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { EventBuffer } from './buffer'
import { bufferCovers, parseSince, planJoin, planLeave, planResubscribe, runnerOnline } from './hubLogic'
import { eventFrames, MAX_FRAME_BYTES, parseRunnerMessage, type CmuxEvent } from './protocol'
import { RunnerHub, type HubState } from './RunnerHub'

const SID = '30e0516d-0000-4000-8000-000000000001'
const SID2 = '30e0516d-0000-4000-8000-000000000002'

const msg = (seq: number, sub = 0, text = `m${seq}`): CmuxEvent => ({ seq, sub, kind: 'message', role: 'assistant', text })

describe('EventBuffer', () => {
  it('keeps order, ignores duplicates and returns only new events', () => {
    const b = new EventBuffer()
    expect(b.merge([msg(1), msg(2), msg(2, 1)]).map((e) => `${e.seq}.${e.sub}`)).toEqual(['1.0', '2.0', '2.1'])
    expect(b.merge([msg(2), msg(3)]).map((e) => e.seq)).toEqual([3])
    expect(b.merge([msg(0)]).map((e) => e.seq)).toEqual([0]) // older event slots in
    expect(b.since(1).map((e) => `${e.seq}.${e.sub}`)).toEqual(['2.0', '2.1', '3.0'])
    expect(b.info()).toEqual({ size: 5, firstSeq: 0, lastSeq: 3, primed: false })
  })

  it('caps at 500 events and by bytes', () => {
    const b = new EventBuffer()
    b.merge(Array.from({ length: 700 }, (_, i) => msg(i + 1)))
    expect(b.info()).toMatchObject({ size: 500, firstSeq: 201, lastSeq: 700 })
    expect(b.merge([msg(5)])).toEqual([]) // too old to keep
    const small = new EventBuffer(500, 2000)
    small.merge(Array.from({ length: 50 }, (_, i) => msg(i + 1, 0, 'x'.repeat(100))))
    expect(small.byteSize).toBeLessThanOrEqual(2000)
    expect(small.info().lastSeq).toBe(50)
  })

  it('clear drops everything including primed', () => {
    const b = new EventBuffer()
    b.merge([msg(1)])
    b.primed = true
    b.clear()
    expect(b.info()).toEqual({ size: 0, firstSeq: 0, lastSeq: 0, primed: false })
  })
})

describe('ref-count plans', () => {
  const info = (firstSeq: number, lastSeq: number, primed = true) => ({ size: lastSeq - firstSeq + 1, firstSeq, lastSeq, primed })

  it('first viewer always subscribes', () => {
    expect(planJoin({ viewersBefore: 0, buffer: undefined, since: 0 })).toEqual({ subscribe: true })
    expect(planJoin({ viewersBefore: 0, buffer: undefined, since: 40 })).toEqual({ subscribe: true, since: 40 })
    // Buffer still warm from an earlier viewer: only ask for what is newer.
    expect(planJoin({ viewersBefore: 0, buffer: info(10, 90), since: 0 })).toEqual({ subscribe: true, since: 90 })
  })

  it('more viewers do not resubscribe while the buffer serves them', () => {
    expect(planJoin({ viewersBefore: 2, buffer: info(10, 90), since: 0 })).toEqual({ subscribe: false })
    expect(planJoin({ viewersBefore: 1, buffer: info(10, 90), since: 50 })).toEqual({ subscribe: false })
  })

  it('resubscribes when hibernation emptied the buffer or it misses the gap', () => {
    expect(planJoin({ viewersBefore: 1, buffer: undefined, since: 0 })).toEqual({ subscribe: true })
    expect(planJoin({ viewersBefore: 1, buffer: info(60, 90), since: 20 })).toEqual({ subscribe: true, since: 20 })
    // Live events only (not primed) cannot answer "recent history".
    expect(planJoin({ viewersBefore: 1, buffer: info(88, 90, false), since: 0 })).toEqual({ subscribe: true })
  })

  it('bufferCovers', () => {
    expect(bufferCovers(info(10, 20), 9)).toBe(true)
    expect(bufferCovers(info(10, 20), 8)).toBe(false)
    expect(bufferCovers(info(10, 20), 25)).toBe(true)
    expect(bufferCovers({ size: 0, firstSeq: 0, lastSeq: 0, primed: true }, 0)).toBe(false)
  })

  it('last viewer out unsubscribes', () => {
    expect(planLeave(0)).toBe(true)
    expect(planLeave(1)).toBe(false)
  })

  it('resubscribe after hello resumes from primed buffers', () => {
    const buffers: Record<string, ReturnType<typeof info>> = { [SID]: info(1, 30) }
    expect(planResubscribe([SID, SID2], (id) => buffers[id])).toEqual([{ sessionId: SID, since: 30 }, { sessionId: SID2 }])
  })

  it('runnerOnline needs a socket and a recent message', () => {
    expect(runnerOnline(true, 1000, 50_000)).toBe(true)
    expect(runnerOnline(true, 1000, 1000 + 90_000)).toBe(false)
    expect(runnerOnline(false, 1000, 2000)).toBe(false)
  })

  it('parseSince', () => {
    expect(parseSince('12')).toBe(12)
    for (const bad of [null, '', '-1', '1.5', 'abc', '9'.repeat(20)]) expect(parseSince(bad)).toBe(0)
  })
})

describe('protocol', () => {
  it('validates runner messages and drops malformed events', () => {
    expect(parseRunnerMessage('{"type":"hello","version":"0.1.0"}')).toEqual({ type: 'hello', version: '0.1.0' })
    const t = parseRunnerMessage(
      JSON.stringify({
        type: 'transcript',
        sessionId: SID,
        cursor: 9,
        backlog: true,
        events: [msg(1), { seq: 2, sub: 0, kind: 'exec', cmd: 'x' }, { seq: -1, sub: 0, kind: 'message', role: 'user', text: 'x' }],
      }),
    )
    expect(t).toEqual({ type: 'transcript', sessionId: SID, cursor: 9, backlog: true, events: [msg(1)] })
    expect(parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: '../x', cursor: 1, events: [] }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'subscribe', sessionId: SID }))).toBeNull()
    expect(parseRunnerMessage('nope')).toBeNull()
    const s = parseRunnerMessage(JSON.stringify({ type: 'sessions', items: [{ id: SID, cwd: '/x', updated: 'u', pidExists: true, extra: 1 }, { id: 'bad' }] }))
    expect(s).toEqual({ type: 'sessions', items: [{ id: SID, agent: 'claude', cwd: '/x', updated: 'u', pidExists: true }] })
    const titled = parseRunnerMessage(
      JSON.stringify({
        type: 'sessions',
        items: [{ id: SID, cwd: '/x', updated: 'u', pidExists: true, title: '하네스 작업', workspaceRef: 'workspace:7' }, { id: SID2, title: '', workspaceRef: '../x' }],
      }),
    )
    expect(titled).toMatchObject({ items: [{ title: '하네스 작업', workspaceRef: 'workspace:7' }, { id: SID2 }] })
    if (titled?.type === 'sessions') expect(titled.items[1]).not.toHaveProperty('title')
  })

  it('eventFrames splits large batches below the frame limit', () => {
    const events = Array.from({ length: 300 }, (_, i) => msg(i + 1, 0, 'y'.repeat(8000)))
    const frames = eventFrames(events)
    expect(frames.length).toBeGreaterThan(5)
    for (const f of frames) expect(new TextEncoder().encode(f).byteLength).toBeLessThan(MAX_FRAME_BYTES)
    expect(frames.flatMap((f) => (JSON.parse(f) as { events: CmuxEvent[] }).events.map((e) => e.seq))).toEqual(
      events.map((e) => e.seq),
    )
  })
})

// ---- RunnerHub with a fake DurableObjectState --------------------------------

class FakeSocket {
  sent: string[] = []
  readyState = 1
  closed?: { code?: number; reason?: string }
  send(s: string) {
    if (this.readyState !== 1) throw new Error('closed')
    this.sent.push(s)
  }
  close(code?: number, reason?: string) {
    this.closed = { code, reason }
    this.readyState = 3
  }
  messages() {
    return this.sent.map((s) => JSON.parse(s) as Record<string, unknown>)
  }
}

function fakeState() {
  const sockets = new Map<FakeSocket, string[]>()
  const storage = new Map<string, unknown>()
  const state = {
    sockets,
    storage: {
      get: vi.fn(async (k: string) => storage.get(k)),
      put: vi.fn(async (k: string, v: unknown) => void storage.set(k, v)),
    },
    stored: storage,
    acceptWebSocket: (ws: FakeSocket, tags: string[]) => void sockets.set(ws, tags),
    getWebSockets: (tag?: string) =>
      [...sockets.entries()].filter(([w, t]) => w.readyState === 1 && (!tag || t.includes(tag))).map(([w]) => w),
    getTags: (ws: FakeSocket) => sockets.get(ws) ?? [],
    setWebSocketAutoResponse: vi.fn(),
    getWebSocketAutoResponseTimestamp: () => null,
  }
  return state
}

describe('RunnerHub', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  let now: number
  const asWs = (s: FakeSocket) => s as unknown as WebSocket

  beforeEach(() => {
    state = fakeState()
    now = 1_000_000
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })

  async function connectRunner() {
    const runner = new FakeSocket()
    await hub.acceptRunner(asWs(runner))
    await hub.webSocketMessage(asWs(runner), '{"type":"hello","version":"0.1.0"}')
    return runner
  }

  function view(sessionId = SID, since = 0) {
    const ws = new FakeSocket()
    hub.acceptConsole(asWs(ws), sessionId, since)
    return ws
  }

  async function leave(ws: FakeSocket) {
    ws.readyState = 3
    await hub.webSocketClose(asWs(ws), 1001, 'bye')
  }

  const transcript = (events: CmuxEvent[], extra: Record<string, unknown> = {}) =>
    JSON.stringify({ type: 'transcript', sessionId: SID, events, cursor: events.at(-1)?.seq ?? 0, ...extra })

  it('ref-counts viewers toward the runner', async () => {
    const runner = await connectRunner()
    const a = view()
    expect(runner.messages()).toEqual([{ type: 'subscribe', sessionId: SID }])
    await hub.webSocketMessage(asWs(runner), transcript([msg(1), msg(2)], { backlog: true }))
    const b = view()
    expect(runner.messages()).toHaveLength(1) // served from the buffer
    expect(b.messages()).toEqual([{ type: 'runner', online: true }, { type: 'events', events: [msg(1), msg(2)] }])
    await leave(a)
    expect(runner.messages()).toHaveLength(1)
    await leave(b)
    expect(runner.messages().at(-1)).toEqual({ type: 'unsubscribe', sessionId: SID })
    // Re-open: buffer is warm, ask only for what is newer.
    view()
    expect(runner.messages().at(-1)).toEqual({ type: 'subscribe', sessionId: SID, since: 2 })
  })

  it('relays live events to the session viewers only, and resets', async () => {
    const runner = await connectRunner()
    const a = view(SID)
    const other = view(SID2)
    await hub.webSocketMessage(asWs(runner), transcript([msg(1)], { backlog: true }))
    await hub.webSocketMessage(asWs(runner), transcript([msg(1), msg(2)])) // duplicate 1 is dropped
    expect(a.messages().slice(1)).toEqual([
      { type: 'events', events: [msg(1)] },
      { type: 'events', events: [msg(2)] },
    ])
    expect(other.messages()).toEqual([{ type: 'runner', online: true }])
    await hub.webSocketMessage(asWs(runner), transcript([msg(1, 0, 'new file')], { reset: true }))
    expect(a.messages().slice(-2)).toEqual([{ type: 'reset' }, { type: 'events', events: [msg(1, 0, 'new file')] }])
  })

  it('a late viewer resumes from since', async () => {
    const runner = await connectRunner()
    view()
    await hub.webSocketMessage(asWs(runner), transcript([msg(1), msg(2), msg(3)], { backlog: true }))
    const late = view(SID, 2)
    expect(late.messages()[1]).toEqual({ type: 'events', events: [msg(3)] })
  })

  it('tells viewers when the runner goes and comes back, and resubscribes on hello', async () => {
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(runner), transcript([msg(5)], { backlog: true }))
    await leave(runner)
    expect(a.messages().at(-1)).toEqual({ type: 'runner', online: false })
    expect((await hub.snapshot()).runnerOnline).toBe(false)
    const again = await connectRunner()
    expect(a.messages().at(-1)).toEqual({ type: 'runner', online: true })
    expect(again.messages()).toEqual([{ type: 'subscribe', sessionId: SID, since: 5 }])
  })

  it('a second runner replaces the first without an offline blip', async () => {
    const first = await connectRunner()
    const a = view()
    const second = await connectRunner()
    expect(first.closed?.code).toBe(4000)
    await hub.webSocketClose(asWs(first), 4000, 'replaced')
    expect(a.messages().filter((m) => m.type === 'runner' && m.online === false)).toEqual([])
    expect(second.readyState).toBe(1)
  })

  it('stores only lastSeen and sessions, never transcripts', async () => {
    const runner = await connectRunner()
    view()
    await hub.webSocketMessage(
      asWs(runner),
      JSON.stringify({ type: 'sessions', items: [{ id: SID, agent: 'claude', cwd: '/x', updated: 'u', pidExists: true }] }),
    )
    await hub.webSocketMessage(asWs(runner), transcript([msg(1, 0, 'private text')], { backlog: true }))
    expect([...state.stored.keys()].sort()).toEqual(['lastSeen', 'sessions'])
    expect(JSON.stringify([...state.stored.values()])).not.toContain('private text')
    const snap = await hub.snapshot()
    expect(snap).toEqual({
      runnerOnline: true,
      lastSeen: new Date(now).toISOString(),
      items: [{ id: SID, agent: 'claude', cwd: '/x', updated: 'u', pidExists: true }],
    })
    now += 120_000
    expect((await hub.snapshot()).runnerOnline).toBe(false) // socket open but silent too long
  })

  it('drops oversized frames and ignores console messages', async () => {
    const runner = await connectRunner()
    const a = view()
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const big = transcript([msg(1, 0, 'z'.repeat(MAX_FRAME_BYTES))], { backlog: true })
    await hub.webSocketMessage(asWs(runner), big)
    expect(warn).toHaveBeenCalledWith(expect.stringContaining('dropped'))
    expect(a.messages()).toEqual([{ type: 'runner', online: true }])
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'subscribe', sessionId: SID2 }))
    expect(runner.messages()).toEqual([{ type: 'subscribe', sessionId: SID }])
    warn.mockRestore()
  })

  it('answers a late transcript for an unwatched session with unsubscribe', async () => {
    const runner = await connectRunner()
    await hub.webSocketMessage(asWs(runner), transcript([msg(1)]))
    expect(runner.messages()).toEqual([{ type: 'unsubscribe', sessionId: SID }])
  })

  it('forwards unavailable to the viewers', async () => {
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'unavailable', sessionId: SID, reason: 'no_transcript' }))
    expect(a.messages().at(-1)).toEqual({ type: 'unavailable', reason: 'no_transcript' })
  })

  it('viewers without a runner get offline, and subscribe happens on hello', async () => {
    const a = view()
    expect(a.messages()).toEqual([{ type: 'runner', online: false }])
    const runner = await connectRunner()
    expect(runner.messages()).toEqual([{ type: 'subscribe', sessionId: SID }])
  })
})
