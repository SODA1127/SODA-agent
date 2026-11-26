// Media relay inside RunnerHub: a console asks for a media ref (fetch_media) or a file (fetch_file,
// with a step-up ticket) on its session stream socket, the runner answers with media_begin →
// media_chunk × N → media_end | media_error, and the hub passes each frame on at once. Nothing is
// stored but the one-use download tickets. The hub swaps request ids, so a console only ever sees
// (and can only ack or cancel) its own transfers.
//
// Flow control (security review I1): the hub counts the chunks it forwarded per transfer and drops
// any console ack at or above that count; a runner chunk more than MEDIA_WINDOW past the last ack
// the hub passed on ends the transfer (`bad_frame`). So no console can make the hub buffer a video.
//
// Hibernation: the hub can be evicted between two frames. Each console socket keeps its open
// transfers (hub reqId → console reqId, kind, forwarded count, last ack) in the `media` field of its
// serialized attachment (merged beside `hist`, `catalogAt`, `console`), so a frame or an ack that
// arrives after a wake still finds its socket and its window. Tickets live in DO storage.
//
// Tickets (M1) are bound to the console login (a hash of its session cookie, which the worker puts
// on the stream socket), the session, the ref and the step-up (its cookie hash and expiry).
//
// Limits: per socket MEDIA_MAX_ACTIVE at once and MEDIA_PER_MINUTE starts a minute; for the whole
// hub HUB_MAX_ACTIVE and HUB_PER_MINUTE (M4) — all `rate_limited`. The minute counts live in the
// socket attachment (`mstarts`) and DO storage (`media:starts`), so a wake does not reset them (N2).
// A transfer with no runner frame for MEDIA_IDLE_MS ends with `timeout`.
//
// Outbound buffering (N3): Workers' WebSocket has no bufferedAmount, so the hub bounds what a socket
// can have forwarded but not yet acked. Each socket has SOCKET_CREDIT chunks of credit; a new
// transfer gets the free credit as its runner window (at least 1, so a small preview never waits),
// and acks pass through one for one, so a socket never holds more than SOCKET_CREDIT + 2 chunks.
// Each chunk is checked against its transfer's window and the socket's undelivered bytes.
//
// Step-up (N5): the worker records the current step-up of each login (`su:<login>`: cookie hash,
// expiry) when it is verified and clears it on 즉시 잠금 and logout. A ticket is granted and redeemed
// only while that record is the one it was made with, so a lock or an expiry voids every ticket.

import { DOWNLOAD_TICKET_MS, MEDIA_SERVED_MIMES, SESSION_ID_RE, type HubToRunner, type MediaFrame, type MediaRequest } from './protocol'

export const MEDIA_MAX_ACTIVE = 3
export const MEDIA_PER_MINUTE = 60
export const HUB_MAX_ACTIVE = 6
export const HUB_PER_MINUTE = 120
/** Chunks the runner may send past the last ack (its own WINDOW). */
export const MEDIA_WINDOW = 4
/** Chunks one socket may have in flight, shared by its transfers (each still gets at least 1). */
export const SOCKET_CREDIT = 4
const CHUNK_RAW_MAX = 512 * 1024
/** Undelivered bytes a socket may hold: the credit plus one chunk for each other transfer. */
export const SOCKET_BUFFER_MAX = (SOCKET_CREDIT + MEDIA_MAX_ACTIVE - 1) * CHUNK_RAW_MAX
const HUB_STARTS_KEY = 'media:starts'
/** Below the console's own 30 s, so the console hears why. */
export const MEDIA_IDLE_MS = 25_000
export const CONSOLE_ID_RE = /^[a-f0-9]{64}$/

type Kind = 'media' | 'file'

interface Transfer {
  ws: WebSocket
  clientReq: string
  kind: Kind
  /** Chunks forwarded to the console. */
  sent: number
  /** Highest ack passed on to the runner. */
  acked: number
  /** The runner window this transfer got from the socket's credit. */
  window: number
  /** Raw sizes of chunks forwarded and not yet acked, oldest first. */
  sizes: number[]
  timer: ReturnType<typeof setTimeout>
}

interface ConsoleMedia {
  /** console reqId → hub reqId */
  active: Map<string, string>
  starts: number[]
}

interface Entry {
  c: string
  k: Kind
  n?: number
  a?: number
  w?: number
  sz?: number[]
}

/** The relay's part of a console socket's attachment (other keys are kept as they are). */
interface SocketAttachment {
  media?: Record<string, Entry>
  console?: string
  /** Fetch start times of this socket in the last minute. */
  mstarts?: number[]
  [k: string]: unknown
}

interface Ticket {
  sessionId: string
  ref: string
  exp: number
  console: string
  stepUp: string
}

export interface GrantInput {
  sessionId: string
  ref: string
  /** sha256 of the console's session cookie. */
  console: string
  /** sha256 of the step-up cookie and its expiry (ms). */
  stepUp: string
  stepUpExp: number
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

/** Lower-case hex sha256 of a string (cookie hashes for ticket binding). */
export async function sha256Hex(text: string): Promise<string> {
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, '0')).join('')
}

const readAtt = (ws: WebSocket): SocketAttachment => {
  try {
    const a = typeof ws.deserializeAttachment === 'function' ? ws.deserializeAttachment() : null
    return a && typeof a === 'object' ? (a as SocketAttachment) : {}
  } catch {
    return {}
  }
}

/** Merges `patch` into the socket's attachment; other fields (hist, catalogAt…) stay. */
const patchAtt = (ws: WebSocket, patch: Partial<SocketAttachment>): void => {
  try {
    if (typeof ws.serializeAttachment === 'function') ws.serializeAttachment({ ...readAtt(ws), ...patch })
  } catch {
    // closed socket: nothing to keep
  }
}

const ticketKey = (t: string) => `dl:${t}`
const stepUpKey = (login: string) => `su:${login}`

interface CurrentStepUp {
  stepUp: string
  exp: number
}

/** Raw bytes of a base64 chunk. */
const rawSize = (b64: string) => Math.floor((b64.length * 3) / 4) - (b64.endsWith('==') ? 2 : b64.endsWith('=') ? 1 : 0)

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

  /** Records which console login a stream socket belongs to (set once, when it is accepted). */
  setConsole(ws: WebSocket, consoleId: string | undefined): void {
    if (consoleId && CONSOLE_ID_RE.test(consoleId)) patchAtt(ws, { console: consoleId })
  }

  /** The worker verified (or cleared: `null`) a login's step-up. */
  async setStepUp(login: string, current: CurrentStepUp | null): Promise<void> {
    if (!CONSOLE_ID_RE.test(login)) return
    if (current) await this.deps.storage.put(stepUpKey(login), current)
    else await this.deps.storage.delete(stepUpKey(login))
  }

  /** Is `stepUp` (a cookie hash) the login's current, unexpired step-up? */
  private async stepUpCurrent(login: string, stepUp: string): Promise<boolean> {
    const cur = await this.deps.storage.get<CurrentStepUp>(stepUpKey(login))
    return !!cur && cur.stepUp === stepUp && cur.exp >= this.deps.now()
  }

  /** A one-use download ticket, after the worker checked same origin and the step-up; null when that step-up is not current. */
  async grant(g: GrantInput): Promise<{ ticket: string; expiresAt: string } | null> {
    if (!(await this.stepUpCurrent(g.console, g.stepUp))) return null
    const ticket = [...crypto.getRandomValues(new Uint8Array(16))].map((b) => b.toString(16).padStart(2, '0')).join('')
    const now = this.deps.now()
    // Tickets nobody used: gone after they expire.
    for (const [key, t] of await this.deps.storage.list<Ticket>({ prefix: 'dl:' })) if (t.exp < now) await this.deps.storage.delete(key)
    const exp = Math.min(now + DOWNLOAD_TICKET_MS, g.stepUpExp)
    const t: Ticket = { sessionId: g.sessionId, ref: g.ref, exp, console: g.console, stepUp: g.stepUp }
    await this.deps.storage.put(ticketKey(ticket), t)
    return { ticket, expiresAt: new Date(exp).toISOString() }
  }

  /** A message from a console's stream socket for `sessionId` (from the socket's tag, not the message). */
  async fromConsole(ws: WebSocket, sessionId: string, msg: MediaRequest): Promise<void> {
    const state = this.consoleState(ws)
    if (msg.type === 'fetch_media' || msg.type === 'fetch_file') {
      const fail = (reason: string) => this.toConsole(ws, { type: 'media_error', reqId: msg.reqId, reason })
      // A subagent chat (`<sid>.agent.<id>`) has no ref map of its own: no fetches from it.
      if (!SESSION_ID_RE.test(sessionId) || msg.sessionId !== sessionId) return fail('bad_request')
      if (state.active.has(msg.reqId)) return fail('bad_request')
      if (msg.type === 'fetch_file') {
        // The ticket is spent whatever happens next: one ticket, one try.
        const t = await this.deps.storage.get<Ticket>(ticketKey(msg.ticket))
        if (t) await this.deps.storage.delete(ticketKey(msg.ticket))
        const owner = readAtt(ws).console
        const valid = t && t.exp >= this.deps.now() && t.sessionId === sessionId && t.ref === msg.ref && !!owner && t.console === owner
        if (!valid || !(await this.stepUpCurrent(t.console, t.stepUp))) return fail('stepup_required')
      }
      const runner = this.deps.runner()
      if (!runner) return fail('runner_offline')
      const now = this.deps.now()
      const mine = (readAtt(ws).mstarts ?? []).filter((t) => now - t < 60_000)
      const all = ((await this.deps.storage.get<number[]>(HUB_STARTS_KEY)) ?? []).filter((t) => now - t < 60_000)
      if (state.active.size >= MEDIA_MAX_ACTIVE || mine.length >= MEDIA_PER_MINUTE) return fail('rate_limited')
      if (this.hubActive() >= HUB_MAX_ACTIVE || all.length >= HUB_PER_MINUTE) return fail('rate_limited')
      patchAtt(ws, { mstarts: [...mine, now] })
      await this.deps.storage.put(HUB_STARTS_KEY, [...all, now])
      const hubReq = this.deps.newReqId()
      const kind: Kind = msg.type === 'fetch_file' ? 'file' : 'media'
      const window = Math.max(1, Math.min(MEDIA_WINDOW, SOCKET_CREDIT - this.creditUsed(ws)))
      this.track(hubReq, ws, msg.reqId, kind, window)
      if (msg.type === 'fetch_file') {
        this.deps.toRunner(runner, { type: 'fetch_file', reqId: hubReq, sessionId, ref: msg.ref, stepUp: true, window })
      } else {
        const { type, ref, variant } = msg
        this.deps.toRunner(runner, { type, reqId: hubReq, sessionId, ref, ...(variant ? { variant } : {}), window })
      }
      return
    }
    const hubReq = state.active.get(msg.reqId) ?? this.findInAttachment(ws, msg.reqId)
    const t = hubReq ? this.rehydrate(hubReq) : undefined
    if (!hubReq || !t) return
    const runner = this.deps.runner()
    if (msg.type === 'media_ack') {
      // Only chunks this hub forwarded can be acked; anything else is dropped (I1).
      if (msg.index >= t.sent || msg.index <= t.acked) return
      t.sizes = t.sizes.slice(msg.index - t.acked)
      t.acked = msg.index
      this.save(hubReq, t)
      if (runner) this.deps.toRunner(runner, { type: 'media_ack', reqId: hubReq, index: msg.index })
      return
    }
    if (runner) this.deps.toRunner(runner, { type: 'media_cancel', reqId: hubReq })
    this.finish(hubReq)
  }

  /** A media frame from the runner: pass it to the console that asked, under its own reqId. */
  fromRunner(runner: WebSocket, msg: MediaFrame): void {
    const t = this.rehydrate(msg.reqId)
    if (!t) {
      // Nobody waits (the console left or timed out): stop the runner from sending more.
      if (msg.type === 'media_begin' || msg.type === 'media_chunk') this.deps.toRunner(runner, { type: 'media_cancel', reqId: msg.reqId })
      return
    }
    clearTimeout(t.timer)
    t.timer = this.idleTimer(msg.reqId)
    const cut = (reason: string) => {
      this.deps.toRunner(runner, { type: 'media_cancel', reqId: msg.reqId })
      this.toConsole(t.ws, { type: 'media_error', reqId: t.clientReq, reason })
      this.finish(msg.reqId)
    }
    if (msg.type === 'media_begin' && t.kind === 'media' && !MEDIA_SERVED_MIMES.has(msg.mime)) return cut('bad_type')
    if (msg.type === 'media_chunk') {
      if (msg.index !== t.sent || msg.index > t.acked + t.window) return cut('bad_frame')
      const size = rawSize(msg.data)
      if (this.undeliveredBytes(t.ws) + size > SOCKET_BUFFER_MAX) return cut('bad_frame')
      t.sent += 1
      t.sizes = [...t.sizes, size]
      this.save(msg.reqId, t)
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

  /** Bytes forwarded to this socket and not yet acked by it, over its transfers. */
  undeliveredBytes(ws: WebSocket): number {
    let n = 0
    for (const e of Object.values(readAtt(ws).media ?? {})) for (const s of e.sz ?? []) n += s
    return n
  }

  // ---- bookkeeping ----------------------------------------------------------------------

  /** Chunk credit the socket's open transfers hold. */
  private creditUsed(ws: WebSocket): number {
    let n = 0
    for (const e of Object.values(readAtt(ws).media ?? {})) n += e.w ?? MEDIA_WINDOW
    return n
  }

  /** Open transfers over all sockets (the attachments survive a wake; memory may not). */
  private hubActive(): number {
    const ids = new Set(this.transfers.keys())
    for (const ws of this.deps.consoles()) for (const id of Object.keys(readAtt(ws).media ?? {})) ids.add(id)
    return ids.size
  }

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

  private track(hubReq: string, ws: WebSocket, clientReq: string, kind: Kind, window: number): void {
    this.consoleState(ws).active.set(clientReq, hubReq)
    const t: Transfer = { ws, clientReq, kind, sent: 0, acked: -1, window, sizes: [], timer: this.idleTimer(hubReq) }
    this.transfers.set(hubReq, t)
    this.save(hubReq, t)
  }

  /** Writes one transfer's entry into its socket's attachment. */
  private save(hubReq: string, t: Transfer): void {
    const media = readAtt(t.ws).media ?? {}
    patchAtt(t.ws, { media: { ...media, [hubReq]: { c: t.clientReq, k: t.kind, n: t.sent, a: t.acked, w: t.window, sz: t.sizes } } })
  }

  private findInAttachment(ws: WebSocket, clientReq: string): string | undefined {
    const hit = Object.entries(readAtt(ws).media ?? {}).find(([, v]) => v.c === clientReq)
    return hit?.[0]
  }

  /** The transfer, from memory or (after a wake) from the socket attachment that holds it. */
  private rehydrate(hubReq: string): Transfer | undefined {
    const known = this.transfers.get(hubReq)
    if (known) return known
    for (const ws of this.deps.consoles()) {
      const e = readAtt(ws).media?.[hubReq]
      if (!e) continue
      const t: Transfer = {
        ws, clientReq: e.c, kind: e.k, sent: e.n ?? 0, acked: e.a ?? -1, window: e.w ?? 1, sizes: e.sz ?? [], timer: this.idleTimer(hubReq),
      }
      this.transfers.set(hubReq, t)
      this.consoleState(ws).active.set(e.c, hubReq)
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
      const media = readAtt(ws).media
      if (!media?.[hubReq]) continue
      const { [hubReq]: gone, ...rest } = media
      void gone
      patchAtt(ws, { media: rest })
      for (const [c, h] of this.consoleStates.get(ws)?.active ?? []) if (h === hubReq) this.consoleStates.get(ws)?.active.delete(c)
    }
  }

  private toConsole(ws: WebSocket, msg: MediaFrame): void {
    this.deps.sendRaw(ws, JSON.stringify(msg))
  }
}
