import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../api/mock/MockApi'
import { StreamHub } from './streamHub'

let api: MockApi
let hub: StreamHub

beforeEach(() => vi.useFakeTimers())
afterEach(() => {
  hub?.dispose()
  api?.dispose()
  vi.useRealTimers()
})

async function newSprint(scenario: 'success' | 'permission' | 'handoff') {
  api.setNextScenario(scenario)
  const p = api.createSprint({ projectId: 'soda-agent', skill: 'general', goal: 'g', profile: 'workspace-write', backend: 'claude' })
  await vi.advanceTimersByTimeAsync(0)
  return (await p).sprintId
}

describe('StreamHub', () => {
  it('folds a stream into view state and stops at done', async () => {
    api = new MockApi({ speed: 10, latency: 0, autoStart: false })
    hub = new StreamHub(api)
    const id = await newSprint('success')
    hub.ensure(id)
    await vi.advanceTimersByTimeAsync(30_000)
    const s = hub.get(id)!
    expect(s.state).toBe('done')
    expect(hub.statusOf(id)).toBe('closed')
    expect(hub.disconnected).toBe(false)
  })

  it('reconnects with since=lastSeq after a drop without duplicating events', async () => {
    api = new MockApi({ speed: 1, latency: 0, autoStart: false })
    const seen: number[] = []
    hub = new StreamHub(api, { onEvent: (e) => seen.push(e.seq), backoff: () => 500 })
    const id = await newSprint('handoff')
    hub.ensure(id)
    await vi.advanceTimersByTimeAsync(6000)
    const before = hub.get(id)!.lastSeq
    expect(before).toBeGreaterThan(0)

    api.simulateDisconnect(2000)
    expect(hub.disconnected).toBe(true)
    await vi.advanceTimersByTimeAsync(3000)
    expect(hub.statusOf(id)).toBe('open')
    expect(hub.disconnected).toBe(false)

    await vi.advanceTimersByTimeAsync(120_000)
    const s = hub.get(id)!
    expect(s.state).toBe('done')
    // Every seq applied exactly once, in order.
    expect(seen).toEqual(seen.map((_, i) => i + 1))
    expect(s.handoffs).toBe(2)
  })

  it('collects pending asks across sprints', async () => {
    api = new MockApi({ speed: 10, latency: 0, autoStart: false })
    hub = new StreamHub(api)
    const a = await newSprint('permission')
    const b = await newSprint('permission')
    hub.ensure(a)
    hub.ensure(b)
    await vi.advanceTimersByTimeAsync(5_000)
    expect(hub.pendingAsks.map((x) => x.sprintId).sort()).toEqual([a, b].sort())
    const p = api.decidePermission(hub.pendingAsks[0].askId, 'allow')
    await vi.advanceTimersByTimeAsync(0)
    await p
    expect(hub.pendingAsks).toHaveLength(1)
  })

  it('notifies listeners and bumps version on updates', async () => {
    api = new MockApi({ speed: 10, latency: 0, autoStart: false })
    hub = new StreamHub(api)
    const listener = vi.fn()
    hub.subscribe(listener)
    const id = await newSprint('success')
    const v0 = hub.version
    hub.ensure(id)
    await vi.advanceTimersByTimeAsync(1000)
    expect(hub.version).toBeGreaterThan(v0)
    expect(listener).toHaveBeenCalled()
  })
})
