import { describe, expect, it } from 'vitest'
import type { SprintEvent, SprintEventBody } from '../api/types'
import {
  applyEvent,
  applyEvents,
  initialSprintState,
  latestSensors,
  pendingAsks,
  type SprintViewState,
} from './sprintReducer'

const SID = 'sp-1'
let seq = 0
function ev(body: SprintEventBody, opts: { seq?: number; sprintId?: string; ts?: string } = {}): SprintEvent {
  const s = opts.seq ?? ++seq
  return {
    ...body,
    seq: s,
    ts: opts.ts ?? new Date(Date.UTC(2026, 10, 26, 9, 0, s)).toISOString(),
    sprintId: opts.sprintId ?? SID,
  } as SprintEvent
}
function fresh(): SprintViewState {
  seq = 0
  return initialSprintState(SID)
}

describe('applyEvent', () => {
  it('starts empty and running', () => {
    const s = fresh()
    expect(s.lastSeq).toBe(0)
    expect(s.state).toBe('running')
    expect(s.items).toEqual([])
  })

  it('tracks phase, attempt and rounds', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'phase', phase: 'planning', attempt: 1 }))
    s = applyEvent(s, ev({ type: 'phase', phase: 'generating', attempt: 1 }))
    s = applyEvent(s, ev({ type: 'phase', phase: 'guiding', attempt: 2 }))
    expect(s.phase).toBe('guiding')
    expect(s.attempt).toBe(2)
    expect(s.rounds.map((r) => [r.attempt, r.phases])).toEqual([
      [1, ['planning', 'generating']],
      [2, ['guiding']],
    ])
    expect(s.items.filter((i) => i.kind === 'phase')).toHaveLength(3)
  })

  it('ignores a duplicate seq and returns the same object', () => {
    let s = fresh()
    const e = ev({ type: 'message', text: 'hello' })
    s = applyEvent(s, e)
    const again = applyEvent(s, e)
    expect(again).toBe(s)
    expect(again.items).toHaveLength(1)
  })

  it('ignores stale events with a lower seq (replay overlap after reconnect)', () => {
    let s = fresh()
    s = applyEvents(s, [ev({ type: 'message', text: 'a' }), ev({ type: 'message', text: 'b' }), ev({ type: 'message', text: 'c' })])
    const replay = [ev({ type: 'message', text: 'b' }, { seq: 2 }), ev({ type: 'message', text: 'c' }, { seq: 3 })]
    const after = applyEvents(s, replay)
    expect(after).toBe(s)
    expect(after.items.map((i) => (i.kind === 'message' ? i.text : ''))).toEqual(['a', 'b', 'c'])
  })

  it('ignores events for another sprint', () => {
    const s = fresh()
    const next = applyEvent(s, ev({ type: 'message', text: 'x' }, { sprintId: 'other' }))
    expect(next).toBe(s)
  })

  it('does not mutate the previous state', () => {
    const s0 = fresh()
    const frozen = JSON.stringify(s0)
    const s1 = applyEvent(s0, ev({ type: 'tool_call', callId: 'c1', tool: 'rg', argsPreview: 'rg foo' }))
    applyEvent(s1, ev({ type: 'tool_update', callId: 'c1', status: 'completed', output: 'ok' }))
    expect(JSON.stringify(s0)).toBe(frozen)
    expect(s1.tools.c1.status).toBe('in_progress')
  })

  it('creates a tool call and updates it in place', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'phase', phase: 'generating', attempt: 1 }))
    s = applyEvent(s, ev({ type: 'tool_call', callId: 'c1', tool: 'shell', argsPreview: 'npm test' }))
    s = applyEvent(s, ev({ type: 'tool_update', callId: 'c1', status: 'completed', output: '1 passed' }))
    expect(s.tools.c1).toMatchObject({ tool: 'shell', status: 'completed', output: '1 passed' })
    expect(s.items.filter((i) => i.kind === 'tool')).toHaveLength(1)
    expect(s.rounds[0].toolCalls).toBe(1)
  })

  it('keeps earlier output when an update has none', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'tool_call', callId: 'c1', tool: 'shell', argsPreview: 'x' }))
    s = applyEvent(s, ev({ type: 'tool_update', callId: 'c1', status: 'in_progress', output: 'partial' }))
    s = applyEvent(s, ev({ type: 'tool_update', callId: 'c1', status: 'completed' }))
    expect(s.tools.c1.output).toBe('partial')
  })

  it('handles a tool_update whose call came before `since`', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'tool_update', callId: 'old', status: 'failed', output: 'boom' }, { seq: 10 }))
    expect(s.tools.old).toMatchObject({ tool: 'unknown', status: 'failed', output: 'boom' })
    expect(s.items).toHaveLength(1)
  })

  it('tracks permission asks and resolutions', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'permission_ask', askId: 'a1', tool: 'shell', argsPreview: 'npm i zod', reason: 'install' }))
    expect(pendingAsks(s).map((a) => a.askId)).toEqual(['a1'])
    expect(pendingAsks(s)[0].sprintId).toBe(SID)
    s = applyEvent(s, ev({ type: 'permission_resolved', askId: 'a1', decision: 'allow', by: 'user' }))
    expect(pendingAsks(s)).toEqual([])
    expect(s.asks.a1.resolved).toEqual({ decision: 'allow', by: 'user' })
    expect(s.items.filter((i) => i.kind === 'permission')).toHaveLength(1)
  })

  it('records a timeout denial', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'permission_ask', askId: 'a1', tool: 'shell', argsPreview: 'curl x', reason: 'net' }))
    s = applyEvent(s, ev({ type: 'permission_resolved', askId: 'a1', decision: 'deny', by: 'timeout' }))
    expect(s.asks.a1.resolved).toEqual({ decision: 'deny', by: 'timeout' })
  })

  it('orders pending asks oldest first', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'permission_ask', askId: 'b', tool: 't', argsPreview: '', reason: '' }, { ts: '2026-11-26T10:00:05.000Z' }))
    s = applyEvent(s, ev({ type: 'permission_ask', askId: 'a', tool: 't', argsPreview: '', reason: '' }, { ts: '2026-11-26T10:00:01.000Z' }))
    expect(pendingAsks(s).map((a) => a.askId)).toEqual(['a', 'b'])
  })

  it('drops pending asks once the sprint is done', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'permission_ask', askId: 'a1', tool: 'shell', argsPreview: 'x', reason: 'y' }))
    s = applyEvent(s, ev({ type: 'done', state: 'cancelled', stopReason: 'user_cancelled' }))
    expect(pendingAsks(s)).toEqual([])
    expect(s.state).toBe('cancelled')
    expect(s.stopReason).toBe('user_cancelled')
  })

  it('counts handoffs', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'handoff', count: 1 }))
    s = applyEvent(s, ev({ type: 'handoff', count: 2 }))
    expect(s.handoffs).toBe(2)
    expect(s.items.filter((i) => i.kind === 'handoff')).toHaveLength(2)
  })

  it('attaches sensors to the current attempt', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'phase', phase: 'evaluating', attempt: 1 }))
    s = applyEvent(s, ev({ type: 'sensor', name: 'verify', passed: false, evidence: 'exit 1' }))
    s = applyEvent(s, ev({ type: 'phase', phase: 'evaluating', attempt: 2 }))
    s = applyEvent(s, ev({ type: 'sensor', name: 'verify', passed: true }))
    s = applyEvent(s, ev({ type: 'sensor', name: 'diff not empty', passed: true }))
    expect(s.rounds[0].sensors.map((x) => x.passed)).toEqual([false])
    expect(s.rounds[1].sensors).toHaveLength(2)
    expect(latestSensors(s).map((x) => x.name)).toEqual(['verify', 'diff not empty'])
    const sensorItem = s.items.find((i) => i.kind === 'sensor')
    expect(sensorItem && sensorItem.kind === 'sensor' && s.sensors[sensorItem.index].evidence).toBe('exit 1')
  })

  it('marks the final state on done', () => {
    let s = fresh()
    s = applyEvent(s, ev({ type: 'done', state: 'failed', stopReason: 'max_attempts' }))
    expect(s.state).toBe('failed')
    expect(s.items.at(-1)).toMatchObject({ kind: 'done', state: 'failed', stopReason: 'max_attempts' })
  })

  it('folds a full retry scenario', () => {
    let s = fresh()
    s = applyEvents(s, [
      ev({ type: 'phase', phase: 'planning', attempt: 1 }),
      ev({ type: 'phase', phase: 'generating', attempt: 1 }),
      ev({ type: 'tool_call', callId: 'a', tool: 'shell', argsPreview: 'pytest' }),
      ev({ type: 'tool_update', callId: 'a', status: 'failed' }),
      ev({ type: 'phase', phase: 'evaluating', attempt: 1 }),
      ev({ type: 'sensor', name: 'verify', passed: false }),
      ev({ type: 'phase', phase: 'guiding', attempt: 2 }),
      ev({ type: 'phase', phase: 'generating', attempt: 2 }),
      ev({ type: 'tool_call', callId: 'b', tool: 'shell', argsPreview: 'pytest' }),
      ev({ type: 'tool_update', callId: 'b', status: 'completed' }),
      ev({ type: 'phase', phase: 'evaluating', attempt: 2 }),
      ev({ type: 'sensor', name: 'verify', passed: true }),
      ev({ type: 'done', state: 'done', stopReason: 'evaluator_passed' }),
    ])
    expect(s.state).toBe('done')
    expect(s.lastSeq).toBe(13)
    expect(s.rounds.map((r) => r.toolCalls)).toEqual([1, 1])
    expect(s.tools.a.status).toBe('failed')
    expect(s.tools.b.status).toBe('completed')
  })
})
