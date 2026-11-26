import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { CompositeApi, createApi, HttpApi, MockApi, mockCmux, mockSprints } from '.'
import { MOCK_CMUX_IDS } from './mock/cmux'
import type { CmuxStreamMessage, ConnectionStatus } from './types'

describe('MockApi cmux', () => {
  let api: MockApi
  afterEach(() => api.dispose())

  it('lists synthetic sessions and replays history after since', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const list = await api.listCmuxSessions()
    expect(list.runnerOnline).toBe(true)
    expect(list.items.length).toBeGreaterThanOrEqual(4)
    const got: CmuxStreamMessage[] = []
    const statuses: ConnectionStatus[] = []
    api.subscribeCmux(MOCK_CMUX_IDS.web, 0, (m) => got.push(m), (s) => statuses.push(s))
    await new Promise((r) => setTimeout(r, 5))
    expect(statuses).toEqual(['connecting', 'open'])
    expect(got[0]).toEqual({ type: 'runner', online: true })
    const events = got[1].type === 'events' ? got[1].events : []
    expect(events.some((e) => e.kind === 'tool_result' && !e.ok)).toBe(true)
    const mid = events[4].seq
    const later: CmuxStreamMessage[] = []
    api.subscribeCmux(MOCK_CMUX_IDS.web, mid, (m) => later.push(m))
    await new Promise((r) => setTimeout(r, 5))
    expect(later[1].type === 'events' && later[1].events.every((e) => e.seq > mid)).toBe(true)
  })

  it('plays the live script and drops streams on simulated disconnect', async () => {
    vi.useFakeTimers()
    try {
      api = new MockApi({ latency: 0, speed: 10 })
      const got: CmuxStreamMessage[] = []
      const statuses: ConnectionStatus[] = []
      api.subscribeCmux(MOCK_CMUX_IDS.live, 0, (m) => got.push(m), (s) => statuses.push(s))
      await vi.advanceTimersByTimeAsync(5)
      const before = got.length
      await vi.advanceTimersByTimeAsync(2000)
      expect(got.length).toBeGreaterThan(before)
      api.simulateDisconnect(1000)
      expect(statuses.at(-1)).toBe('closed')
    } finally {
      vi.useRealTimers()
    }
  })

  it('can pretend the runner is offline', async () => {
    api = new MockApi({ latency: 0, autoStart: false, cmuxRunnerOnline: false })
    expect((await api.listCmuxSessions()).runnerOnline).toBe(false)
  })
})

describe('createApi', () => {
  it('defaults to mock for both in tests', () => {
    const api = createApi('')
    expect(api).toBeInstanceOf(MockApi)
    expect([api.kind, api.cmuxKind]).toEqual(['mock', 'mock'])
    ;(api as MockApi).dispose()
  })

  it('?cmux=http pairs HttpApi for cmux with MockApi for sprints', () => {
    const api = createApi('?cmux=http')
    expect(api).toBeInstanceOf(CompositeApi)
    expect([api.kind, api.cmuxKind]).toEqual(['mock', 'http'])
    expect(mockSprints(api)).toBeInstanceOf(MockApi)
    expect(mockCmux(api)).toBeUndefined()
    mockSprints(api)!.dispose()
  })

  it('?mock=1 wins over everything', () => {
    const api = createApi('?cmux=http&mock=1')
    expect(api.cmuxKind).toBe('mock')
    ;(api as MockApi).dispose()
  })
})

class FakeWebSocket {
  static instances: FakeWebSocket[] = []
  static readonly OPEN = 1
  readyState = 0
  sent: string[] = []
  onopen?: () => void
  onmessage?: (m: { data: string }) => void
  onclose?: () => void
  closed = false
  constructor(readonly url: URL) {
    FakeWebSocket.instances.push(this)
  }
  send(s: string) {
    this.sent.push(s)
  }
  close() {
    this.closed = true
  }
  open() {
    this.readyState = 1
    this.onopen?.()
  }
}

describe('HttpApi cmux', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('GETs the session list with the cookie', async () => {
    const fetchMock = vi.fn(async () => new Response(JSON.stringify({ runnerOnline: false, lastSeen: null, items: [] })))
    vi.stubGlobal('fetch', fetchMock)
    const list = await new HttpApi('https://console.example').listCmuxSessions()
    expect(list).toEqual({ runnerOnline: false, lastSeen: null, items: [] })
    expect(fetchMock).toHaveBeenCalledWith('https://console.example/api/cmux/sessions', expect.objectContaining({ method: 'GET', credentials: 'same-origin' }))
  })

  it('opens wss with since, relays frames, pings, and reports closes', () => {
    vi.useFakeTimers()
    try {
      const got: CmuxStreamMessage[] = []
      const statuses: ConnectionStatus[] = []
      const stop = new HttpApi('https://console.example').subscribeCmux('abc-12345678', 42, (m) => got.push(m), (s) => statuses.push(s))
      const ws = FakeWebSocket.instances[0]
      expect(ws.url.toString()).toBe('wss://console.example/api/cmux/sessions/abc-12345678/stream?since=42')
      ws.open()
      ws.onmessage?.({ data: '{"type":"runner","online":true}' })
      ws.onmessage?.({ data: '{"type":"pong"}' })
      ws.onmessage?.({ data: 'garbage' })
      expect(got).toEqual([{ type: 'runner', online: true }])
      vi.advanceTimersByTime(30_000)
      expect(ws.sent).toEqual(['{"type":"ping"}'])
      ws.onclose?.()
      expect(statuses).toEqual(['connecting', 'open', 'closed'])
      stop()
    } finally {
      vi.useRealTimers()
    }
  })

  it('does not report closed after the caller unsubscribes', () => {
    const statuses: ConnectionStatus[] = []
    const stop = new HttpApi('http://localhost:8787').subscribeCmux('abc-12345678', 0, () => {}, (s) => statuses.push(s))
    const ws = FakeWebSocket.instances[0]
    expect(ws.url.protocol).toBe('ws:')
    stop()
    ws.onclose?.()
    expect(ws.closed).toBe(true)
    expect(statuses).toEqual(['connecting'])
  })
})
