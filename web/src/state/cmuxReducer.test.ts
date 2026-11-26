import { describe, expect, it } from 'vitest'
import type { CmuxEvent } from '../api/types'
import { applyCmux, initialCmuxState, type CmuxChatState } from './cmuxReducer'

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
    s = applyCmux(s, { type: 'reset' })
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
