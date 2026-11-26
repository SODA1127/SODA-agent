// Media relay inside RunnerHub: a console asks for a media ref (fetch_media) or a file (fetch_file,
// with a step-up ticket) on its session stream socket, the runner answers with media_begin →
// media_chunk × N → media_end | media_error, and the hub passes each frame on at once. Nothing is
// stored but the one-use download tickets. The hub swaps request ids, so a console only ever sees
// (and can only ack or cancel) its own transfers.
//
// Hibernation: the hub can be evicted between two frames. Each console socket keeps its open
// transfers (hub reqId → console reqId, kind) in its own serialized attachment, so a frame that
// arrives after a wake still finds its socket. Tickets live in DO storage (`dl:<ticket>`).
//
// Limits per console socket: MEDIA_MAX_ACTIVE transfers at once and MEDIA_PER_MINUTE starts per
// minute (`rate_limited`). A transfer with no runner frame for MEDIA_IDLE_MS ends with `timeout`.

import { DOWNLOAD_TICKET_MS, MEDIA_SERVED_MIMES, type HubToRunner, type MediaFrame, type MediaRequest } from './protocol'

export const MEDIA_MAX_ACTIVE = 3
export const MEDIA_PER_MINUTE = 60
/** Below the console's own 30 s, so the console hears why. */
export const MEDIA_IDLE_MS = 25_000

type Kind = 'media' | 'file'

interface Transfer {
  ws: WebSocket
  clientReq: string
  kind: Kind
  timer: ReturnType<typeof setTimeout>
}

interface ConsoleMedia {
  /** console reqId → hub reqId */
  active: Map<string, string>
  starts: number[]
}

/** What a console socket's attachment holds for the relay (other keys are kept as they are). */
interface SocketAttachment {
  media?: Record<string, { c: string; k: Kind }>
  [k: string]: unknown
}

interface Ticket {
  sessionId: string
  ref: string
  exp: number
}

export interface MediaRelayDeps {
  runner: () => WebSocket | undefined
  /** Every console socket (to find a transfer's socket after a wake). */
  consoles: () => WebSocket[]
  toRunner: (runner: WebSocket, msg: HubToRunner) => void
  sendRaw: (ws: WebSocket, text: string) => void
  now: () => number
  newReqId: () => string
  storage: Pick<DurableObjectStorage, 'get' | 'put' | 'delete' | 'list'>
}

const readAtt = (ws: WebSocket): SocketAttachment => {
  try {
    const a = typeof ws.deserializeAttachment === 'function' ? ws.deserializeAttachment() : null
    return a && typeof a === 'object' ? (a as SocketAttachment) : {}
  } catch {
    return {}
  }
}

const writeAtt = (ws: WebSocket, att: SocketAttachment): void => {
  try {
    if (typeof ws.serializeAttachment === 'function') ws.serializeAttachment(att)
  } catch {
    // closed socket: nothing to keep
  }
}

const ticketKey = (t: string) => `dl:${t}`

export class MediaRelay {
  private readonly deps: MediaRelayDeps
  private readonly transfers = new Map<string, Transfer>()
  private readonly consoleStates = new Map<WebSocket, ConsoleMedia>()

  constructor(deps: MediaRelayDeps) {
    this.deps = deps
  }

  get activeCount(): number {
    return this.transfers.size
  }

  /** A one-use download ticket for `ref` of `sessionId`, after the worker checked the step-up. */
  async grant(sessionId: string, ref: string): Promise<{ ticket: string; expiresAt: string }> {
    const ticket = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('')
    const now = this.deps.now()
    // Tickets nobody used: gone after they expire.
    for (const [key, t] of await this.deps.storage.list<Ticket>({ prefix: 'dl:' })) if (t.exp < now) await this.deps.storage.delete(key)
    const exp = now + DOWNLOAD_TICKET_MS
    await this.deps.storage.put(ticketKey(ticket), { sessionId, ref, exp } satisfies Ticket)
    return { ticket, expiresAt: new Date(exp).toISOString() }
  }

  /** A message from a console's stream socket for `sessionId` (from the socket's tag, not the message). */
  async fromConsole(ws: WebSocket, sessionId: string, msg: MediaRequest): Promise<void> {
    const state = this.consoleState(ws)
    if (msg.type === 'fetch_media' || msg.type === 'fetch_file') {
      const fail = (reason: string) => this.toConsole(ws, { type: 'media_error', reqId: msg.reqId, reason })
      if (msg.sessionId !== sessionId) return fail('bad_request')
      if (state.active.has(msg.reqId)) return fail('bad_request')
      if (msg.type === 'fetch_file') {
        // The ticket is spent whatever happens next: one ticket, one try.
        const t = await this.deps.storage.get<Ticket>(ticketKey(msg.ticket))
        if (t) await this.deps.storage.delete(ticketKey(msg.ticket))
        if (!t || t.exp < this.deps.now() || t.sessionId !== sessionId || t.ref !== msg.ref) return fail('stepup_required')
      }
      const runner = this.deps.runner()
      if (!runner) return fail('runner_offline')
      const now = this.deps.now()
      state.starts = state.starts.filter((t) => now - t < 60_000)
      if (state.active.size >= MEDIA_MAX_ACTIVE || state.starts.length >= MEDIA_PER_MINUTE) return fail('rate_limited')
      state.starts.push(now)
      const hubReq = this.deps.newReqId()
      const kind: Kind = msg.type === 'fetch_file' ? 'file' : 'media'
      this.track(hubReq, ws, msg.reqId, kind)
      if (msg.type === 'fetch_file') {
        this.deps.toRunner(runner, { type: 'fetch_file', reqId: hubReq, sessionId, ref: msg.ref, stepUp: true })
      } else {
        this.deps.toRunner(runner, { ...msg, reqId: hubReq })
      }
      return
    }
    const hubReq = state.active.get(msg.reqId) ?? this.findInAttachment(ws, msg.reqId)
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
    const t = this.transfers.get(msg.reqId) ?? this.rehydrate(msg.reqId)
    if (!t) {
      // Nobody waits (the console left or timed out): stop the runner from sending more.
      if (msg.type === 'media_begin' || msg.type === 'media_chunk') this.deps.toRunner(runner, { type: 'media_cancel', reqId: msg.reqId })
      return
    }
    clearTimeout(t.timer)
    t.timer = this.idleTimer(msg.reqId)
    if (msg.type === 'media_begin' && t.kind === 'media' && !MEDIA_SERVED_MIMES.has(msg.mime)) {
      this.deps.toRunner(runner, { type: 'media_cancel', reqId: msg.reqId })
      this.toConsole(t.ws, { type: 'media_error', reqId: t.clientReq, reason: 'bad_type' })
      this.finish(msg.reqId)
      return
    }
    this.toConsole(t.ws, { ...msg, reqId: t.clientReq })
    if (msg.type === 'media_end' || msg.type === 'media_error') this.finish(msg.reqId)
  }

  /** The console socket closed: cancel its transfers on the runner. */
  consoleGone(ws: WebSocket): void {
    const runner = this.deps.runner()
    const hubReqs = new Set([...(this.consoleStates.get(ws)?.active.values() ?? []), ...Object.keys(readAtt(ws).media ?? {})])
    for (const hubReq of hubReqs) {
      if (runner) this.deps.toRunner(runner, { type: 'media_cancel', reqId: hubReq })
      this.finish(hubReq)
    }
    this.consoleStates.delete(ws)
  }

  /** The runner left: every open transfer fails. */
  runnerGone(): void {
    for (const ws of this.deps.consoles()) for (const hubReq of Object.keys(readAtt(ws).media ?? {})) this.rehydrate(hubReq)
    for (const [hubReq, t] of [...this.transfers]) {
      this.toConsole(t.ws, { type: 'media_error', reqId: t.clientReq, reason: 'runner_offline' })
      this.finish(hubReq)
    }
  }

  // ---- bookkeeping ----------------------------------------------------------------------

  private consoleState(ws: WebSocket): ConsoleMedia {
    let s = this.consoleStates.get(ws)
    if (!s) {
      // After a wake: the open transfers come back from the socket's attachment.
      const active = new Map(Object.entries(readAtt(ws).media ?? {}).map(([hub, v]) => [v.c, hub]))
      s = { active, starts: [] }
      this.consoleStates.set(ws, s)
    }
    return s
  }

  private track(hubReq: string, ws: WebSocket, clientReq: string, kind: Kind): void {
    this.consoleState(ws).active.set(clientReq, hubReq)
    this.transfers.set(hubReq, { ws, clientReq, kind, timer: this.idleTimer(hubReq) })
    const att = readAtt(ws)
    writeAtt(ws, { ...att, media: { ...(att.media ?? {}), [hubReq]: { c: clientReq, k: kind } } })
  }

  private findInAttachment(ws: WebSocket, clientReq: string): string | undefined {
    const hit = Object.entries(readAtt(ws).media ?? {}).find(([, v]) => v.c === clientReq)
    return hit?.[0]
  }

  /** A transfer this (woken) instance does not know: look for the socket that holds it. */
  private rehydrate(hubReq: string): Transfer | undefined {
    const known = this.transfers.get(hubReq)
    if (known) return known
    for (const ws of this.deps.consoles()) {
      const entry = readAtt(ws).media?.[hubReq]
      if (!entry) continue
      const t: Transfer = { ws, clientReq: entry.c, kind: entry.k, timer: this.idleTimer(hubReq) }
      this.transfers.set(hubReq, t)
      this.consoleState(ws).active.set(entry.c, hubReq)
      return t
    }
    return undefined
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
    if (t) {
      clearTimeout(t.timer)
      this.transfers.delete(hubReq)
      this.consoleStates.get(t.ws)?.active.delete(t.clientReq)
    }
    for (const ws of t ? [t.ws] : this.deps.consoles()) {
      const att = readAtt(ws)
      if (!att.media?.[hubReq]) continue
      const { [hubReq]: gone, ...rest } = att.media
      void gone
      writeAtt(ws, { ...att, media: rest })
      for (const [c, h] of this.consoleStates.get(ws)?.active ?? []) if (h === hubReq) this.consoleStates.get(ws)?.active.delete(c)
    }
  }

  private toConsole(ws: WebSocket, msg: MediaFrame): void {
    this.deps.sendRaw(ws, JSON.stringify(msg))
  }
}
