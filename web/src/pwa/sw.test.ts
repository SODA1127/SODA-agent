// @vitest-environment node
// Runs public/sw.js against fake service worker globals.
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const SOURCE = readFileSync(resolve(__dirname, '../../public/sw.js'), 'utf8')
const ORIGIN = 'https://soda.example'

type Handler = (event: unknown) => void

function loadWorker(precache = ['/', '/assets/index-abc.js']) {
  const handlers: Record<string, Handler> = {}
  const stored = new Map<string, Map<string, Response>>()
  const caches = {
    open: vi.fn(async (name: string) => {
      if (!stored.has(name)) stored.set(name, new Map())
      const m = stored.get(name)!
      return {
        addAll: vi.fn(async (reqs: Request[]) => {
          for (const r of reqs) m.set(new URL(r.url, ORIGIN).pathname, new Response(`cached:${new URL(r.url, ORIGIN).pathname}`))
        }),
        put: vi.fn(),
      }
    }),
    match: vi.fn(async (req: Request | string, opts?: { cacheName?: string }) => {
      const path = new URL(typeof req === 'string' ? req : req.url, ORIGIN).pathname
      const m = opts?.cacheName ? stored.get(opts.cacheName) : [...stored.values()][0]
      return m?.get(path)?.clone()
    }),
    keys: vi.fn(async () => [...stored.keys()]),
    delete: vi.fn(async (k: string) => stored.delete(k)),
  }
  const fetchMock = vi.fn(async (req: Request) => new Response(`net:${new URL(req.url).pathname}`))
  const self = {
    location: new URL(ORIGIN + '/sw.js'),
    clients: { claim: vi.fn(async () => {}) },
    skipWaiting: vi.fn(),
    addEventListener: (type: string, fn: Handler) => (handlers[type] = fn),
  }
  const code = SOURCE.replace("'__SODA_BUILD_ID__'", "'test'").replace("/*__SODA_PRECACHE__*/ ['/']", JSON.stringify(precache))
  // Inside a worker, relative URLs resolve against its location; Node needs the base spelled out.
  class WorkerRequest extends Request {
    constructor(input: string, init?: RequestInit) {
      super(new URL(input, ORIGIN), init)
    }
  }
  new Function('self', 'caches', 'fetch', 'Request', 'Response', code)(self, caches, fetchMock, WorkerRequest, Response)
  return { handlers, caches, fetchMock, self, stored }
}

async function dispatchFetch(w: ReturnType<typeof loadWorker>, request: Request) {
  let responded: Promise<Response> | undefined
  w.handlers.fetch({ request, respondWith: (p: Promise<Response>) => (responded = p) })
  return responded ? await responded : undefined
}

const get = (path: string, init: RequestInit & { mode?: RequestMode } = {}) => {
  const { mode, ...rest } = init
  const r = new Request(ORIGIN + path, rest)
  // Script code cannot construct a navigate request; set it the way the browser would.
  if (mode === 'navigate') Object.defineProperty(r, 'mode', { value: 'navigate' })
  return r
}

describe('sw.js', () => {
  let w: ReturnType<typeof loadWorker>
  beforeEach(async () => {
    w = loadWorker()
    let done: Promise<unknown> | undefined
    w.handlers.install({ waitUntil: (p: Promise<unknown>) => (done = p) })
    await done
  })

  it('precaches only the shell and hashed assets, without cookies', async () => {
    expect([...w.stored.get('soda-shell-test')!.keys()]).toEqual(['/', '/assets/index-abc.js'])
    const open = await w.caches.open.mock.results[0].value
    const reqs = open.addAll.mock.calls[0][0] as Request[]
    expect(reqs.every((r) => r.credentials === 'omit')).toBe(true)
  })

  it('never handles /api, /runner, non-GET or cross-origin requests', async () => {
    const untouched = [
      get('/api/cmux/sessions', { headers: { cookie: 'soda_session=x' } }),
      get('/api/session'),
      get('/api'),
      get('/api/cmux/sessions/abc/stream?since=0', { headers: { upgrade: 'websocket' } }),
      get('/runner/connect'),
      new Request(ORIGIN + '/api/login', { method: 'POST', body: '{}' }),
      new Request('https://cdn.example/x.js'),
      get('/api/x', { mode: 'navigate' }),
    ]
    for (const r of untouched) expect(await dispatchFetch(w, r), r.url).toBeUndefined()
    expect(w.fetchMock).not.toHaveBeenCalled()
    // Nothing new was written to the cache.
    expect([...w.stored.get('soda-shell-test')!.keys()]).toEqual(['/', '/assets/index-abc.js'])
  })

  it('navigations go to the network first and fall back to the cached shell offline', async () => {
    const online = await dispatchFetch(w, get('/cmux/abc', { mode: 'navigate' }))
    expect(await online!.text()).toBe('net:/cmux/abc')
    w.fetchMock.mockRejectedValueOnce(new TypeError('offline'))
    const offline = await dispatchFetch(w, get('/cmux/abc', { mode: 'navigate' }))
    expect(await offline!.text()).toBe('cached:/')
  })

  it('serves precached assets from the cache and leaves other files to the network', async () => {
    expect(await (await dispatchFetch(w, get('/assets/index-abc.js')))!.text()).toBe('cached:/assets/index-abc.js')
    expect(await dispatchFetch(w, get('/icons/icon-192.png'))).toBeUndefined()
  })

  it('activates by deleting old shells and waits for SKIP_WAITING', async () => {
    w.stored.set('soda-shell-old', new Map())
    w.stored.set('other-cache', new Map())
    let done: Promise<unknown> | undefined
    w.handlers.activate({ waitUntil: (p: Promise<unknown>) => (done = p) })
    await done
    expect([...w.stored.keys()].sort()).toEqual(['other-cache', 'soda-shell-test'])
    expect(w.self.clients.claim).toHaveBeenCalled()
    expect(w.self.skipWaiting).not.toHaveBeenCalled()
    w.handlers.message({ data: { type: 'SKIP_WAITING' } })
    expect(w.self.skipWaiting).toHaveBeenCalled()
  })
})
