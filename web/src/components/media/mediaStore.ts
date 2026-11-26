// Per-session media cache: an in-memory blob LRU (100 MB) with object URLs, and a loader that runs at
// most 3 fetches at once (the hub's per-console limit) and shares a fetch between bubbles.
import { useEffect } from 'react'
import { useApi } from '../../api/ApiContext'
import type { ConsoleApi } from '../../api/ConsoleApi'
import type { CmuxMediaBlob, FetchMediaOptions } from '../../api/types'

export const SESSION_CACHE_BYTES = 100 * 1024 * 1024
export const MAX_PARALLEL = 3

export interface CachedMedia {
  url: string
  blob: Blob
  mime: string
  size: number
}

type UrlApi = { create: (b: Blob) => string; revoke: (url: string) => void }
const browserUrls: UrlApi = { create: (b) => URL.createObjectURL(b), revoke: (u) => URL.revokeObjectURL(u) }

/** Least recently used goes first once the total passes `maxBytes`. Evicted URLs are revoked. */
export class BlobLru {
  private readonly entries = new Map<string, CachedMedia>()
  private total = 0
  private readonly maxBytes: number
  private readonly urls: UrlApi

  constructor(maxBytes = SESSION_CACHE_BYTES, urls: UrlApi = browserUrls) {
    this.maxBytes = maxBytes
    this.urls = urls
  }

  get bytes(): number {
    return this.total
  }

  get size(): number {
    return this.entries.size
  }

  get(key: string): CachedMedia | undefined {
    const e = this.entries.get(key)
    if (e) {
      this.entries.delete(key)
      this.entries.set(key, e)
    }
    return e
  }

  put(key: string, m: CmuxMediaBlob): CachedMedia {
    this.remove(key)
    const entry: CachedMedia = { url: this.urls.create(m.blob), blob: m.blob, mime: m.mime, size: m.size }
    this.entries.set(key, entry)
    this.total += m.size
    for (const [k, e] of this.entries) {
      if (this.total <= this.maxBytes || k === key) break
      this.entries.delete(k)
      this.total -= e.size
      this.urls.revoke(e.url)
    }
    return entry
  }

  remove(key: string): void {
    const e = this.entries.get(key)
    if (!e) return
    this.entries.delete(key)
    this.total -= e.size
    this.urls.revoke(e.url)
  }

  clear(): void {
    for (const e of this.entries.values()) this.urls.revoke(e.url)
    this.entries.clear()
    this.total = 0
  }
}

type Fetcher = (ref: string, opts: FetchMediaOptions) => Promise<CmuxMediaBlob>
type Progress = (received: number, total: number) => void

interface Job {
  key: string
  run: () => Promise<void>
}

/** Media of one session: cache + loader. */
export class SessionMedia {
  readonly lru: BlobLru
  private readonly fetcher: Fetcher
  private readonly inflight = new Map<string, { promise: Promise<CachedMedia>; progress: Set<Progress>; abort: AbortController }>()
  private readonly queue: Job[] = []
  private running = 0
  private disposed = false

  constructor(fetcher: Fetcher, lru = new BlobLru()) {
    this.fetcher = fetcher
    this.lru = lru
  }

  static key(ref: string, variant?: 'poster'): string {
    return variant ? `${ref}#${variant}` : ref
  }

  peek(ref: string, variant?: 'poster'): CachedMedia | undefined {
    return this.lru.get(SessionMedia.key(ref, variant))
  }

  /** The cached media, or a fetch (shared with any other caller of the same ref). */
  load(ref: string, variant?: 'poster', onProgress?: Progress): Promise<CachedMedia> {
    const key = SessionMedia.key(ref, variant)
    const hit = this.lru.get(key)
    if (hit) return Promise.resolve(hit)
    const open = this.inflight.get(key)
    if (open) {
      if (onProgress) open.progress.add(onProgress)
      return open.promise
    }
    const progress = new Set<Progress>(onProgress ? [onProgress] : [])
    const abort = new AbortController()
    const promise = new Promise<CachedMedia>((resolve, reject) => {
      this.queue.push({
        key,
        run: () =>
          this.fetcher(ref, { variant, signal: abort.signal, onProgress: (r, t) => progress.forEach((p) => p(r, t)) }).then(
            (m) => {
              if (this.disposed) return reject(new Error('disposed'))
              resolve(this.lru.put(key, m))
            },
            reject,
          ),
      })
      this.pump()
    })
    const entry = { promise, progress, abort }
    this.inflight.set(key, entry)
    void promise.catch(() => {}).finally(() => this.inflight.get(key) === entry && this.inflight.delete(key))
    return promise
  }

  /** Stops a fetch that has not finished (a video the user no longer wants). */
  cancel(ref: string, variant?: 'poster'): void {
    const key = SessionMedia.key(ref, variant)
    const open = this.inflight.get(key)
    if (!open) return
    open.abort.abort()
    const i = this.queue.findIndex((j) => j.key === key)
    if (i >= 0) this.queue.splice(i, 1)
    this.inflight.delete(key)
  }

  dispose(): void {
    this.disposed = true
    for (const v of this.inflight.values()) v.abort.abort()
    this.inflight.clear()
    this.queue.length = 0
    this.lru.clear()
  }

  private pump(): void {
    while (this.running < MAX_PARALLEL && this.queue.length) {
      const job = this.queue.shift()!
      this.running += 1
      void job
        .run()
        .catch(() => {})
        .finally(() => {
          this.running -= 1
          this.pump()
        })
    }
  }
}

// ---- one SessionMedia per open session --------------------------------------------------------

interface Entry {
  media: SessionMedia
  users: number
  timer?: ReturnType<typeof setTimeout>
}

const registries = new WeakMap<ConsoleApi, Map<string, Entry>>()

function registryOf(api: ConsoleApi): Map<string, Entry> {
  let r = registries.get(api)
  if (!r) {
    r = new Map()
    registries.set(api, r)
  }
  return r
}

/** Disposes the entry once nobody uses it (on the next tick, so a quick remount keeps the cache). */
function scheduleDrop(reg: Map<string, Entry>, key: string, e: Entry, ms: number): void {
  clearTimeout(e.timer)
  e.timer = setTimeout(() => {
    if (e.users > 0 || reg.get(key) !== e) return
    reg.delete(key)
    e.media.dispose()
  }, ms)
}

/** The session's media cache, shared by every bubble of the chat; all URLs are revoked after the last unmounts. */
export function useSessionMedia(sessionId: string): SessionMedia {
  const api = useApi()
  const reg = registryOf(api)
  let entry = reg.get(sessionId)
  if (!entry) {
    entry = { media: new SessionMedia((ref, opts) => api.fetchCmuxMedia(sessionId, ref, opts)), users: 0 }
    reg.set(sessionId, entry)
    scheduleDrop(reg, sessionId, entry, 5000) // a render that never mounts
  }
  const e = entry
  useEffect(() => {
    clearTimeout(e.timer)
    e.users += 1
    return () => {
      e.users -= 1
      if (e.users === 0) scheduleDrop(reg, sessionId, e, 0)
    }
  }, [reg, sessionId, e])
  return e.media
}
