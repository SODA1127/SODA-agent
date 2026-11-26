// @vitest-environment node
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { EventBuffer } from './buffer'
import { bufferCovers, parseSince, planJoin, planLeave, planResubscribe, runnerOnline } from './hubLogic'
import { eventFrames, MAX_FRAME_BYTES, parseConsoleCommand, parseRunnerMessage, STREAM_ID_RE, type CmuxEvent } from './protocol'
import { commandStatus, RunnerHub, type HubState } from './RunnerHub'

const SID = '30e0516d-0000-4000-8000-000000000001'
const SID2 = '30e0516d-0000-4000-8000-000000000002'

const msg = (seq: number, sub = 0, text = `m${seq}`): CmuxEvent => ({ seq, sub, kind: 'message', role: 'assistant', text })
const TASK = { id: 'toolu_01', kind: 'agent', description: 'Write tests', subagentType: 'general-purpose', startedAt: '2026-11-26T09:00:00Z', status: 'running' } as const
const tasks = (seq: number, items: unknown[] = [TASK]) => ({ seq, sub: 1000, kind: 'tasks', items }) as CmuxEvent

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

  it('holds the tasks snapshot as state, outside the history and its trim', () => {
    const b = new EventBuffer(3)
    expect(b.merge([msg(1), tasks(1)]).map((e) => e.kind)).toEqual(['message']) // not history
    b.merge([msg(2), msg(3), msg(4)])
    expect(b.since(0).map((e) => e.seq)).toEqual([2, 3, 4])
    expect(b.tasks).toBeUndefined() // the hub keeps the last one
    b.tasks = tasks(1)
    b.clear()
    expect(b.tasks).toBeUndefined()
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
  it('subagent sub-session ids: only `<session>.agent.<hex>`, and only for reading', () => {
    const SUB = `${SID}.agent.a0123456789abcdef`
    expect(STREAM_ID_RE.test(SID)).toBe(true)
    expect(STREAM_ID_RE.test(SUB)).toBe(true)
    for (const bad of [`${SID}.agent.`, `${SID}.agent.XYZ0123456`, `${SID}.agent.../x`, `${SID}:agent:a0123456789abcdef`, `${SID}.agent.a01234567/x`, `${SID}.agent.abc`, `../${SID}`]) {
      expect(STREAM_ID_RE.test(bad), bad).toBe(false)
    }
    const t = parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: SUB, cursor: 1, events: [msg(1)] }))
    expect(t).toMatchObject({ type: 'transcript', sessionId: SUB })
    expect(parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: `${SID}.agent.../x`, cursor: 1, events: [] }))).toBeNull()
    expect(parseRunnerMessage(JSON.stringify({ type: 'unavailable', sessionId: SUB, reason: 'no_transcript' }))).toMatchObject({ sessionId: SUB })
    expect(parseRunnerMessage(JSON.stringify({ type: 'catalog', sessionId: SUB, items: [] }))).toBeNull() // no `/` menu
    // Writes never take a sub-session id.
    expect(parseConsoleCommand('send_message', { sessionId: SUB, text: 'hi' })).toEqual({ error: 'bad_session_id' })
    expect(parseConsoleCommand('close_session', { sessionId: SUB })).toEqual({ error: 'bad_session_id' })
  })

  it('keeps a valid agentId on Agent results and tasks, drops a bad one', () => {
    const parse = (ev: Record<string, unknown>) =>
      (parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: SID, cursor: 1, events: [ev] })) as { events: Record<string, unknown>[] }).events[0]
    const res = { seq: 1, sub: 0, kind: 'tool_result', id: 'toolu_1', ok: true, text: 'r' }
    expect(parse({ ...res, agentId: 'a0123456789abcdef' })).toMatchObject({ agentId: 'a0123456789abcdef' })
    expect(parse({ ...res, agentId: '../etc' })).not.toHaveProperty('agentId')
    const snap = (agentId: string) => parse({ seq: 1, sub: 1000, kind: 'tasks', items: [{ ...TASK, agentId }] }).items as Record<string, unknown>[]
    expect(snap('a0123456789abcdef')[0].agentId).toBe('a0123456789abcdef')
    expect(snap('A B')[0]).not.toHaveProperty('agentId')
  })

  it('keeps the cmux fields of a sent message and drops bad ids', () => {
    const mid = '0b1c2d3e-1111-4222-8333-444455556666'
    const ev = (extra: Record<string, unknown>) =>
      parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: SID, cursor: 1, events: [{ seq: 1, sub: 0, kind: 'message', role: 'user', text: 't', ...extra }] }))
    expect(ev({ via: 'cmux', from: 'SODA 콘솔', messageId: mid })).toMatchObject({
      events: [{ seq: 1, sub: 0, kind: 'message', role: 'user', text: 't', via: 'cmux', from: 'SODA 콘솔', messageId: mid }],
    })
    const bad = ev({ via: 'cmux', from: 'x', messageId: '../no spaces' }) as { events: Record<string, unknown>[] }
    expect(bad.events[0]).toEqual({ seq: 1, sub: 0, kind: 'message', role: 'user', text: 't' })
  })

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

  it('validates tasks snapshots', () => {
    const parse = (items: unknown): unknown =>
      parseRunnerMessage(JSON.stringify({ type: 'transcript', sessionId: SID, cursor: 5, events: [{ seq: 5, sub: 1000, kind: 'tasks', items }] }))
    const done = { ...TASK, id: 'toolu_02', kind: 'bash', status: 'failed', endedAt: '2026-11-26T09:05:00Z', subagentType: undefined }
    expect(parse([TASK, done])).toMatchObject({ events: [{ seq: 5, sub: 1000, kind: 'tasks', items: [TASK, { id: 'toolu_02', kind: 'bash', status: 'failed' }] }] })
    const bad = [
      { ...TASK, id: '../x' },
      { ...TASK, kind: 'exec' },
      { ...TASK, status: 'paused' },
      { ...TASK, startedAt: 'yesterday' },
      { ...TASK, description: 7 },
      'nope',
    ]
    expect(parse(bad)).toMatchObject({ events: [{ kind: 'tasks', items: [] }] })
    const long = parse([{ ...TASK, description: 'd'.repeat(500), subagentType: 's'.repeat(200), endedAt: 'never', prompt: 'p' }]) as {
      events: { items: Record<string, unknown>[] }[]
    }
    const item = long.events[0].items[0]
    expect(item.description).toHaveLength(120)
    expect(item.subagentType).toHaveLength(64)
    expect(item).not.toHaveProperty('endedAt')
    expect(item).not.toHaveProperty('prompt')
    expect((parse(Array.from({ length: 80 }, (_, i) => ({ ...TASK, id: `t${i}` }))) as { events: { items: unknown[] }[] }).events[0].items).toHaveLength(50)
    expect(parse('x')).toMatchObject({ events: [] })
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
  /** Like workerd: survives hibernation (the hub instance is new, the socket and this are not). */
  attachment: unknown = null
  serializeAttachment(v: unknown) {
    this.attachment = structuredClone(v)
  }
  deserializeAttachment() {
    return this.attachment
  }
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
      delete: vi.fn(async (k: string) => storage.delete(k)),
      list: vi.fn(async ({ prefix = '' }: { prefix?: string } = {}) => new Map([...storage].filter(([k]) => k.startsWith(prefix)))),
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

  const histReq = (beforeSeq: number, clientReqId?: string) =>
    JSON.stringify({ type: 'history', beforeSeq, limit: 200, ...(clientReqId ? { clientReqId } : {}) })
  const histPage = (reqId: unknown, events: CmuxEvent[], final: boolean, extra: Record<string, unknown> = {}) =>
    JSON.stringify({ type: 'transcript', sessionId: SID, events, cursor: 0, history: true, reqId, fromSeq: 100, toSeq: 299, hasMore: true, final, ...extra })

  it('older history: forwards the request, answers only the asker (echoing clientReqId), never touches the live buffer', async () => {
    const runner = await connectRunner()
    const a = view()
    const b = view()
    await hub.webSocketMessage(asWs(runner), transcript([msg(300), msg(301)], { backlog: true }))
    await hub.webSocketMessage(asWs(a), histReq(300, 'c1'))
    const req = runner.messages().at(-1)!
    expect(req).toMatchObject({ type: 'history', sessionId: SID, beforeSeq: 300, limit: 200 })
    expect(req.reqId).toMatch(/^[A-Za-z0-9_-]{8,64}$/)
    expect(req).not.toHaveProperty('clientReqId') // stays between the console and the hub
    const bBefore = b.messages().length
    await hub.webSocketMessage(asWs(runner), histPage(req.reqId, [msg(120), msg(150)], false))
    await hub.webSocketMessage(asWs(runner), histPage(req.reqId, [msg(200)], true))
    expect(a.messages().slice(-2)).toEqual([
      { type: 'history', events: [msg(120), msg(150)], fromSeq: 100, toSeq: 299, hasMore: true, final: false, clientReqId: 'c1' },
      { type: 'history', events: [msg(200)], fromSeq: 100, toSeq: 299, hasMore: true, final: true, clientReqId: 'c1' },
    ])
    expect(b.messages()).toHaveLength(bBefore) // the other viewer gets nothing
    const c = view()
    expect(c.messages()).toContainEqual({ type: 'events', events: [msg(300), msg(301)] }) // live buffer: live only
    // After the final frame a late or unknown reply is dropped.
    const aCount = a.messages().length
    await hub.webSocketMessage(asWs(runner), histPage(req.reqId, [msg(5)], true))
    await hub.webSocketMessage(asWs(runner), histPage('zzzzzzzzzz', [msg(5)], true))
    expect(a.messages()).toHaveLength(aCount)
  })

  it('older history survives hibernation: a new hub instance routes the reply by the socket attachment', async () => {
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(a), histReq(500, 'h1'))
    const req = runner.messages().at(-1)!
    // The hub is evicted and woken: a fresh instance over the same state and sockets.
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
    await hub.webSocketMessage(asWs(runner), histPage(req.reqId, [msg(400)], true))
    expect(a.messages().at(-1)).toEqual({ type: 'history', events: [msg(400)], fromSeq: 100, toSeq: 299, hasMore: true, final: true, clientReqId: 'h1' })
  })

  it('older history: a newer request replaces an older one; the old reply is dropped', async () => {
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(a), histReq(500, 'old'))
    const first = runner.messages().at(-1)!
    await hub.webSocketMessage(asWs(a), histReq(500, 'new'))
    const second = runner.messages().at(-1)!
    expect(second.reqId).not.toBe(first.reqId)
    await hub.webSocketMessage(asWs(runner), histPage(first.reqId, [msg(1)], true))
    expect(a.messages().filter((m) => m.type === 'history')).toEqual([])
    await hub.webSocketMessage(asWs(runner), histPage(second.reqId, [msg(2)], true))
    expect(a.messages().at(-1)).toMatchObject({ type: 'history', clientReqId: 'new', events: [msg(2)] })
  })

  it('older history errors at once: no runner, runner leaves mid-request, runner reconnects mid-request', async () => {
    const a = view()
    for (const bad of [{ type: 'history', beforeSeq: 0, limit: 10 }, { type: 'history', beforeSeq: 5, limit: 201 }, { type: 'history', beforeSeq: '5', limit: 1 }, { type: 'nope' }]) {
      await hub.webSocketMessage(asWs(a), JSON.stringify(bad))
    }
    expect(a.messages().filter((m) => m.type === 'history')).toEqual([])
    await hub.webSocketMessage(asWs(a), histReq(50, 'x1'))
    expect(a.messages().at(-1)).toMatchObject({ type: 'history', final: true, error: 'runner_offline', clientReqId: 'x1', events: [] })
    // Mid-request the runner reconnects (a new hello): the old request will never be answered.
    const runner = await connectRunner()
    await hub.webSocketMessage(asWs(a), histReq(50, 'x2'))
    await hub.webSocketMessage(asWs(runner), '{"type":"hello","version":"0.1.0"}')
    expect(a.messages().filter((m) => m.type === 'history').at(-1)).toMatchObject({ final: true, error: 'runner_reconnected', clientReqId: 'x2' })
    // Mid-request the runner leaves.
    await hub.webSocketMessage(asWs(a), histReq(50, 'x3'))
    runner.readyState = 3
    await hub.webSocketClose(asWs(runner), 1006, '')
    expect(a.messages().filter((m) => m.type === 'history').at(-1)).toMatchObject({ final: true, error: 'runner_offline', clientReqId: 'x3' })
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

  it('forwards every tasks snapshot, even one with the same seq', async () => {
    const runner = await connectRunner()
    const a = view()
    await hub.webSocketMessage(asWs(runner), transcript([msg(1), tasks(1)], { backlog: true }))
    // A re-sent snapshot (runner resubscribe or its 30 s refresh) keeps the seq but not the content.
    const done = tasks(1, [{ ...TASK, status: 'completed', endedAt: '2026-11-26T09:01:00Z' }])
    await hub.webSocketMessage(asWs(runner), transcript([done]))
    const got = a.messages().slice(1).flatMap((m) => m.events as CmuxEvent[]).filter((e) => e.kind === 'tasks')
    expect(got).toEqual([tasks(1), done])
  })

  it('a viewer joining with since past the snapshot still gets it (no new subscribe)', async () => {
    const runner = await connectRunner()
    view()
    await hub.webSocketMessage(asWs(runner), transcript([msg(1), msg(2), tasks(2)], { backlog: true }))
    const sent = runner.messages().length
    const late = view(SID, 2) // e.g. reconnect with since=lastSeq, or a second device
    expect(runner.messages()).toHaveLength(sent) // served by the hub alone
    expect(late.messages().slice(1)).toEqual([{ type: 'events', events: [tasks(2)] }])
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

  it('relays the slash catalog to viewers and replays it to late ones', async () => {
    const runner = await connectRunner()
    const a = view()
    const items = [
      { name: 'compact', description: '요약', source: 'builtin' },
      { name: 'superpowers:brainstorming', description: 'b', source: 'plugin', hint: '[topic]' },
      { name: 'model', description: 'm', source: 'builtin', interactive: true },
      { name: 'bad name', description: 'x', source: 'user' },
      { name: 'evil', description: 'x', source: 'root' },
      { name: 'compact', description: 'dup', source: 'user' },
    ]
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'catalog', sessionId: SID, items }))
    const want = { type: 'catalog', items: [items[0], items[1], items[2]] }
    expect(a.messages().at(-1)).toEqual(want)
    await hub.webSocketMessage(asWs(runner), transcript([msg(1)], { backlog: true }))
    const late = view()
    expect(late.messages()).toEqual([{ type: 'runner', online: true }, want, { type: 'events', events: [msg(1)] }])
    // Nobody watching: still kept (a later viewer gets it).
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'catalog', sessionId: SID2, items }))
    expect(view(SID2).messages()).toEqual([{ type: 'runner', online: true }, want])
  })

  it('catalog rate limit and pending history share one socket attachment', async () => {
    const runner = await connectRunner()
    const a = view()
    const att = () => (a as unknown as { attachment?: Record<string, unknown> }).attachment ?? {}
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'history', beforeSeq: 50, limit: 10, clientReqId: 'c1' }))
    const hist = att().hist as { reqId: string }
    expect(hist.reqId).toMatch(/^[a-f0-9]{24}$/)
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'catalog_request' }))
    expect(att()).toMatchObject({ hist: { reqId: hist.reqId, clientReqId: 'c1' }, catalogAt: now })
    // The page still finds its socket, and answering it keeps the catalog timestamp.
    await hub.webSocketMessage(asWs(runner), JSON.stringify({
      type: 'transcript', sessionId: SID, events: [], cursor: 0, history: true, reqId: hist.reqId, fromSeq: 40, toSeq: 49, hasMore: true, final: true,
    }))
    expect(a.messages().at(-1)).toMatchObject({ type: 'history', clientReqId: 'c1', final: true })
    expect(att().hist).toBeUndefined()
    expect(att().catalogAt).toBe(now)
    // After hibernation (a new hub) the limit still holds: it is on the socket.
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
    const before = runner.messages().filter((m) => m.type === 'catalog').length
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'catalog_request' }))
    expect(runner.messages().filter((m) => m.type === 'catalog')).toHaveLength(before)
  })

  it('keeps the catalog in storage: a new hub after hibernation replays it', async () => {
    const runner = await connectRunner()
    view()
    const items = [{ name: 'compact', description: '요약', source: 'builtin' }]
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'catalog', sessionId: SID, items }))
    expect(state.stored.get(`catalog:${SID}`)).toEqual(items)
    // Hibernation: the sockets stay, memory is gone.
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
    const late = view()
    await vi.waitFor(() => expect(late.messages()).toContainEqual({ type: 'catalog', items }))
  })

  it('stores at most 20 catalogs, oldest out', async () => {
    const runner = await connectRunner()
    const items = [{ name: 'clear', description: 'c', source: 'builtin' }]
    const ids = Array.from({ length: 22 }, (_, i) => `30e0516d-0000-4000-8000-${String(i).padStart(12, '0')}`)
    for (const id of ids) await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'catalog', sessionId: id, items }))
    const keys = [...state.stored.keys()].filter((k) => k.startsWith('catalog:'))
    expect(keys).toHaveLength(20)
    expect(keys).not.toContain(`catalog:${ids[0]}`)
    expect(keys).not.toContain(`catalog:${ids[1]}`)
    expect(state.stored.get('catalogOrder')).toEqual(ids.slice(2))
  })

  it('a sub-session stream: rejected when malformed, no `/` menu requests to the runner', async () => {
    const runner = await connectRunner()
    const bad = await hub.fetch(new Request(`https://hub/stream?session=${SID}.agent.../x`, { headers: { upgrade: 'websocket' } }))
    expect(bad.status).toBe(400)
    const SUB = `${SID}.agent.a0123456789abcdef`
    const v = view(SUB)
    expect(runner.messages().at(-1)).toEqual({ type: 'subscribe', sessionId: SUB })
    await hub.webSocketMessage(asWs(v), JSON.stringify({ type: 'catalog_request' }))
    expect(runner.messages().at(-1)).toEqual({ type: 'subscribe', sessionId: SUB })
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'transcript', sessionId: SUB, events: [msg(1)], cursor: 1, backlog: true }))
    expect(v.messages().at(-1)).toEqual({ type: 'events', events: [msg(1)] })
  })

  it('catalog_request: stored menu at once, a fresh one from the runner, once per 10 s per socket', async () => {
    const runner = await connectRunner()
    const a = view()
    const sent = () => runner.messages().filter((m) => m.type === 'catalog')
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'catalog_request' }))
    expect(sent()).toEqual([{ type: 'catalog', sessionId: SID }])
    expect(a.messages().filter((m) => m.type === 'catalog')).toEqual([]) // nothing stored yet
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'catalog_request' }))
    expect(sent()).toHaveLength(1) // rate-limited
    const items = [{ name: 'compact', description: '요약', source: 'builtin' }]
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'catalog', sessionId: SID, items }))
    now += 10_000
    await hub.webSocketMessage(asWs(a), JSON.stringify({ type: 'catalog_request' }))
    expect(sent()).toHaveLength(2)
    expect(a.messages().filter((m) => m.type === 'catalog')).toEqual([{ type: 'catalog', items }, { type: 'catalog', items }])
    // Another socket has its own budget; junk is ignored.
    const b = view()
    await hub.webSocketMessage(asWs(b), JSON.stringify({ type: 'catalog_request' }))
    expect(sent()).toHaveLength(3)
    await hub.webSocketMessage(asWs(b), '{"type":"catalog_request"')
    expect(sent()).toHaveLength(3)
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

// ---- remote control in the hub -------------------------------------------------

describe('RunnerHub remote control', () => {
  let state: ReturnType<typeof fakeState>
  let hub: RunnerHub
  let now: number
  const asWs = (s: FakeSocket) => s as unknown as WebSocket
  const ASK_ID = 'a1b2c3d4e5f6a1b2c3d4e5f6'
  const ask = (id = ASK_ID, ts = new Date(1_000_000).toISOString()) => ({
    type: 'permission_ask',
    askId: id,
    sessionId: SID,
    cwd: '/Users/me/git/alpha',
    tool: 'Bash',
    input: 'rm -rf build',
    reason: 'r',
    ts,
    title: '하네스',
  })

  beforeEach(() => {
    state = fakeState()
    now = 1_000_000
    hub = new RunnerHub(state as unknown as HubState, {}, () => now)
  })

  async function connectRunner(remote = { disabled: false, roots: ['~/Documents/git'] }) {
    const runner = new FakeSocket()
    await hub.acceptRunner(asWs(runner))
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'hello', version: '0.2.0', remote }))
    return runner
  }

  async function live() {
    const ws = new FakeSocket()
    await hub.acceptLive(asWs(ws))
    return ws
  }

  it('forwards a command with a reqId and returns the runner result', async () => {
    const runner = await connectRunner()
    const pending = hub.command({ type: 'send_message', sessionId: SID, text: 'hello' })
    const sent = runner.messages().at(-1)!
    expect(sent).toMatchObject({ type: 'send_message', sessionId: SID, text: 'hello' })
    expect(sent.reqId).toMatch(/^[a-f0-9]{24}$/)
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'command_result', reqId: sent.reqId, ok: false, error: 'session_ended' }))
    expect(await pending).toEqual({ ok: false, error: 'session_ended' })
    expect(commandStatus({ ok: false, error: 'session_ended' })).toBe(409)
    expect(commandStatus({ ok: false, error: 'remote_disabled' })).toBe(403)
    expect(commandStatus({ ok: false, error: 'not_runner_session' })).toBe(403)
    expect(commandStatus({ ok: false, error: 'trust_path_mismatch' })).toBe(409)
    expect(commandStatus({ ok: false, error: 'busy' })).toBe(409)
    expect(commandStatus({ ok: false, error: 'not_idle' })).toBe(409)
    expect(commandStatus({ ok: false, error: 'unknown_command' })).toBe(400)
    expect(commandStatus({ ok: false, error: 'bad_key' })).toBe(400)
    expect(commandStatus({ ok: false, error: 'rate_limited' })).toBe(429)
  })

  it('forwards send_slash and waits for its result', async () => {
    const runner = await connectRunner()
    const pending = hub.command({ type: 'send_slash', sessionId: SID, text: '/compact' })
    const sent = runner.messages().at(-1)!
    expect(sent).toMatchObject({ type: 'send_slash', sessionId: SID, text: '/compact' })
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'command_result', reqId: sent.reqId, ok: false, error: 'busy' }))
    expect(await pending).toEqual({ ok: false, error: 'busy' })
  })

  it('answers runner_offline without a runner, and fails waiting commands when it leaves', async () => {
    expect(await hub.command({ type: 'create_project', name: 'x' })).toEqual({ ok: false, error: 'runner_offline' })
    const runner = await connectRunner()
    const pending = hub.command({ type: 'create_session', projectPath: '/a', prompt: 'p' })
    runner.readyState = 3
    await hub.webSocketClose(asWs(runner), 1006, '')
    expect(await pending).toEqual({ ok: false, error: 'runner_offline' })
  })

  it('forwards attachment chunks to the runner at once and stores nothing', async () => {
    const runner = await connectRunner()
    const uploadId = 'ab'.repeat(16)
    const data = 'A'.repeat(Math.ceil((512 * 1024) / 3) * 4)
    const putsBefore = state.storage.put.mock.calls.length
    const sent = hub.command({ type: 'attach_chunk', uploadId, index: 2, data })
    const frame = runner.messages().at(-1)!
    expect(frame).toMatchObject({ type: 'attach_chunk', uploadId, index: 2, data })
    expect(JSON.stringify(frame).length).toBeLessThan(MAX_FRAME_BYTES)
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'command_result', reqId: frame.reqId, ok: true, data: { received: 3 } }))
    expect(await sent).toEqual({ ok: true, data: { received: 3 } })
    expect(state.storage.put.mock.calls.slice(putsBefore).map(([k]) => k)).not.toContainEqual(expect.stringContaining(uploadId))
    expect(JSON.stringify([...state.stored.values()])).not.toContain(data.slice(0, 64))
    const ended = hub.command({ type: 'attach_end', uploadId })
    const end = runner.messages().at(-1)!
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'command_result', reqId: end.reqId, ok: false, error: 'sha_mismatch' }))
    expect(await ended).toEqual({ ok: false, error: 'sha_mismatch' })
    expect(commandStatus({ ok: false, error: 'sha_mismatch' })).toBe(400)
    expect(commandStatus({ ok: false, error: 'bad_type' })).toBe(415)
  })

  it('times out a command the runner never answers', async () => {
    vi.useFakeTimers()
    try {
      await connectRunner()
      const pending = hub.command({ type: 'send_message', sessionId: SID, text: 'x' })
      vi.advanceTimersByTime(30_001)
      expect(await pending).toEqual({ ok: false, error: 'timeout' })
    } finally {
      vi.useRealTimers()
    }
  })

  it('stores open asks, sends them to every new live console, and drops them when closed', async () => {
    const runner = await connectRunner()
    const a = await live()
    expect(a.messages()).toEqual([
      { type: 'runner', online: true, remote: { disabled: false, roots: ['~/Documents/git'] } },
      { type: 'asks', items: [] },
    ])
    await hub.webSocketMessage(asWs(runner), JSON.stringify(ask()))
    expect(a.messages().at(-1)).toMatchObject({ type: 'ask', ask: { askId: ASK_ID, input: 'rm -rf build', title: '하네스' } })
    // The phone reconnects: it gets the open ask again.
    const b = await live()
    expect(b.messages()[1]).toMatchObject({ type: 'asks', items: [{ askId: ASK_ID }] })
    // A decision for an open ask goes to the runner; one for a closed ask does not.
    const decided = hub.command({ type: 'permission_decision', askId: ASK_ID, allow: true })
    await new Promise((r) => setTimeout(r, 0)) // the hub checks storage first
    expect(runner.messages().at(-1)).toMatchObject({ type: 'permission_decision', askId: ASK_ID, allow: true })
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'command_result', reqId: runner.messages().at(-1)!.reqId, ok: true }))
    expect(await decided).toEqual({ ok: true })
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'permission_closed', askId: ASK_ID, by: 'console' }))
    expect(b.messages().at(-1)).toEqual({ type: 'ask_closed', askId: ASK_ID, by: 'console' })
    expect(await hub.openAsks()).toEqual([])
    expect(await hub.command({ type: 'permission_decision', askId: ASK_ID, allow: true })).toEqual({ ok: false, error: 'ask_closed' })
  })

  it('closes every ask when the runner leaves, and forgets stale ones', async () => {
    const runner = await connectRunner()
    await hub.webSocketMessage(asWs(runner), JSON.stringify(ask()))
    const a = await live()
    runner.readyState = 3
    await hub.webSocketClose(asWs(runner), 1006, '')
    expect(a.messages().slice(-2)).toEqual([
      { type: 'runner', online: false, remote: { disabled: false, roots: ['~/Documents/git'] } },
      { type: 'ask_closed', askId: ASK_ID, by: 'runner_offline' },
    ])
    const again = await connectRunner()
    await hub.webSocketMessage(asWs(again), JSON.stringify(ask(ASK_ID, new Date(now).toISOString())))
    now += 136_000
    expect(await hub.openAsks()).toEqual([])
  })

  it('reports remote.disabled from status frames in snapshots and to live consoles', async () => {
    const runner = await connectRunner()
    const a = await live()
    await hub.webSocketMessage(asWs(runner), JSON.stringify({ type: 'status', remote: { disabled: true } }))
    expect(a.messages().at(-1)).toEqual({ type: 'runner', online: true, remote: { disabled: true } })
    expect((await hub.snapshot()).remote).toEqual({ disabled: true })
  })

  it('keeps projects from the runner', async () => {
    const runner = await connectRunner()
    await hub.webSocketMessage(
      asWs(runner),
      JSON.stringify({ type: 'projects', items: [{ name: 'alpha', path: '/r/alpha', branch: 'main', dirty: true, lastCommitAt: null, sessions: [SID, '../x'] }] }),
    )
    expect(await hub.projectList()).toMatchObject({
      runnerOnline: true,
      items: [{ name: 'alpha', path: '/r/alpha', branch: 'main', dirty: true, lastCommitAt: null, sessions: [SID] }],
    })
  })

  it('claims each TOTP step once', async () => {
    expect(await hub.claimTotpStep(100)).toBe(true)
    expect(await hub.claimTotpStep(100)).toBe(false)
    expect(await hub.claimTotpStep(99)).toBe(false)
    expect(await hub.claimTotpStep(101)).toBe(true)
  })

  it('live consoles do not count as session viewers', async () => {
    const runner = await connectRunner()
    const a = await live()
    a.readyState = 3
    await hub.webSocketClose(asWs(a), 1001, 'bye')
    expect(runner.messages()).toEqual([])
  })
})

describe('RunnerHub workspaces mirror', () => {
  const WS = {
    id: '11111111-0000-4000-8000-000000000001',
    ref: 'workspace:7',
    title: '하네스',
    index: 0,
    selected: true,
    pinned: false,
    cwd: '~',
    statuses: [{ key: 'claude_code', text: 'Running', icon: 'bolt.fill', color: '#4C8DFF', work: 'running' }, { key: 'BAD', text: 'x' }],
    unread: 2,
    latestNotification: { title: 'Waiting', body: 'Claude is waiting for your input', at: '2026-11-26T10:00:00Z' },
    sessions: [{ id: SID, pidExists: true, updated: 'u' }, { id: '../x', pidExists: true }],
    primarySessionId: SID,
    description: 'private',
  }

  it('validates, stores and forwards the snapshot to live consoles, and replays it on connect', async () => {
    const state = fakeState()
    const hub = new RunnerHub(state as unknown as HubState, {}, () => 1_000_000)
    const runner = new FakeSocket()
    await hub.acceptRunner(runner as unknown as WebSocket)
    await hub.webSocketMessage(runner as unknown as WebSocket, '{"type":"hello","version":"0.2.0"}')
    const live = new FakeSocket()
    await hub.acceptLive(live as unknown as WebSocket)
    await hub.webSocketMessage(runner as unknown as WebSocket, JSON.stringify({ type: 'workspaces', items: [WS, { id: 5 }] }))
    const pushed = live.messages().at(-1) as { type: string; items: Record<string, unknown>[] }
    expect(pushed.type).toBe('workspaces')
    expect(pushed.items).toHaveLength(1)
    expect(pushed.items[0]).not.toHaveProperty('description')
    expect(pushed.items[0].statuses).toEqual([WS.statuses[0]])
    expect(pushed.items[0].sessions).toEqual([{ id: SID, pidExists: true, updated: 'u' }])
    expect((await hub.workspaceList()).items).toEqual(pushed.items)
    // A fresh hub (after hibernation) serves it from storage, and a new live console gets it at once.
    const again = new RunnerHub(state as unknown as HubState, {}, () => 1_000_000)
    const late = new FakeSocket()
    await again.acceptLive(late as unknown as WebSocket)
    expect(late.messages().map((m) => m.type)).toEqual(['runner', 'asks', 'workspaces'])
  })
})
