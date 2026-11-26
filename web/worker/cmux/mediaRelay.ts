// Media relay inside RunnerHub: a console asks for a media ref on its session stream socket, the
// runner answers with media_begin → media_chunk × N → media_end | media_error, and the hub passes
// each frame on at once. Nothing is stored. The hub swaps request ids so a console only ever sees
// (and can only ack or cancel) its own transfers.
//
// Limits per console socket: MEDIA_MAX_ACTIVE transfers at once and MEDIA_PER_MINUTE starts per
// minute (`rate_limited`). A transfer with no runner frame for MEDIA_IDLE_MS ends with `timeout`.
// State lives in memory: hibernation drops it, and the console's own timeout retries.

import type { HubToRunner, MediaFrame, MediaRequest } from './protocol'

export const MEDIA_MAX_ACTIVE = 3
export const MEDIA_PER_MINUTE = 60
export const MEDIA_IDLE_MS = 45_000

interface Transfer {
  ws: WebSocket
  clientReq: string
  timer: ReturnType<typeof setTimeout>
}

interface ConsoleMedia {
  /** console reqId → hub reqId */
  active: Map<string, string>
  starts: number[]
}

export interface MediaRelayDeps {
  runner: () => WebSocket | undefined
  toRunner: (runner: WebSocket, msg: HubToRunner) => void
  sendRaw: (ws: WebSocket, text: string) => void
  now: () => number
  newReqId: () => string
}

export class MediaRelay {
  private readonly deps: MediaRelayDeps
  private readonly transfers = new Map<string, Transfer>()
  private readonly consoles = new Map<WebSocket, ConsoleMedia>()

  constructor(deps: MediaRelayDeps) {
    this.deps = deps
  }

  get activeCount(): number {
    return this.transfers.size
  }

  /** A message from a console's stream socket for `sessionId` (from the socket's tag, not the message). */
  fromConsole(ws: WebSocket, sessionId: string, msg: MediaRequest): void {
    const state = this.consoleState(ws)
    if (msg.type === 'fetch_media') {
      const fail = (reason: string) => this.toConsole(ws, { type: 'media_error', reqId: msg.reqId, reason })
      if (msg.sessionId !== sessionId) return fail('bad_request')
      if (state.active.has(msg.reqId)) return fail('bad_request')
      const runner = this.deps.runner()
      if (!runner) return fail('runner_offline')
      const now = this.deps.now()
      state.starts = state.starts.filter((t) => now - t < 60_000)
      if (state.active.size >= MEDIA_MAX_ACTIVE || state.starts.length >= MEDIA_PER_MINUTE) return fail('rate_limited')
      state.starts.push(now)
      const hubReq = this.deps.newReqId()
      state.active.set(msg.reqId, hubReq)
      this.transfers.set(hubReq, { ws, clientReq: msg.reqId, timer: this.idleTimer(hubReq) })
      this.deps.toRunner(runner, { ...msg, reqId: hubReq })
      return
    }
    const hubReq = state.active.get(msg.reqId)
    if (!hubReq) return
    const runner = this.deps.runner()
    if (msg.type === 'media_ack') {
      if (runner) this.deps.toRunner(runner, { type: 'media_ack', reqId: hubReq, index: msg.index })
      return
    }
    if (runner) this.deps.toRunner(runner, { type: 'media_cancel', reqId: hubReq })
    this.finish(hubReq)
  }

  /** A media frame from the runner: pass it to the console that asked, under its own reqId. */
  fromRunner(runner: WebSocket, msg: MediaFrame): void {
    const t = this.transfers.get(msg.reqId)
    if (!t) {
      // Nobody waits (the console left or timed out): stop the runner from sending more.
      if (msg.type === 'media_begin' || msg.type === 'media_chunk') this.deps.toRunner(runner, { type: 'media_cancel', reqId: msg.reqId })
      return
    }
    clearTimeout(t.timer)
    t.timer = this.idleTimer(msg.reqId)
    this.toConsole(t.ws, { ...msg, reqId: t.clientReq })
    if (msg.type === 'media_end' || msg.type === 'media_error') this.finish(msg.reqId)
  }

  /** The console socket closed: cancel its transfers on the runner. */
  consoleGone(ws: WebSocket): void {
    const state = this.consoles.get(ws)
    if (!state) return
    const runner = this.deps.runner()
    for (const hubReq of state.active.values()) {
      if (runner) this.deps.toRunner(runner, { type: 'media_cancel', reqId: hubReq })
      this.finish(hubReq)
    }
    this.consoles.delete(ws)
  }

  /** The runner left: every open transfer fails. */
  runnerGone(): void {
    for (const [hubReq, t] of [...this.transfers]) {
      this.toConsole(t.ws, { type: 'media_error', reqId: t.clientReq, reason: 'runner_offline' })
      this.finish(hubReq)
    }
  }

  private consoleState(ws: WebSocket): ConsoleMedia {
    let s = this.consoles.get(ws)
    if (!s) {
      s = { active: new Map(), starts: [] }
      this.consoles.set(ws, s)
    }
    return s
  }

  private idleTimer(hubReq: string): ReturnType<typeof setTimeout> {
    return setTimeout(() => {
      const t = this.transfers.get(hubReq)
      if (!t) return
      this.toConsole(t.ws, { type: 'media_error', reqId: t.clientReq, reason: 'timeout' })
      const runner = this.deps.runner()
      if (runner) this.deps.toRunner(runner, { type: 'media_cancel', reqId: hubReq })
      this.finish(hubReq)
    }, MEDIA_IDLE_MS)
  }

  private finish(hubReq: string): void {
    const t = this.transfers.get(hubReq)
    if (!t) return
    clearTimeout(t.timer)
    this.transfers.delete(hubReq)
    const state = this.consoles.get(t.ws)
    state?.active.delete(t.clientReq)
  }

  private toConsole(ws: WebSocket, msg: MediaFrame): void {
    this.deps.sendRaw(ws, JSON.stringify(msg))
  }
}
