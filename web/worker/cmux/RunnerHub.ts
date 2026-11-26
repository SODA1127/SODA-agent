// RunnerHub: one Durable Object instance ("default") that relays cmux sessions
// from the Mac soda-runner to console viewers. WebSocket Hibernation API.
//
// Storage holds only `lastSeen` and the sessions list. Transcript events stay in
// memory (last 500 per session) and are lost on hibernation or eviction; the hub
// then asks the runner for a backlog again.

import { EventBuffer } from './buffer'
import { parseSince, planJoin, planLeave, planResubscribe, runnerOnline } from './hubLogic'
import {
  byteLength,
  eventFrames,
  MAX_FRAME_BYTES,
  parseRunnerMessage,
  PING,
  PONG,
  SESSION_ID_RE,
  type CmuxSessionItem,
  type CmuxSessionList,
  type ConsoleMessage,
  type HubToRunner,
} from './protocol'

export const RUNNER_TAG = 'runner'
export const CONSOLE_TAG = 'console'
export const sessionTag = (id: string) => `s:${id}`
const OPEN = 1
const MAX_BUFFERED_SESSIONS = 20
const LAST_SEEN_WRITE_MS = 60_000

/** The subset of DurableObjectState the hub uses (lets tests pass a fake). */
export type HubState = Pick<
  DurableObjectState,
  'acceptWebSocket' | 'getWebSockets' | 'getTags' | 'storage' | 'setWebSocketAutoResponse' | 'getWebSocketAutoResponseTimestamp'
>

export class RunnerHub {
  private readonly ctx: HubState
  private readonly now: () => number
  private readonly buffers = new Map<string, EventBuffer>()
  private sessions: CmuxSessionItem[] | undefined
  private lastSeen = 0
  private lastSeenWritten = 0

  constructor(ctx: HubState, _env?: unknown, now: () => number = Date.now) {
    this.ctx = ctx
    this.now = now
    if (typeof WebSocketRequestResponsePair !== 'undefined') {
      ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair(PING, PONG))
    }
  }

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url)
    if (url.pathname === '/sessions') {
      return new Response(JSON.stringify(await this.snapshot()), {
        headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
      })
    }
    if (request.headers.get('upgrade')?.toLowerCase() !== 'websocket') {
      return new Response('expected a websocket upgrade', { status: 426 })
    }
    if (url.pathname === '/runner') {
      const [client, server] = Object.values(new WebSocketPair())
      await this.acceptRunner(server)
      return new Response(null, { status: 101, webSocket: client })
    }
    if (url.pathname === '/stream') {
      const id = url.searchParams.get('session') ?? ''
      if (!SESSION_ID_RE.test(id)) return new Response('bad session id', { status: 400 })
      const [client, server] = Object.values(new WebSocketPair())
      this.acceptConsole(server, id, parseSince(url.searchParams.get('since')))
      return new Response(null, { status: 101, webSocket: client })
    }
    return new Response('not found', { status: 404 })
  }

  // ---- sockets --------------------------------------------------------------

  async acceptRunner(ws: WebSocket): Promise<void> {
    for (const old of this.ctx.getWebSockets(RUNNER_TAG)) {
      try {
        old.close(4000, 'replaced by a newer runner connection')
      } catch {
        // already closed
      }
    }
    this.ctx.acceptWebSocket(ws, [RUNNER_TAG])
    await this.touch(true)
  }

  acceptConsole(ws: WebSocket, sessionId: string, since: number): void {
    const viewersBefore = this.ctx.getWebSockets(sessionTag(sessionId)).length
    this.ctx.acceptWebSocket(ws, [CONSOLE_TAG, sessionTag(sessionId)])
    const runner = this.runner()
    send(ws, { type: 'runner', online: !!runner })
    const buffer = this.buffers.get(sessionId)
    if (buffer) for (const frame of eventFrames(buffer.since(since))) sendRaw(ws, frame)
    const plan = planJoin({ viewersBefore, buffer: buffer?.info(), since })
    if (plan.subscribe && runner) {
      this.toRunner(runner, { type: 'subscribe', sessionId, ...(plan.since !== undefined ? { since: plan.since } : {}) })
    }
  }

  async webSocketMessage(ws: WebSocket, message: string | ArrayBuffer): Promise<void> {
    const size = byteLength(message)
    if (size > MAX_FRAME_BYTES) {
      console.warn(`cmux hub: dropped a ${size}-byte frame (limit ${MAX_FRAME_BYTES})`)
      return
    }
    const tags = this.ctx.getTags(ws)
    if (!tags.includes(RUNNER_TAG)) {
      // Consoles are view-only. Their pings are answered by the auto-response.
      return
    }
    if (typeof message !== 'string') return
    await this.touch()
    const msg = parseRunnerMessage(message)
    if (!msg) {
      console.warn('cmux hub: ignored an invalid runner message')
      return
    }
    switch (msg.type) {
      case 'ping':
        sendRaw(ws, PONG)
        return
      case 'hello': {
        this.broadcastAll({ type: 'runner', online: true })
        for (const sub of planResubscribe(this.watchedSessions(), (id) => this.buffers.get(id)?.info())) {
          this.toRunner(ws, { type: 'subscribe', ...sub })
        }
        return
      }
      case 'sessions':
        this.sessions = msg.items
        await this.ctx.storage.put('sessions', msg.items)
        return
      case 'transcript': {
        const viewers = this.ctx.getWebSockets(sessionTag(msg.sessionId))
        if (viewers.length === 0 && !this.buffers.has(msg.sessionId)) {
          // Nobody watches (late frame after unsubscribe): do not start a buffer.
          this.toRunner(ws, { type: 'unsubscribe', sessionId: msg.sessionId })
          return
        }
        const buffer = this.bufferFor(msg.sessionId)
        if (msg.reset) {
          buffer.clear()
          for (const v of viewers) send(v, { type: 'reset' })
        }
        const added = buffer.merge(msg.events)
        if (msg.backlog) buffer.primed = true
        if (added.length) {
          const frames = eventFrames(added)
          for (const v of viewers) for (const f of frames) sendRaw(v, f)
        }
        return
      }
      case 'unavailable':
        for (const v of this.ctx.getWebSockets(sessionTag(msg.sessionId))) send(v, { type: 'unavailable', reason: msg.reason })
        return
    }
  }

  async webSocketClose(ws: WebSocket, code: number, reason: string): Promise<void> {
    try {
      ws.close(code === 1005 || code === 1006 ? 1000 : code, reason)
    } catch {
      // already closed
    }
    await this.onGone(ws)
  }

  async webSocketError(ws: WebSocket): Promise<void> {
    await this.onGone(ws)
  }

  private async onGone(ws: WebSocket): Promise<void> {
    const tags = this.ctx.getTags(ws)
    if (tags.includes(RUNNER_TAG)) {
      if (!this.runner(ws)) {
        this.broadcastAll({ type: 'runner', online: false })
        await this.ctx.storage.put('lastSeen', Math.max(this.lastSeen, await this.storedLastSeen()))
      }
      return
    }
    const tag = tags.find((t) => t.startsWith('s:'))
    if (!tag) return
    const sessionId = tag.slice(2)
    const remaining = this.ctx.getWebSockets(tag).filter((w) => w !== ws).length
    if (planLeave(remaining)) {
      const runner = this.runner()
      if (runner) this.toRunner(runner, { type: 'unsubscribe', sessionId })
    }
  }

  // ---- state ----------------------------------------------------------------

  async snapshot(): Promise<CmuxSessionList> {
    const items = this.sessions ?? (await this.ctx.storage.get<CmuxSessionItem[]>('sessions')) ?? []
    this.sessions = items
    const runner = this.runner()
    let lastSeen = Math.max(this.lastSeen, await this.storedLastSeen())
    const auto = runner ? this.ctx.getWebSocketAutoResponseTimestamp(runner) : null
    if (auto) lastSeen = Math.max(lastSeen, auto.getTime())
    return {
      runnerOnline: runnerOnline(!!runner, lastSeen, this.now()),
      lastSeen: lastSeen ? new Date(lastSeen).toISOString() : null,
      items,
    }
  }

  /** Open runner socket, ignoring `except` (the one that is closing). */
  private runner(except?: WebSocket): WebSocket | undefined {
    return this.ctx.getWebSockets(RUNNER_TAG).find((w) => w !== except && w.readyState === OPEN)
  }

  private watchedSessions(): Set<string> {
    const ids = new Set<string>()
    for (const ws of this.ctx.getWebSockets(CONSOLE_TAG)) {
      const tag = this.ctx.getTags(ws).find((t) => t.startsWith('s:'))
      if (tag) ids.add(tag.slice(2))
    }
    return ids
  }

  private bufferFor(sessionId: string): EventBuffer {
    let b = this.buffers.get(sessionId)
    if (b) return b
    b = new EventBuffer()
    this.buffers.set(sessionId, b)
    if (this.buffers.size > MAX_BUFFERED_SESSIONS) {
      for (const id of this.buffers.keys()) {
        if (this.buffers.size <= MAX_BUFFERED_SESSIONS) break
        if (id !== sessionId && this.ctx.getWebSockets(sessionTag(id)).length === 0) this.buffers.delete(id)
      }
    }
    return b
  }

  private async storedLastSeen(): Promise<number> {
    return (await this.ctx.storage.get<number>('lastSeen')) ?? 0
  }

  private async touch(force = false): Promise<void> {
    const now = this.now()
    this.lastSeen = now
    if (force || now - this.lastSeenWritten >= LAST_SEEN_WRITE_MS) {
      this.lastSeenWritten = now
      await this.ctx.storage.put('lastSeen', now)
    }
  }

  private toRunner(runner: WebSocket, msg: HubToRunner): void {
    send(runner, msg)
  }

  private broadcastAll(msg: ConsoleMessage): void {
    for (const ws of this.ctx.getWebSockets(CONSOLE_TAG)) send(ws, msg)
  }
}

function send(ws: WebSocket, msg: ConsoleMessage | HubToRunner): void {
  sendRaw(ws, JSON.stringify(msg))
}

function sendRaw(ws: WebSocket, text: string): void {
  try {
    ws.send(text)
  } catch {
    // The socket closed meanwhile; its close handler cleans up.
  }
}
