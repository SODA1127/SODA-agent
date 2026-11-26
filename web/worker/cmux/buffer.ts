import { byteLength, type CmuxEvent } from './protocol'

export const BUFFER_MAX_EVENTS = 500
export const BUFFER_MAX_BYTES = 8 * 1024 * 1024

export interface BufferInfo {
  size: number
  firstSeq: number
  lastSeq: number
  /** The runner sent a backlog for this session since the hub woke up. */
  primed: boolean
}

const order = (a: CmuxEvent, b: CmuxEvent) => a.seq - b.seq || a.sub - b.sub
const keyOf = (e: CmuxEvent) => `${e.seq}.${e.sub}`

/**
 * Recent events of one session, in memory only (never written to storage).
 * Ordered by (seq, sub), duplicates ignored, capped by count and bytes.
 * The newest `tasks` snapshot is kept even after the trim drops it, so a viewer served
 * from the buffer still gets the background tasks panel.
 */
export class EventBuffer {
  private events: CmuxEvent[] = []
  private tasks: CmuxEvent | undefined
  private readonly keys = new Set<string>()
  private bytes = 0
  primed = false
  private readonly maxEvents: number
  private readonly maxBytes: number

  constructor(maxEvents = BUFFER_MAX_EVENTS, maxBytes = BUFFER_MAX_BYTES) {
    this.maxEvents = maxEvents
    this.maxBytes = maxBytes
  }

  /** Adds new events and returns only the ones that were not already here, in order. */
  merge(incoming: CmuxEvent[]): CmuxEvent[] {
    const added: CmuxEvent[] = []
    for (const e of incoming) {
      const k = keyOf(e)
      if (this.keys.has(k)) continue
      // Older than what we keep after a trim: not worth re-adding.
      if (this.events.length >= this.maxEvents && order(e, this.events[0]) < 0) continue
      this.keys.add(k)
      added.push(e)
      if (e.kind === 'tasks' && (!this.tasks || order(this.tasks, e) < 0)) this.tasks = e
      this.bytes += byteLength(JSON.stringify(e))
      const last = this.events[this.events.length - 1]
      if (!last || order(last, e) < 0) this.events.push(e)
      else {
        this.events.push(e)
        this.events.sort(order)
      }
    }
    this.trim()
    return added.sort(order)
  }

  /** Events with seq greater than `since`. */
  since(since: number): CmuxEvent[] {
    const out = this.events.filter((e) => e.seq > since)
    const t = this.tasks
    if (t && t.seq > since && !this.keys.has(keyOf(t))) out.unshift(t)
    return out
  }

  clear(): void {
    this.events = []
    this.keys.clear()
    this.bytes = 0
    this.primed = false
    this.tasks = undefined
  }

  info(): BufferInfo {
    return {
      size: this.events.length,
      firstSeq: this.events[0]?.seq ?? 0,
      lastSeq: this.events[this.events.length - 1]?.seq ?? 0,
      primed: this.primed,
    }
  }

  get byteSize(): number {
    return this.bytes
  }

  private trim(): void {
    while (this.events.length > this.maxEvents || (this.bytes > this.maxBytes && this.events.length > 1)) {
      const e = this.events.shift()!
      this.keys.delete(keyOf(e))
      this.bytes -= byteLength(JSON.stringify(e))
    }
  }
}
