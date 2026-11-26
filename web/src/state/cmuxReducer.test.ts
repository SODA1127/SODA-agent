import { describe, expect, it } from 'vitest'
import type { CmuxEvent } from '../api/types'
import { applyCmux, historyBefore, initialCmuxState, type CmuxAction, type CmuxChatState } from './cmuxReducer'

const m = (seq: number, text: string, role: 'user' | 'assistant' = 'assistant', sub = 0): CmuxEvent => ({
  seq,
  sub,
  kind: 'message',
  role,
  text,
})
const call = (seq: number, id: string): CmuxEvent => ({ seq, sub: 0, kind: 'tool_call', id, name: 'Bash', input: 'ls' })
const result = (seq: number, id: string, ok = true): CmuxEvent => ({ seq, sub: 0, kind: 'tool_result', id, ok, text: 'out' })

const fold = (...events: CmuxEvent[][]) =>
  events.reduce<CmuxChatState>((s, evs) => applyCmux(s, { type: 'events', events: evs }), initialCmuxState())

describe('applyCmux', () => {
  it('adds messages in order and ignores duplicates', () => {
    const s = fold([m(1, 'a', 'user'), m(3, 'b')], [m(3, 'b'), m(5, 'c')])
    expect(s.items.map((i) => i.key)).toEqual(['1.0', '3.0', '5.0'])
    expect(s.lastSeq).toBe(5)
    expect(applyCmux(s, { type: 'events', events: [m(1, 'a', 'user')] })).toBe(s)
  })

  it('sorts a late backlog before live events', () => {
    const s = fold([m(10, 'live')], [m(2, 'old'), m(4, 'older2')])
    expect(s.items.map((i) => i.seq)).toEqual([2, 4, 10])
  })

  it('pairs tool calls with results', () => {
    let s = fold([call(1, 't1')])
    expect(s.tools.t1.status).toBe('in_progress')
    s = applyCmux(s, { type: 'events', events: [result(2, 't1', false)] })
    expect(s.tools.t1).toMatchObject({ tool: 'Bash', argsPreview: 'ls', status: 'failed', output: 'out' })
    expect(s.items).toHaveLength(1) // the result updates the call card
  })

  it('shows an orphan result on its own card', () => {
    const s = fold([result(7, 'gone')])
    expect(s.items).toEqual([{ key: '7.0', seq: 7, sub: 0, kind: 'tool', callId: 'gone' }])
    expect(s.tools.gone.status).toBe('completed')
  })

  it('reset clears history but keeps the runner flag', () => {
    let s = applyCmux(fold([m(1, 'a')]), { type: 'runner', online: true })
    s = applyCmux(s, { type: 'catalog', items: [{ name: 'compact', description: 'c', source: 'builtin' }] })
    s = applyCmux(s, { type: 'reset' })
    expect(s.catalog?.map((e) => e.name)).toEqual(['compact']) // the menu survives a transcript reset
    expect(s.items).toEqual([])
    expect(s.lastSeq).toBe(0)
    expect(s.runnerOnline).toBe(true)
  })

  it('tracks runner and unavailable', () => {
    let s = applyCmux(initialCmuxState(), { type: 'runner', online: false })
    expect(s.runnerOnline).toBe(false)
    s = applyCmux(s, { type: 'unavailable', reason: 'no_transcript' })
    expect(s.unavailable).toBe('no_transcript')
    s = applyCmux(s, { type: 'events', events: [m(1, 'x')] })
    expect(s.unavailable).toBeUndefined()
  })
})

describe('cmux agent messages', () => {
  const sent = (seq: number, messageId: string, text = 'hi', from = 'SODA 콘솔'): CmuxEvent => ({
    seq,
    sub: 0,
    kind: 'message',
    role: 'user',
    text,
    via: 'cmux',
    from,
    messageId,
  })

  it('keeps via, from and the id, and shows a repeated message once', () => {
    const s = fold([sent(3, 'id-1')], [sent(9, 'id-1')], [sent(10, 'id-2', 'x', 'reviewer')])
    expect(s.items).toHaveLength(2)
    expect(s.items[0]).toMatchObject({ via: 'cmux', from: 'SODA 콘솔', messageId: 'id-1' })
    expect(s.cmuxIds).toEqual({ 'id-1': true, 'id-2': true })
    expect(s.lastSeq).toBe(10)
  })
})

describe('cmux ids across a backlog replay', () => {
  it('a replayed backlog after reset fills cmuxIds again (lower-case keys)', () => {
    const ev: CmuxEvent = { seq: 7, sub: 0, kind: 'message', role: 'user', text: 'x', via: 'cmux', from: 'SODA 콘솔', messageId: 'AbC-1' }
    let s = applyCmux(initialCmuxState(), { type: 'events', events: [ev] })
    expect(s.cmuxIds).toEqual({ 'abc-1': true })
    s = applyCmux(s, { type: 'reset' })
    s = applyCmux(s, { type: 'events', events: [ev] })
    expect(s.cmuxIds).toEqual({ 'abc-1': true })
    expect(s.items).toHaveLength(1)
  })
})

describe('applyCmux tasks snapshots', () => {
  const task = { id: 't1', kind: 'agent', description: 'Write tests', startedAt: '2026-11-26T09:00:00Z', status: 'running' } as const
  const snap = (seq: number, status: 'running' | 'completed' = 'running'): CmuxEvent => ({
    seq,
    sub: 1000,
    kind: 'tasks',
    items: [{ ...task, status }],
  })

  it('replaces the tasks with every snapshot, adds no chat item, and resets with the stream', () => {
    const s = fold([m(1, 'a'), snap(1)], [snap(3, 'completed')])
    expect(s.items.map((i) => i.key)).toEqual(['1.0'])
    expect(s.tasks).toMatchObject({ seq: 3, items: [{ status: 'completed' }] })
    expect(s.lastSeq).toBe(1) // history only
    expect(applyCmux(s, { type: 'reset' }).tasks).toBeUndefined()
  })

  it('never dedupes a snapshot by seq: a re-sent one with the same seq still replaces', () => {
    const s = fold([m(4, 'a'), snap(4)], [snap(4, 'completed')])
    expect(s.tasks?.items[0].status).toBe('completed')
    // A reconnect that starts past the snapshot (since=lastSeq) still applies it.
    expect(fold([m(9, 'x')], [snap(2)]).tasks?.items).toHaveLength(1)
  })
})

describe('older history pages', () => {
  const hist = (events: CmuxEvent[], fromSeq: number, hasMore: boolean, final = true) =>
    ({ type: 'history', events, fromSeq, toSeq: 999, hasMore, final }) as const

  it('prepends in seq order, drops duplicates, keeps lastSeq, and records where it stops', () => {
    let s = fold([m(300, 'live a'), m(305, 'live b')])
    expect(historyBefore(s)).toBe(300)
    s = applyCmux(s, { type: 'history_request' })
    expect(s.historyLoading).toBe(true)
    s = applyCmux(s, hist([m(120, 'old 1'), m(250, 'old 2')], 100, true, false))
    expect(s.historyLoading).toBe(true) // not final yet
    s = applyCmux(s, hist([m(299, 'old 3'), m(300, 'live a')], 100, true))
    expect(s.items.map((i) => i.seq)).toEqual([120, 250, 299, 300, 305])
    expect(s.lastSeq).toBe(305)
    expect(s.historyLoading).toBe(false)
    expect(s.historyFrom).toBe(100)
    expect(historyBefore(s)).toBe(100)
    s = applyCmux(s, hist([m(5, 'first')], 1, false))
    expect(s.hasMore).toBe(false)
    expect(s.items[0].seq).toBe(5)
  })

  it('cmux ids from history count for dedupe and reconcile; errors stop loading', () => {
    const cm: CmuxEvent = { seq: 50, sub: 0, kind: 'message', role: 'user', text: 'x', via: 'cmux', from: 'SODA 콘솔', messageId: 'H-1' }
    let s = fold([m(300, 'live')])
    s = applyCmux(s, hist([cm], 1, false))
    expect(s.cmuxIds).toEqual({ 'h-1': true })
    s = applyCmux(s, { type: 'events', events: [{ ...cm, seq: 310 }] }) // the same message again later
    expect(s.items.filter((i) => i.kind === 'message' && i.messageId)).toHaveLength(1)
    let t = applyCmux(fold([m(9, 'a')]), { type: 'history_request' })
    t = applyCmux(t, { type: 'history', events: [], fromSeq: 0, toSeq: 0, hasMore: true, final: true, error: 'runner_offline' })
    expect(t).toMatchObject({ historyLoading: false, historyError: 'runner_offline' })
    expect(t.hasMore).toBeUndefined()
    expect(applyCmux(t, { type: 'reset' }).historyError).toBeUndefined()
  })
})

describe('applyCmux tasks and history', () => {
  it('an older history page never replaces the current tasks', () => {
    const now: CmuxEvent = { seq: 50, sub: 1000, kind: 'tasks', items: [] }
    const old: CmuxEvent = {
      seq: 5,
      sub: 1000,
      kind: 'tasks',
      items: [{ id: 't', kind: 'agent', description: 'old', startedAt: '2026-11-26T09:00:00Z', status: 'running' }],
    }
    const s = fold([m(50, 'x'), now])
    const after = applyCmux(s, { type: 'history', events: [m(5, 'y'), old], fromSeq: 1, toSeq: 49, hasMore: false, final: true })
    expect(after.tasks?.items).toEqual([])
    expect(after.items.map((i) => i.seq)).toEqual([5, 50])
  })
})

describe('older history: request ids, timeouts, reconnects', () => {
  const page = (clientReqId: string | undefined, extra: Partial<Extract<CmuxAction, { type: 'history' }>> = {}): CmuxAction => ({
    type: 'history',
    events: [m(50, 'old')],
    fromSeq: 40,
    toSeq: 99,
    hasMore: true,
    final: true,
    ...(clientReqId ? { clientReqId } : {}),
    ...extra,
  })

  it('only the reply to the current request ends loading; an older reply still adds its events', () => {
    let s = applyCmux(fold([m(100, 'live')]), { type: 'history_request', clientReqId: 'a' })
    s = applyCmux(s, { type: 'history_request', clientReqId: 'b' }) // replaced (retry)
    s = applyCmux(s, page('a'))
    expect(s.historyLoading).toBe(true)
    expect(s.items.map((i) => i.seq)).toEqual([50, 100])
    s = applyCmux(s, page('b', { events: [m(45, 'older')] }))
    expect(s).toMatchObject({ historyLoading: false, historyReq: undefined, historyFrom: 40, hasMore: true })
    // A reply without an id (older hub) is taken as the current one.
    let t = applyCmux(fold([m(100, 'x')]), { type: 'history_request', clientReqId: 'c' })
    t = applyCmux(t, page(undefined))
    expect(t.historyLoading).toBe(false)
  })

  it('a timeout ends only its own request; a reconnect clears a stale spinner without an error', () => {
    let s = applyCmux(fold([m(100, 'x')]), { type: 'history_request', clientReqId: 'a' })
    expect(applyCmux(s, { type: 'history_failed', error: 'timeout', clientReqId: 'old' })).toBe(s)
    const failed = applyCmux(s, { type: 'history_failed', error: 'timeout', clientReqId: 'a' })
    expect(failed).toMatchObject({ historyLoading: false, historyError: 'timeout' })
    s = applyCmux(s, { type: 'history_reset' })
    expect(s).toMatchObject({ historyLoading: false, historyReq: undefined })
    expect(s.historyError).toBeUndefined()
    // An error reply for the current request.
    s = applyCmux(applyCmux(s, { type: 'history_request', clientReqId: 'd' }), page('d', { events: [], error: 'runner_reconnected' }))
    expect(s).toMatchObject({ historyLoading: false, historyError: 'runner_reconnected' })
  })
})

describe('one bubble per cmux message across delivery paths', () => {
  const ev = (seq: number, sub = 0): CmuxEvent => ({ seq, sub, kind: 'message', role: 'user', text: 'q', via: 'cmux', from: 'SODA 콘솔', messageId: 'CE62045D-1' })
  it('queued_command, hook context and a Stop-hook line with one id give one bubble, live or from history', () => {
    let s = fold([ev(5738)], [ev(5740, 1)])
    expect(s.items.filter((i) => i.kind === 'message')).toHaveLength(1)
    // An older delivery line of the same message comes in with history: still one.
    s = applyCmux(s, { type: 'history', events: [ev(5714, 1)], fromSeq: 5600, toSeq: 5737, hasMore: true, final: true })
    expect(s.items.filter((i) => i.kind === 'message')).toHaveLength(1)
    expect(s.cmuxIds).toEqual({ 'ce62045d-1': true })
  })
})
