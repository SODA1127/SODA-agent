import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { HttpApi } from './HttpApi'
import { fetchOverChannel, MediaAssembler, MediaFetchError, sha256Hex, type MediaChannel } from './mediaTransfer'
import type { CmuxMediaFrame } from './types'

const b64 = (bytes: Uint8Array) => btoa(String.fromCharCode(...bytes))
const bytes = (n: number, seed = 1) => Uint8Array.from({ length: n }, (_, i) => (i * 31 + seed) & 0xff)

async function framesFor(data: Uint8Array, chunk: number, reqId = 'r'): Promise<CmuxMediaFrame[]> {
  const out: CmuxMediaFrame[] = [{ type: 'media_begin', reqId, ref: '3:0', mime: 'image/png', size: data.length }]
  for (let i = 0, off = 0; off < data.length; i++, off += chunk) {
    out.push({ type: 'media_chunk', reqId, index: i, data: b64(data.subarray(off, off + chunk)) })
  }
  out.push({ type: 'media_end', reqId, sha256: await sha256Hex(data) })
  return out
}

describe('MediaAssembler', () => {
  it('puts chunks together, acks each and checks the sha', async () => {
    const data = bytes(2500)
    const progress: number[] = []
    const asm = new MediaAssembler((r) => progress.push(r))
    const acks: (number | null)[] = []
    let blob: Blob | undefined
    for (const f of await framesFor(data, 1000)) {
      const r = await asm.handle(f)
      if (r && typeof r === 'object') blob = r.blob
      else acks.push(r)
    }
    expect(acks).toEqual([null, 0, 1, 2])
    expect(progress).toEqual([0, 1000, 2000, 2500])
    expect(new Uint8Array(await blob!.arrayBuffer())).toEqual(data)
    expect(blob!.type).toBe('image/png')
  })

  it('refuses a wrong sha, a chunk out of order, too many bytes and a runner error', async () => {
    const data = bytes(100)
    const frames = await framesFor(data, 50)
    const bad = new MediaAssembler()
    for (const f of frames.slice(0, -1)) await bad.handle(f)
    await expect(bad.handle({ type: 'media_end', reqId: 'r', sha256: '0'.repeat(64) })).rejects.toMatchObject({ reason: 'sha_mismatch' })

    const order = new MediaAssembler()
    await order.handle(frames[0])
    await expect(order.handle(frames[2])).rejects.toMatchObject({ reason: 'bad_frame' })

    const big = new MediaAssembler()
    await big.handle({ ...frames[0], size: 10 } as CmuxMediaFrame)
    await expect(big.handle(frames[1])).rejects.toMatchObject({ reason: 'bad_frame' })

    await expect(new MediaAssembler().handle({ type: 'media_error', reqId: 'r', reason: 'not_found' })).rejects.toEqual(new MediaFetchError('not_found'))
  })
})

/** A fake runner behind a channel: answers fetch_media with frames, waiting for acks. */
function fakeChannel(answer: (req: Record<string, unknown>, emit: (f: CmuxMediaFrame) => void) => void) {
  const sent: Record<string, unknown>[] = []
  let handler: ((f: CmuxMediaFrame) => void) | undefined
  let closer: (() => void) | undefined
  const channel: MediaChannel = {
    send: (t) => {
      const m = JSON.parse(t) as Record<string, unknown>
      sent.push(m)
      if (m.type === 'fetch_media') answer(m, (f) => handler?.(f))
    },
    listen: (_req, onFrame, onClose) => {
      handler = onFrame
      closer = onClose
      return () => {
        handler = undefined
      }
    },
  }
  return { channel, sent, close: () => closer?.() }
}

describe('fetchOverChannel', () => {
  it('sends fetch_media, acks every chunk, resolves with the blob', async () => {
    const data = bytes(3000)
    const { channel, sent } = fakeChannel(async (req, emit) => {
      for (const f of await framesFor(data, 1024, req.reqId as string)) emit(f)
    })
    const got = await fetchOverChannel(channel, 'sess-12345678', 'p:0123456789abcdef', { variant: 'poster' })
    expect(got.size).toBe(3000)
    expect(sent[0]).toMatchObject({ type: 'fetch_media', sessionId: 'sess-12345678', ref: 'p:0123456789abcdef', variant: 'poster' })
    expect(sent.slice(1)).toEqual([0, 1, 2].map((index) => ({ type: 'media_ack', reqId: sent[0].reqId, index })))
  })

  it('cancels on abort, rejects on close and on idle', async () => {
    vi.useFakeTimers()
    try {
      const quiet = fakeChannel(() => {})
      const ctrl = new AbortController()
      const p = fetchOverChannel(quiet.channel, 's-12345678', '1:0', { signal: ctrl.signal })
      ctrl.abort()
      await expect(p).rejects.toMatchObject({ reason: 'cancelled' })
      expect(quiet.sent.at(-1)).toMatchObject({ type: 'media_cancel' })

      const closing = fakeChannel(() => {})
      const p2 = fetchOverChannel(closing.channel, 's-12345678', '1:0')
      closing.close()
      await expect(p2).rejects.toMatchObject({ reason: 'disconnected' })

      const idle = fakeChannel(() => {})
      const p3 = fetchOverChannel(idle.channel, 's-12345678', '1:0', {}, 1000)
      const done = expect(p3).rejects.toMatchObject({ reason: 'timeout' })
      vi.advanceTimersByTime(1001)
      await done
    } finally {
      vi.useRealTimers()
    }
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
  constructor(readonly url: URL) {
    FakeWebSocket.instances.push(this)
  }
  send(s: string) {
    this.sent.push(s)
  }
  close() {}
  open() {
    this.readyState = 1
    this.onopen?.()
  }
}

describe('HttpApi media', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('fetches over the session stream socket; media frames never reach the chat callback', async () => {
    const api = new HttpApi('https://console.example')
    const chat: unknown[] = []
    api.subscribeCmux('abc-12345678', 0, (m) => chat.push(m))
    const ws = FakeWebSocket.instances[0]
    ws.open()
    const data = bytes(700)
    const pending = api.fetchCmuxMedia('abc-12345678', '5:0')
    await vi.waitFor(() => expect(ws.sent.length).toBe(1))
    const req = JSON.parse(ws.sent[0]) as { reqId: string }
    expect(req).toMatchObject({ type: 'fetch_media', sessionId: 'abc-12345678', ref: '5:0' })
    for (const f of await framesFor(data, 512, req.reqId)) ws.onmessage?.({ data: JSON.stringify(f) })
    ws.onmessage?.({ data: '{"type":"runner","online":true}' })
    const got = await pending
    expect(new Uint8Array(await got.blob.arrayBuffer())).toEqual(data)
    expect(chat).toEqual([{ type: 'runner', online: true }])
    expect(ws.sent.map((s) => JSON.parse(s).type)).toEqual(['fetch_media', 'media_ack', 'media_ack'])
    // The socket closing ends a fetch in flight.
    const second = api.fetchCmuxMedia('abc-12345678', '6:0')
    await vi.waitFor(() => expect(ws.sent.length).toBe(4))
    ws.onclose?.()
    await expect(second).rejects.toMatchObject({ reason: 'disconnected' })
  })
})

describe('MockApi media', () => {
  it('serves fake media through the assembler and refuses what it does not know', async () => {
    const { MockApi } = await import('./mock/MockApi')
    const { MOCK_MEDIA_REFS } = await import('./mock/media')
    const api = new MockApi({ latency: 0, autoStart: false, speed: Infinity })
    const progress: number[] = []
    const got = await api.fetchCmuxMedia('x', MOCK_MEDIA_REFS.card, { onProgress: (r) => progress.push(r) })
    expect(got.mime).toBe('image/png')
    expect(progress.at(-1)).toBe(got.size)
    await expect(api.fetchCmuxMedia('x', MOCK_MEDIA_REFS.gone)).rejects.toMatchObject({ reason: 'not_found' })
    await expect(api.fetchCmuxMedia('x', 'p:ffffffffffffffff')).rejects.toMatchObject({ reason: 'unknown_ref' })
    expect((await api.fetchCmuxMedia('x', MOCK_MEDIA_REFS.clip, { variant: 'poster' })).mime).toBe('image/jpeg')
    const offline = new MockApi({ latency: 0, autoStart: false, cmuxRunnerOnline: false })
    await expect(offline.fetchCmuxMedia('x', MOCK_MEDIA_REFS.card)).rejects.toMatchObject({ reason: 'runner_offline' })
  })
})

describe('HttpApi downloads', () => {
  beforeEach(() => {
    FakeWebSocket.instances = []
    vi.stubGlobal('WebSocket', FakeWebSocket)
  })
  afterEach(() => vi.unstubAllGlobals())

  it('asks for a ticket (step-up), then fetch_file with it on the stream socket', async () => {
    const fetchMock = vi.fn(async () => Response.json({ ticket: 'ab'.repeat(16), expiresAt: 'x' }))
    vi.stubGlobal('fetch', fetchMock)
    const api = new HttpApi('https://console.example')
    api.subscribeCmux('abc-12345678', 0, () => {})
    const ws = FakeWebSocket.instances[0]
    ws.open()
    const data = bytes(300)
    const pending = api.downloadCmuxFile('abc-12345678', 'p:0123456789abcdef')
    await vi.waitFor(() => expect(ws.sent.length).toBe(1))
    expect(fetchMock).toHaveBeenCalledWith(
      'https://console.example/api/cmux/sessions/abc-12345678/downloads',
      expect.objectContaining({ method: 'POST', body: JSON.stringify({ ref: 'p:0123456789abcdef' }) }),
    )
    const req = JSON.parse(ws.sent[0]) as { reqId: string }
    expect(req).toMatchObject({ type: 'fetch_file', ref: 'p:0123456789abcdef', ticket: 'ab'.repeat(16) })
    for (const f of await framesFor(data, 512, req.reqId)) ws.onmessage?.({ data: JSON.stringify(f) })
    expect(new Uint8Array(await (await pending).blob.arrayBuffer())).toEqual(data)
  })

  it('no step-up: the ticket request fails with 401 stepup_required and nothing is sent', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({ error: 'stepup_required' }, { status: 401 })))
    const api = new HttpApi('https://console.example')
    api.subscribeCmux('abc-12345678', 0, () => {})
    FakeWebSocket.instances[0].open()
    await expect(api.downloadCmuxFile('abc-12345678', 'p:0123456789abcdef')).rejects.toMatchObject({ status: 401, code: 'stepup_required' })
    expect(FakeWebSocket.instances[0].sent).toEqual([])
  })
})
