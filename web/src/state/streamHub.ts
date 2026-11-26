import type { ConsoleApi } from '../api/ConsoleApi'
import type { ConnectionStatus, SprintEvent } from '../api/types'
import { applyEvent, initialSprintState, pendingAsks, type PermissionAskView, type SprintViewState } from './sprintReducer'

interface Entry {
  state: SprintViewState
  status: ConnectionStatus
  everOpened: boolean
  failures: number
  finished: boolean
  unsub?: () => void
  timer?: ReturnType<typeof setTimeout>
}

export interface StreamHubOptions {
  /** Called after each new (non-duplicate) event is applied. */
  onEvent?: (event: SprintEvent) => void
  /** Reconnect delay after `failures` failed attempts. */
  backoff?: (failures: number) => number
}

const defaultBackoff = (n: number) => Math.min(1000 * 2 ** Math.max(n - 1, 0), 10_000)

/**
 * Keeps one event stream per sprint, folds events with `applyEvent`,
 * and reconnects with `since=lastSeq` when a stream drops.
 * Shaped for `useSyncExternalStore`: `version` changes on every update.
 */
export class StreamHub {
  private readonly entries = new Map<string, Entry>()
  private readonly listeners = new Set<() => void>()
  private readonly api: ConsoleApi
  private readonly opts: StreamHubOptions
  private _version = 0

  constructor(api: ConsoleApi, opts: StreamHubOptions = {}) {
    this.api = api
    this.opts = opts
  }

  get version(): number {
    return this._version
  }

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  getVersion = (): number => this._version

  /** Start streaming a sprint if not already. Safe to call often. */
  ensure(sprintId: string): void {
    if (this.entries.has(sprintId)) return
    this.entries.set(sprintId, {
      state: initialSprintState(sprintId),
      status: 'connecting',
      everOpened: false,
      failures: 0,
      finished: false,
    })
    this.connect(sprintId)
  }

  get(sprintId: string): SprintViewState | undefined {
    return this.entries.get(sprintId)?.state
  }

  statusOf(sprintId: string): ConnectionStatus | undefined {
    return this.entries.get(sprintId)?.status
  }

  /** True when a stream that should be live is not connected. */
  get disconnected(): boolean {
    for (const e of this.entries.values()) {
      if (e.finished) continue
      if (e.status !== 'open' && (e.everOpened || e.failures > 0)) return true
    }
    return false
  }

  /** Every pending permission ask across streamed sprints, oldest first. */
  get pendingAsks(): PermissionAskView[] {
    const all: PermissionAskView[] = []
    for (const e of this.entries.values()) all.push(...pendingAsks(e.state))
    return all.sort((a, b) => a.ts.localeCompare(b.ts))
  }

  /** Reconnect every dropped stream now (e.g. browser came back online). */
  reconnectNow(): void {
    for (const [id, e] of this.entries) {
      if (e.finished || e.status === 'open' || e.unsub) continue
      clearTimeout(e.timer)
      this.connect(id)
    }
  }

  dispose(): void {
    for (const e of this.entries.values()) {
      clearTimeout(e.timer)
      e.unsub?.()
    }
    this.entries.clear()
    this.listeners.clear()
  }

  private connect(sprintId: string): void {
    const entry = this.entries.get(sprintId)
    if (!entry || entry.finished) return
    entry.timer = undefined
    let unsub: (() => void) | undefined = undefined
    let ended = false
    const stop = () => {
      ended = true
      unsub?.()
      if (entry.unsub === unsub) entry.unsub = undefined
    }
    unsub = this.api.subscribe(
      sprintId,
      entry.state.lastSeq,
      (event) => {
        if (ended) return
        const next = applyEvent(entry.state, event)
        if (next === entry.state) return
        entry.state = next
        if (event.type === 'done') {
          entry.finished = true
          entry.status = 'closed'
          stop()
        }
        this.bump()
        this.opts.onEvent?.(event)
      },
      (status) => {
        if (ended && status !== 'closed') return
        if (entry.finished) return
        entry.status = status
        if (status === 'open') {
          entry.everOpened = true
          entry.failures = 0
        }
        if (status === 'closed') {
          stop()
          entry.failures += 1
          const delay = (this.opts.backoff ?? defaultBackoff)(entry.failures)
          entry.timer = setTimeout(() => this.connect(sprintId), delay)
        }
        this.bump()
      },
    )
    if (!ended) entry.unsub = unsub
  }

  private bump(): void {
    this._version++
    for (const l of this.listeners) l()
  }
}
