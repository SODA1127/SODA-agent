import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { SprintEvent } from '../types'
import { MockApi } from './MockApi'
import { SCENARIO_IDS, type ScenarioId } from './scenarios'

let api: MockApi

beforeEach(() => {
  vi.useFakeTimers()
})
afterEach(() => {
  api?.dispose()
  vi.useRealTimers()
})

async function flush(ms = 0) {
  await vi.advanceTimersByTimeAsync(ms)
}

/** Fresh mock (seeded data, no live runs) plus one created sprint on `scenario`. */
async function start(scenario: ScenarioId, opts: { permissionTimeoutMs?: number } = {}) {
  api = new MockApi({ speed: 10, latency: 0, autoStart: false, ...opts })
  api.setNextScenario(scenario)
  const p = api.createSprint({
    projectId: 'soda-agent',
    skill: 'general',
    goal: 'test goal',
    profile: 'workspace-write',
    backend: 'lm_studio',
  })
  await flush()
  const { sprintId } = await p
  const events: SprintEvent[] = []
  api.subscribe(sprintId, 0, (e) => events.push(e))
  return { sprintId, events }
}

async function runUntil(events: SprintEvent[], pred: (e: SprintEvent) => boolean, maxMs = 200_000) {
  for (let t = 0; t < maxMs; t += 50) {
    if (events.some(pred)) return
    await flush(50)
  }
  throw new Error('condition not reached')
}


describe('MockApi seed', () => {
  it('lists projects with their last sprint', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const p = api.listProjects()
    await flush()
    const projects = await p
    expect(projects.length).toBeGreaterThanOrEqual(4)
    const briefing = projects.find((x) => x.id === 'briefing-web')
    expect(briefing?.lastSprint?.state).toBe('done')
    expect(projects.find((x) => x.id === 'android-wallet')?.lastSprint).toBeUndefined()
  })

  it('has finished sprints in every final state with a replayable history', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const all = []
    for (const id of ['briefing-web', 'users-api', 'schedule-bot', 'soda-agent']) {
      const p = api.listSprints(id)
      await flush()
      all.push(...(await p))
    }
    const states = new Set(all.map((s) => s.state))
    expect(states).toEqual(new Set(['done', 'failed', 'cancelled', 'running']))
    const failed = all.find((s) => s.state === 'failed')!
    expect(failed.branch).toBeUndefined()
    const events: SprintEvent[] = []
    api.subscribe(failed.id, 0, (e) => events.push(e))
    await flush()
    expect(events.at(-1)).toMatchObject({ type: 'done', state: 'failed', stopReason: 'max_attempts' })
    expect(events.map((e) => e.seq)).toEqual(events.map((_, i) => i + 1))
  })

  it('rejects the full profile for remote sprints', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const p = api.createSprint({ projectId: 'soda-agent', skill: 'devops', goal: 'x', profile: 'full', backend: 'claude' })
    const assertion = expect(p).rejects.toMatchObject({ status: 400 })
    await flush()
    await assertion
  })

  it('rotates through all five scenarios', () => {
    expect(SCENARIO_IDS).toEqual(['success', 'retry', 'permission', 'cancel', 'handoff'])
  })
})

describe('MockApi scenarios', () => {
  it('success: plays phases in order and ends done with a diff', async () => {
    const { sprintId, events } = await start('success')
    await runUntil(events, (e) => e.type === 'done')
    const phases = events.flatMap((e) => (e.type === 'phase' ? [e.phase] : []))
    expect(phases).toEqual(['planning', 'guiding', 'generating', 'evaluating'])
    expect(events.at(-1)).toMatchObject({ type: 'done', state: 'done' })
    const d = api.getSprint(sprintId)
    const diff = api.getDiff(sprintId)
    await flush()
    expect(await d).toMatchObject({ state: 'done', attempts: 1, branch: `soda/${sprintId}` })
    expect((await d).result?.diffStat.files).toBe(2)
    expect(await diff).toHaveLength(2)
  })

  it('retry: fails a sensor on attempt 1 then passes on attempt 2', async () => {
    const { sprintId, events } = await start('retry')
    await runUntil(events, (e) => e.type === 'done')
    const sensors = events.flatMap((e) => (e.type === 'sensor' ? [e.passed] : []))
    expect(sensors[0]).toBe(false)
    expect(sensors.at(-1)).toBe(true)
    const d = api.getSprint(sprintId)
    await flush()
    expect((await d).attempts).toBe(2)
  })

  it('permission: waits for a decision; allow continues and the tool completes', async () => {
    const { events } = await start('permission')
    await runUntil(events, (e) => e.type === 'permission_ask')
    const ask = events.find((e) => e.type === 'permission_ask')!
    const countBefore = events.length
    await flush(60_000)
    expect(events.length).toBe(countBefore) // paused
    if (ask.type !== 'permission_ask') throw new Error()
    const p = api.decidePermission(ask.askId, 'allow')
    await flush()
    await p
    await runUntil(events, (e) => e.type === 'done')
    expect(events.find((e) => e.type === 'permission_resolved')).toMatchObject({ decision: 'allow', by: 'user' })
    expect(events.find((e) => e.type === 'tool_update' && e.callId === 'p2')).toMatchObject({ status: 'completed' })
    expect(events.at(-1)).toMatchObject({ type: 'done', state: 'done' })
  })

  it('permission: deny takes the other branch', async () => {
    const { events } = await start('permission')
    await runUntil(events, (e) => e.type === 'permission_ask')
    const ask = events.find((e) => e.type === 'permission_ask')!
    if (ask.type !== 'permission_ask') throw new Error()
    const p = api.decidePermission(ask.askId, 'deny')
    await flush()
    await p
    await runUntil(events, (e) => e.type === 'done')
    expect(events.find((e) => e.type === 'tool_update' && e.callId === 'p2')).toMatchObject({ status: 'failed' })
    expect(events.some((e) => e.type === 'message' && e.text.includes('거부'))).toBe(true)
  })

  it('permission: a second decision on the same ask is rejected', async () => {
    const { events } = await start('permission')
    await runUntil(events, (e) => e.type === 'permission_ask')
    const ask = events.find((e) => e.type === 'permission_ask')!
    if (ask.type !== 'permission_ask') throw new Error()
    const first = api.decidePermission(ask.askId, 'allow')
    await flush()
    await first
    const second = api.decidePermission(ask.askId, 'deny')
    const assertion = expect(second).rejects.toMatchObject({ status: 409 })
    await flush()
    await assertion
  })

  it('permission: no answer → denied by timeout', async () => {
    const { events } = await start('permission', { permissionTimeoutMs: 120_000 })
    await runUntil(events, (e) => e.type === 'permission_ask')
    await flush(120_000)
    expect(events.find((e) => e.type === 'permission_resolved')).toMatchObject({ decision: 'deny', by: 'timeout' })
  })

  it('cancel scenario ends cancelled on its own and clears the branch', async () => {
    const { sprintId, events } = await start('cancel')
    await runUntil(events, (e) => e.type === 'done')
    expect(events.at(-1)).toMatchObject({ type: 'done', state: 'cancelled', stopReason: 'user_cancelled' })
    const d = api.getSprint(sprintId)
    await flush()
    expect((await d).branch).toBeUndefined()
  })

  it('cancelSprint stops a running scenario now, fails open tool calls, and denies a waiting ask', async () => {
    const { sprintId, events } = await start('permission')
    await runUntil(events, (e) => e.type === 'permission_ask')
    const p = api.cancelSprint(sprintId)
    await flush()
    await p
    const tail = events.slice(-4)
    expect(tail[0]).toMatchObject({ type: 'permission_resolved', decision: 'deny', by: 'policy' })
    expect(tail[1]).toMatchObject({ type: 'tool_update', callId: 'p2', status: 'failed' })
    expect(tail[3]).toMatchObject({ type: 'done', state: 'cancelled' })
    const n = events.length
    await flush(100_000)
    expect(events.length).toBe(n) // nothing after cancel
    const again = api.cancelSprint(sprintId)
    const assertion = expect(again).rejects.toMatchObject({ status: 409 })
    await flush()
    await assertion
  })

  it('handoff: emits two handoff markers', async () => {
    const { events } = await start('handoff')
    await runUntil(events, (e) => e.type === 'done')
    expect(events.filter((e) => e.type === 'handoff').map((e) => (e.type === 'handoff' ? e.count : 0))).toEqual([1, 2])
  })
})

describe('MockApi subscribe', () => {
  it('replays only events after `since`, then streams live ones', async () => {
    const { sprintId, events } = await start('success')
    await runUntil(events, (e) => e.seq >= 5)
    const late: SprintEvent[] = []
    api.subscribe(sprintId, 3, (e) => late.push(e))
    await flush()
    expect(late[0].seq).toBe(4)
    await runUntil(events, (e) => e.type === 'done')
    expect(late.at(-1)?.seq).toBe(events.at(-1)?.seq)
  })

  it('reports status and stops after unsubscribe', async () => {
    const { sprintId, events } = await start('success')
    const statuses: string[] = []
    const got: SprintEvent[] = []
    const off = api.subscribe(sprintId, 0, (e) => got.push(e), (s) => statuses.push(s))
    await flush()
    expect(statuses).toEqual(['connecting', 'open'])
    off()
    const n = got.length
    await runUntil(events, (e) => e.type === 'done')
    expect(got.length).toBe(n)
  })

  it('simulateDisconnect closes streams and refuses reconnects until it is over', async () => {
    const { sprintId } = await start('handoff')
    const statuses: string[] = []
    api.subscribe(sprintId, 0, () => {}, (s) => statuses.push(s))
    await flush()
    api.simulateDisconnect(1000)
    expect(statuses.at(-1)).toBe('closed')
    const retry: string[] = []
    api.subscribe(sprintId, 0, () => {}, (s) => retry.push(s))
    await flush()
    expect(retry).toEqual(['connecting', 'closed'])
    await flush(1000)
    const ok: string[] = []
    api.subscribe(sprintId, 0, () => {}, (s) => ok.push(s))
    await flush()
    expect(ok).toEqual(['connecting', 'open'])
  })
})

describe('mock remote control', () => {
  const now = () => Date.now()

  it('a sent message comes back in the transcript with the same cmux id; failures are simulated', async () => {
    api = new MockApi({ latency: 0, autoStart: false, now, speed: 100, stepUpActive: true, cmuxSendFailures: 1 })
    const { MOCK_CMUX_IDS } = await import('./cmux')
    await expect(api.sendCmuxMessage(MOCK_CMUX_IDS.web, 'first')).rejects.toMatchObject({ code: 'cmux_failed' })
    const events: unknown[] = []
    const unsub = api.subscribeCmux(MOCK_CMUX_IDS.web, 0, (m) => {
      if (m.type === 'events') events.push(...m.events)
    })
    const { messageId } = await api.sendCmuxMessage(MOCK_CMUX_IDS.web, 'second')
    await vi.waitFor(() =>
      expect(events).toContainEqual(expect.objectContaining({ kind: 'message', role: 'user', text: 'second', via: 'cmux', from: 'SODA 콘솔', messageId })),
    )
    unsub()
  })

  it('every write needs the step-up; codes work once; lock ends it', async () => {
    api = new MockApi({ latency: 0, autoStart: false, now })
    const { MOCK_CMUX_IDS, MOCK_ROOT } = await import('./cmux')
    const writes = [
      () => api.sendCmuxMessage(MOCK_CMUX_IDS.web, 'hi'),
      () => api.createCmuxSession({ projectPath: `${MOCK_ROOT}/users-api`, prompt: 'x' }),
      () => api.createProject({ name: 'new-one' }),
      () => api.decideCmuxPermission('a'.repeat(24), 'allow'),
    ]
    for (const w of writes) await expect(w()).rejects.toMatchObject({ status: 401, code: 'stepup_required' })
    await expect(api.verifyStepUp('000000')).rejects.toMatchObject({ code: 'invalid_code' })
    expect(await api.verifyStepUp('424242')).toMatchObject({ active: true })
    await expect(api.verifyStepUp('424242')).rejects.toMatchObject({ code: 'code_reused' })
    const sent = await api.sendCmuxMessage(MOCK_CMUX_IDS.web, 'hi')
    expect(sent.messageId).toMatch(/^[0-9a-f-]{36}$/)
    expect(['queued', 'delivered']).toContain(sent.state)
    await expect(api.sendCmuxMessage(MOCK_CMUX_IDS.ended, 'hi')).rejects.toMatchObject({ code: 'session_ended' })
    await expect(api.createProject({ name: 'briefing-web' })).rejects.toMatchObject({ code: 'exists' })
    await expect(api.createCmuxSession({ projectPath: '/etc', prompt: 'x' })).rejects.toMatchObject({ code: 'outside_roots' })
    await api.lockStepUp()
    expect(await api.getStepUp()).toMatchObject({ active: false, expiresAt: null })
  })

  it('a new session raises an ask; the live stream replays open asks and the ask times out', async () => {
    api = new MockApi({ latency: 0, autoStart: false, speed: 10, stepUpActive: true, permissionTimeoutMs: 5_000, now })
    const { MOCK_ROOT } = await import('./cmux')
    const created = await api.createCmuxSession({ projectPath: `${MOCK_ROOT}/schedule-bot`, prompt: '알림 시간 고쳐' })
    expect(created).toMatchObject({ cwd: `${MOCK_ROOT}/schedule-bot`, title: 'schedule-bot' })
    await flush(1000)
    const frames: unknown[] = []
    api.subscribeCmuxLive((m) => frames.push(m))
    await flush(0)
    expect(frames[1]).toMatchObject({ type: 'asks', items: [{ sessionId: created.sessionId, tool: 'Bash' }] })
    await flush(5_000)
    expect(frames.at(-1)).toMatchObject({ type: 'ask_closed', by: 'timeout' })
  })
})
