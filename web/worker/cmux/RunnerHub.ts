// RunnerHub: one Durable Object instance ("default") that relays cmux sessions
// from the Mac soda-runner to console viewers. WebSocket Hibernation API.
//
// Storage holds `lastSeen`, the sessions and projects lists, the runner's remote
// state, open permission asks (`ask:<id>`, deleted when closed) and the last TOTP
// step used, and the newest `/` menu of up to 20 sessions (`catalog:<id>`: names and
// descriptions only, replayed to new viewers after hibernation). Transcript events stay in memory (last 500 per session) and are lost on
// hibernation or eviction; the hub then asks the runner for a backlog again.
//
// Downloads: `POST /download_grant` (step-up checked by the worker) gives a one-use ticket that a
// stream socket's `fetch_file` must carry; only then is `stepUp: true` sent to the runner.
// Media: a session stream socket may send `fetch_media` / `media_ack` / `media_cancel`; the
// runner's media_* frames go back to that socket only (mediaRelay.ts). Never stored.
//
// Remote control: `POST /command` forwards one write command to the runner with a
// `reqId` and waits for its `command_result`. Consoles on `/live` get the runner
// state and every open permission ask on connect, then live updates.

import { EventBuffer } from './buffer'
import { parseSince, planJoin, planLeave, planResubscribe, runnerOnline } from './hubLogic'
import { CONSOLE_ID_RE, MediaRelay } from './mediaRelay'
import {
  byteLength,
  eventFrames,
  MAX_FRAME_BYTES,
  MEDIA_REF_RE,
  parseConsoleCommand,
  parseMediaRequest,
  parseConsoleStreamMessage,
  parseRunnerMessage,
  PING,
  PONG,
  isSubStream,
  SESSION_ID_RE,
  STREAM_ID_RE,
  type CmuxAsk,
  type CmuxEvent,
  type HistoryPage,
  type CmuxSessionItem,
  type CmuxSessionList,
  type CmuxWorkspace,
  type CmuxWorkspaceList,
  type ConsoleCommand,
  type ConsoleMessage,
  type HubToRunner,
  type LiveMessage,
  type RemoteState,
  type RepoProject,
  type RepoProjectList,
  type SlashEntry,
} from './protocol'

export const RUNNER_TAG = 'runner'
export const CONSOLE_TAG = 'console'
export const LIVE_TAG = 'live'
/** An ask older than this is gone on the runner side (120 s + slack), even if the close was lost. */
export const ASK_TTL_MS = 135_000
/** A chat socket may ask for the `/` menu at most this often. */
export const CATALOG_REQUEST_MS = 10_000
const MAX_OPEN_ASKS = 50
const COMMAND_TIMEOUT_MS: Record<ConsoleCommand['type'], number> = {
  send_message: 30_000,
  // sidebar check, type, Enter, then up to 2 s of screen reads.
  send_slash: 20_000,
  read_screen: 15_000,
  send_key: 15_000,
  create_session: 60_000,
  create_project: 90_000,
  permission_decision: 15_000,
  trust_folder: 20_000,
  close_session: 20_000,
  attach_begin: 20_000,
  attach_chunk: 30_000,
  // HEIC conversion and video frames run before the answer.
  attach_end: 180_000,
  attach_abort: 15_000,
}

export interface CommandResult {
  ok: boolean
  error?: string
  data?: unknown
}

/** HTTP status for a runner error code. */
export function commandStatus(r: CommandResult): number {
  if (r.ok) return 200
  switch (r.error) {
    case 'bad_input':
    case 'bad_name':
    case 'bad_path':
    case 'bad_request':
    case 'bad_session_id':
    case 'size_mismatch':
    case 'sha_mismatch':
    case 'unknown_command':
    case 'bad_key':
      return 400
    case 'bad_type':
      return 415
    case 'unknown_upload':
      return 404
    case 'out_of_order':
    case 'busy':
    case 'not_idle':
    case 'prompt_busy':
    case 'needs_trust':
      return 409
    case 'too_large':
      return 413
    case 'outside_roots':
    case 'remote_disabled':
    case 'not_runner_session':
      return 403
    case 'unknown_session':
    case 'not_found':
      return 404
    case 'exists':
    case 'session_ended':
    case 'ask_closed':
    case 'not_trust_pending':
    case 'trust_prompt_gone':
    case 'trust_path_mismatch':
    case 'trust_option_unclear':
    case 'trust_prompt_changed':
    case 'trust_still_showing':
      return 409
    case 'rate_limited':
      return 429
    case 'runner_offline':
      return 503
    case 'timeout':
      return 504
    default:
      return 502
  }
}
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
  /** Last `/` menu per session. Also in storage (`catalog:<id>`, newest ids in `catalogOrder`), so it
   *  survives hibernation; this map is the warm copy. */
  private readonly catalogs = new Map<string, SlashEntry[]>()
  private sessions: CmuxSessionItem[] | undefined
  private projects: RepoProject[] | undefined
  private workspaces: CmuxWorkspace[] | undefined
  private remote: RemoteState | undefined
  private lastSeen = 0
  private lastSeenWritten = 0
  private readonly waiting = new Map<string, { resolve: (r: CommandResult) => void; timer: ReturnType<typeof setTimeout> }>()
  /** Media fetches in flight (Claude → console), forwarded frame by frame. */
  readonly media: MediaRelay

  constructor(ctx: HubState, _env?: unknown, now: () => number = Date.now) {
    this.ctx = ctx
    this.now = now
    this.media = new MediaRelay({
      runner: () => this.runner(),
      consoles: () => this.ctx.getWebSockets(CONSOLE_TAG).filter((w) => !this.ctx.getTags(w).includes(LIVE_TAG)),
      storage: this.ctx.storage,
      toRunner: (runner, msg) => this.toRunner(runner, msg),
      sendRaw,
      now,
      newReqId,
    })
    if (typeof WebSocketRequestResponsePair !== 'undefined') {
      ctx.setWebSocketAutoResponse(new WebSocketRequestResponsePair(PING, PONG))
    }
  }

  async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url)
    if (url.pathname === '/sessions') return jsonResponse(await this.snapshot())
    if (url.pathname === '/projects') return jsonResponse(await this.projectList())
    if (url.pathname === '/workspaces') return jsonResponse(await this.workspaceList())
    if (url.pathname === '/command' && request.method === 'POST') {
      const body = (await request.json().catch(() => null)) as { type?: ConsoleCommand['type'] } | null
      const type = body?.type
      if (!type || !(type in COMMAND_TIMEOUT_MS)) return jsonResponse({ ok: false, error: 'bad_request' }, 400)
      const cmd = parseConsoleCommand(type, body)
      if ('error' in cmd) return jsonResponse({ ok: false, error: cmd.error }, 400)
      const result = await this.command(cmd)
      return jsonResponse(result, commandStatus(result))
    }
    if (url.pathname === '/download_grant' && request.method === 'POST') {
      // The worker checked the session, same origin and the step-up before it came here, and binds
      // the ticket to the console login and the step-up (hashes of their cookies).
      const b = ((await request.json().catch(() => ({}))) ?? {}) as Record<string, unknown>
      const hex = (v: unknown) => typeof v === 'string' && CONSOLE_ID_RE.test(v)
      if (
        typeof b.sessionId !== 'string' || !SESSION_ID_RE.test(b.sessionId) || typeof b.ref !== 'string' || !MEDIA_REF_RE.test(b.ref) ||
        !hex(b.console) || !hex(b.stepUp) || !Number.isSafeInteger(b.stepUpExp)
      ) {
        return jsonResponse({ ok: false, error: 'bad_request' }, 400)
      }
      const granted = await this.media.grant({
        sessionId: b.sessionId, ref: b.ref, console: b.console as string, stepUp: b.stepUp as string, stepUpExp: b.stepUpExp as number,
      })
      // Not the login's current step-up (locked, replaced, expired, or older than this record): do it again.
      return granted ? jsonResponse(granted) : jsonResponse({ ok: false, error: 'stepup_required' }, 401)
    }
    if (url.pathname === '/stepup/current' && request.method === 'POST') {
      // The worker: a step-up was verified ({console, stepUp, exp}) or locked / logged out ({console, clear}).
      const b = ((await request.json().catch(() => ({}))) ?? {}) as Record<string, unknown>
      if (typeof b.console !== 'string' || !CONSOLE_ID_RE.test(b.console)) return jsonResponse({ ok: false }, 400)
      if (b.clear === true) await this.media.setStepUp(b.console, null)
      else if (typeof b.stepUp === 'string' && CONSOLE_ID_RE.test(b.stepUp) && Number.isSafeInteger(b.exp)) {
        await this.media.setStepUp(b.console, { stepUp: b.stepUp, exp: b.exp as number })
      } else return jsonResponse({ ok: false }, 400)
      return jsonResponse({ ok: true })
    }
    if (url.pathname === '/stepup/claim' && request.method === 'POST') {
      const { step } = ((await request.json().catch(() => ({}))) ?? {}) as { step?: unknown }
      if (!Number.isSafeInteger(step)) return jsonResponse({ ok: false }, 400)
      const ok = await this.claimTotpStep(step as number)
      return jsonResponse({ ok }, ok ? 200 : 409)
    }
    if (request.headers.get('upgrade')?.toLowerCase() !== 'websocket') {
      return new Response('expected a websocket upgrade', { status: 426 })
    }
    if (url.pathname === '/runner') {
      const [client, server] = Object.values(new WebSocketPair())
      await this.acceptRunner(server)
      return new Response(null, { status: 101, webSocket: client })
    }
    if (url.pathname === '/live') {
      const [client, server] = Object.values(new WebSocketPair())
      await this.acceptLive(server)
      return new Response(null, { status: 101, webSocket: client })
    }
    if (url.pathname === '/stream') {
      const id = url.searchParams.get('session') ?? ''
      if (!STREAM_ID_RE.test(id)) return new Response('bad session id', { status: 400 })
      const [client, server] = Object.values(new WebSocketPair())
      this.acceptConsole(server, id, parseSince(url.searchParams.get('since')), url.searchParams.get('console') ?? undefined)
      return new Response(null, { status: 101, webSocket: client })
    }
    return new Response('not found', { status: 404 })
  }

  // ---- older history --------------------------------------------------------

  /** A message on a chat socket: an older page, or a missing `/` menu. */
  private async consoleRequest(ws: WebSocket, tags: string[], text: string): Promise<void> {
    const session = tags.find((t) => t.startsWith('s:'))?.slice(2)
    const req = session ? parseConsoleStreamMessage(text) : null
    if (!session || !req) return
    if (req.type === 'catalog_request') {
      if (!isSubStream(session)) await this.catalogRequest(ws, session) // a subagent view has no `/` menu
    }
    else this.historyRequest(ws, session, req)
  }

  /**
   * `{type:'history', beforeSeq, limit, clientReqId?}` from a chat socket → the runner, with a reqId.
   * The pending reqId lives in the socket's attachment (not in memory), so the answer still finds
   * its socket after the hub was evicted and woke up again. A newer request replaces an older one.
   */
  private historyRequest(ws: WebSocket, session: string, req: { beforeSeq: number; limit: number; clientReqId?: string }): void {
    const echo = req.clientReqId ? { clientReqId: req.clientReqId } : {}
    const runner = this.runner()
    if (!runner) {
      setHist(ws, undefined)
      send(ws, { type: 'history', events: [], fromSeq: 0, toSeq: 0, hasMore: true, final: true, error: 'runner_offline', ...echo })
      return
    }
    const reqId = newReqId()
    setHist(ws, { reqId, at: this.now(), ...echo })
    this.toRunner(runner, { type: 'history', reqId, sessionId: session, beforeSeq: req.beforeSeq, limit: req.limit })
  }

  // ---- slash catalog ----------------------------------------------------------

  /** `{type:'catalog_request'}`: the stored menu now (if any) and a fresh one from the runner. At most
   *  one per CATALOG_REQUEST_MS per socket. */
  private async catalogRequest(ws: WebSocket, sessionId: string): Promise<void> {
    const now = this.now()
    const last = getAttachment(ws).catalogAt
    if (typeof last === 'number' && now - last < CATALOG_REQUEST_MS) return
    patchAttachment(ws, { catalogAt: now })
    const stored = await this.storedCatalog(sessionId)
    if (stored) send(ws, { type: 'catalog', items: stored })
    this.toRunnerIfOnline({ type: 'catalog', sessionId })
  }

  private async storedCatalog(sessionId: string): Promise<SlashEntry[] | undefined> {
    const warm = this.catalogs.get(sessionId)
    if (warm) return warm
    const stored = await this.ctx.storage.get<SlashEntry[]>(catalogKey(sessionId))
    if (stored) this.catalogs.set(sessionId, stored)
    return stored
  }

  /** Keeps the newest catalog of a session; at most MAX_BUFFERED_SESSIONS sessions, oldest out. */
  private async saveCatalog(sessionId: string, items: SlashEntry[]): Promise<void> {
    this.catalogs.set(sessionId, items)
    const order = ((await this.ctx.storage.get<string[]>('catalogOrder')) ?? []).filter((id) => id !== sessionId)
    order.push(sessionId)
    const gone = order.splice(0, Math.max(0, order.length - MAX_BUFFERED_SESSIONS))
    await this.ctx.storage.put(catalogKey(sessionId), items)
    await this.ctx.storage.put('catalogOrder', order)
    for (const id of gone) {
      this.catalogs.delete(id)
      await this.ctx.storage.delete(catalogKey(id))
    }
  }

  /** After hibernation the warm copy is gone: a new viewer gets the stored one. */
  private async replayCatalog(ws: WebSocket, sessionId: string): Promise<void> {
    const items = await this.storedCatalog(sessionId)
    if (items && ws.readyState === OPEN) send(ws, { type: 'catalog', items })
  }

  /** A history frame goes only to the socket that asked; it never touches the live buffer. */
  private historyAnswer(sessionId: string, events: CmuxEvent[], page: HistoryPage): void {
    const ws = this.ctx.getWebSockets(sessionTag(sessionId)).find((w) => getHist(w)?.reqId === page.reqId)
    if (!ws) return // superseded, failed already, or the socket is gone: the console times out and retries
    const hist = getHist(ws)!
    if (page.final) setHist(ws, undefined)
    // The runner already split the page into frames under the size cap: forward each one as is.
    const { reqId: _reqId, ...info } = page
    send(ws, { type: 'history', events, ...info, ...(hist.clientReqId ? { clientReqId: hist.clientReqId } : {}) })
  }

  /** The runner left or reconnected: pages it was reading will never come. Tell every asker now. */
  private failHistory(error: string): void {
    for (const ws of this.ctx.getWebSockets(CONSOLE_TAG)) {
      const hist = getHist(ws)
      if (!hist) continue
      setHist(ws, undefined)
      send(ws, { type: 'history', events: [], fromSeq: 0, toSeq: 0, hasMore: true, final: true, error, ...(hist.clientReqId ? { clientReqId: hist.clientReqId } : {}) })
    }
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

  /** `consoleId`: hash of the console's session cookie (the worker sets it); download tickets are bound to it. */
  acceptConsole(ws: WebSocket, sessionId: string, since: number, consoleId?: string): void {
    const viewersBefore = this.ctx.getWebSockets(sessionTag(sessionId)).length
    this.ctx.acceptWebSocket(ws, [CONSOLE_TAG, sessionTag(sessionId)])
    this.media.setConsole(ws, consoleId)
    const runner = this.runner()
    send(ws, { type: 'runner', online: !!runner })
    const catalog = this.catalogs.get(sessionId)
    if (catalog) send(ws, { type: 'catalog', items: catalog })
    else void this.replayCatalog(ws, sessionId)
    const buffer = this.buffers.get(sessionId)
    if (buffer) for (const frame of eventFrames(buffer.since(since))) sendRaw(ws, frame)
    // State, not history: the newest tasks snapshot goes to every new viewer, whatever its `since`.
    if (buffer?.tasks) for (const frame of eventFrames([buffer.tasks])) sendRaw(ws, frame)
    const plan = planJoin({ viewersBefore, buffer: buffer?.info(), since })
    if (plan.subscribe && runner) {
      this.toRunner(runner, { type: 'subscribe', sessionId, ...(plan.since !== undefined ? { since: plan.since } : {}) })
    }
  }

  /** A console's app-wide socket: runner state and open asks now, then updates. */
  async acceptLive(ws: WebSocket): Promise<void> {
    this.ctx.acceptWebSocket(ws, [CONSOLE_TAG, LIVE_TAG])
    send(ws, { type: 'runner', online: !!this.runner(), ...(await this.remoteState()) })
    send(ws, { type: 'asks', items: await this.openAsks() })
    const items = await this.storedWorkspaces()
    if (items.length) send(ws, { type: 'workspaces', items })
  }

  async webSocketMessage(ws: WebSocket, message: string | ArrayBuffer): Promise<void> {
    const size = byteLength(message)
    if (size > MAX_FRAME_BYTES) {
      console.warn(`cmux hub: dropped a ${size}-byte frame (limit ${MAX_FRAME_BYTES})`)
      return
    }
    const tags = this.ctx.getTags(ws)
    if (!tags.includes(RUNNER_TAG)) {
      // Consoles are view-only; pings are answered by the auto-response. A chat socket may ask
      // for an older page, its `/` menu, or media of its own session.
      if (typeof message === 'string') {
        const session = tags.find((t) => t.startsWith('s:'))
        const media = session ? parseMediaRequest(message) : null
        if (session && media) await this.media.fromConsole(ws, session.slice(2), media)
        else await this.consoleRequest(ws, tags, message)
      }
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
        // A new runner connection: whatever the old one was reading for history is lost.
        this.failHistory('runner_reconnected')
        if (msg.remote) await this.setRemote(msg.remote)
        // The runner denied every ask when the link dropped; it re-sends any that are still open.
        await this.clearAsks('runner_offline')
        this.broadcastAll({ type: 'runner', online: true })
        this.broadcastLive({ type: 'runner', online: true, ...(await this.remoteState()) })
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
        if (msg.history) {
          this.historyAnswer(msg.sessionId, msg.events, msg.history)
          return
        }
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
        // Every tasks snapshot is forwarded (the runner re-sends it with the same seq).
        const snapshot = msg.events.findLast((e) => e.kind === 'tasks')
        if (snapshot) buffer.tasks = snapshot
        if (added.length || snapshot) {
          const frames = eventFrames(snapshot ? [...added, snapshot] : added)
          for (const v of viewers) for (const f of frames) sendRaw(v, f)
        }
        return
      }
      case 'catalog': {
        await this.saveCatalog(msg.sessionId, msg.items)
        for (const v of this.ctx.getWebSockets(sessionTag(msg.sessionId))) send(v, { type: 'catalog', items: msg.items })
        return
      }
      case 'unavailable':
        for (const v of this.ctx.getWebSockets(sessionTag(msg.sessionId))) send(v, { type: 'unavailable', reason: msg.reason })
        return
      case 'status':
        await this.setRemote(msg.remote)
        this.broadcastLive({ type: 'runner', online: true, remote: msg.remote })
        return
      case 'projects':
        this.projects = msg.items
        await this.ctx.storage.put('projects', msg.items)
        return
      case 'workspaces':
        this.workspaces = msg.items
        await this.ctx.storage.put('workspaces', msg.items)
        this.broadcastLive({ type: 'workspaces', items: msg.items })
        return
      case 'command_result': {
        const w = this.waiting.get(msg.reqId)
        if (!w) return
        this.waiting.delete(msg.reqId)
        clearTimeout(w.timer)
        w.resolve({ ok: msg.ok, ...(msg.error ? { error: msg.error } : {}), ...(msg.data !== undefined ? { data: msg.data } : {}) })
        return
      }
      case 'permission_ask': {
        if ((await this.openAsks()).length >= MAX_OPEN_ASKS) return // the runner times it out (deny)
        await this.ctx.storage.put(askKey(msg.ask.askId), msg.ask)
        this.broadcastLive({ type: 'ask', ask: msg.ask })
        return
      }
      case 'permission_closed':
        await this.ctx.storage.delete(askKey(msg.askId))
        this.broadcastLive({ type: 'ask_closed', askId: msg.askId, by: msg.by })
        return
      case 'media_begin':
      case 'media_chunk':
      case 'media_end':
      case 'media_error':
        this.media.fromRunner(ws, msg)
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
        this.broadcastLive({ type: 'runner', online: false, ...(await this.remoteState()) })
        this.failWaiting('runner_offline')
        this.media.runnerGone()
        this.failHistory('runner_offline')
        await this.clearAsks('runner_offline')
        await this.ctx.storage.put('lastSeen', Math.max(this.lastSeen, await this.storedLastSeen()))
      }
      return
    }
    const tag = tags.find((t) => t.startsWith('s:'))
    if (!tag) return // a /live socket: nothing to unsubscribe
    this.media.consoleGone(ws)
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
      ...(await this.remoteState()),
    }
  }

  async projectList(): Promise<RepoProjectList> {
    const items = this.projects ?? (await this.ctx.storage.get<RepoProject[]>('projects')) ?? []
    this.projects = items
    const { runnerOnline } = await this.snapshot()
    return { runnerOnline, items, ...(await this.remoteState()) }
  }

  async workspaceList(): Promise<CmuxWorkspaceList> {
    const items = await this.storedWorkspaces()
    const { runnerOnline, lastSeen } = await this.snapshot()
    return { runnerOnline, lastSeen, items }
  }

  private async storedWorkspaces(): Promise<CmuxWorkspace[]> {
    this.workspaces ??= (await this.ctx.storage.get<CmuxWorkspace[]>('workspaces')) ?? []
    return this.workspaces
  }

  // ---- remote control -------------------------------------------------------

  /** Sends one write command to the runner and waits for its result. */
  async command(cmd: ConsoleCommand): Promise<CommandResult> {
    const runner = this.runner()
    if (!runner) return { ok: false, error: 'runner_offline' }
    if (cmd.type === 'permission_decision' && !(await this.ctx.storage.get(askKey(cmd.askId)))) {
      return { ok: false, error: 'ask_closed' }
    }
    const reqId = newReqId()
    const result = new Promise<CommandResult>((resolve) => {
      const timer = setTimeout(() => {
        this.waiting.delete(reqId)
        resolve({ ok: false, error: 'timeout' })
      }, COMMAND_TIMEOUT_MS[cmd.type])
      this.waiting.set(reqId, { resolve, timer })
    })
    this.toRunner(runner, { ...cmd, reqId })
    if (cmd.type === 'create_project' || cmd.type === 'create_session' || cmd.type === 'close_session') {
      void result.then((r) => r.ok && this.toRunnerIfOnline({ type: 'list_projects', reqId: newReqId() }))
    }
    return result
  }

  /** TOTP replay guard: a step is accepted once, and never one at or below the last used. */
  async claimTotpStep(step: number): Promise<boolean> {
    const last = (await this.ctx.storage.get<number>('totpLastStep')) ?? -1
    if (step <= last) return false
    await this.ctx.storage.put('totpLastStep', step)
    return true
  }

  private async remoteState(): Promise<{ remote?: RemoteState }> {
    this.remote ??= await this.ctx.storage.get<RemoteState>('remote')
    return this.remote ? { remote: this.remote } : {}
  }

  private async setRemote(remote: RemoteState): Promise<void> {
    this.remote = remote
    await this.ctx.storage.put('remote', remote)
  }

  async openAsks(): Promise<CmuxAsk[]> {
    const stored = await this.ctx.storage.list<CmuxAsk>({ prefix: 'ask:' })
    const now = this.now()
    const open: CmuxAsk[] = []
    for (const [key, ask] of stored) {
      if (now - Date.parse(ask.ts) > ASK_TTL_MS) await this.ctx.storage.delete(key)
      else open.push(ask)
    }
    return open.sort((a, b) => a.ts.localeCompare(b.ts))
  }

  private async clearAsks(by: string): Promise<void> {
    for (const key of (await this.ctx.storage.list({ prefix: 'ask:' })).keys()) {
      await this.ctx.storage.delete(key)
      this.broadcastLive({ type: 'ask_closed', askId: key.slice(4), by })
    }
  }

  private failWaiting(error: string): void {
    for (const [reqId, w] of this.waiting) {
      clearTimeout(w.timer)
      w.resolve({ ok: false, error })
      this.waiting.delete(reqId)
    }
  }

  private toRunnerIfOnline(msg: HubToRunner): void {
    const runner = this.runner()
    if (runner) this.toRunner(runner, msg)
  }

  private broadcastLive(msg: LiveMessage): void {
    for (const ws of this.ctx.getWebSockets(LIVE_TAG)) send(ws, msg)
  }

  /** Open runner socket, ignoring `except` (the one that is closing). */
  private runner(except?: WebSocket): WebSocket | undefined {
    return this.ctx.getWebSockets(RUNNER_TAG).find((w) => w !== except && w.readyState === OPEN)
  }

  private watchedSessions(): Set<string> {
    const ids = new Set<string>()
    for (const ws of this.ctx.getWebSockets(CONSOLE_TAG)) {
      if (this.ctx.getTags(ws).includes(LIVE_TAG)) continue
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
        if (id !== sessionId && this.ctx.getWebSockets(sessionTag(id)).length === 0) {
          this.buffers.delete(id)
          this.catalogs.delete(id) // still in storage
        }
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

  /** Session stream sockets only (live sockets get their own `runner` frame). */
  private broadcastAll(msg: ConsoleMessage): void {
    for (const ws of this.ctx.getWebSockets(CONSOLE_TAG)) if (!this.ctx.getTags(ws).includes(LIVE_TAG)) send(ws, msg)
  }
}

const askKey = (askId: string) => `ask:${askId}`
const catalogKey = (sessionId: string) => `catalog:${sessionId}`

function newReqId(): string {
  const b = crypto.getRandomValues(new Uint8Array(12))
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
}

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' },
  })
}

function send(ws: WebSocket, msg: ConsoleMessage | HubToRunner | LiveMessage): void {
  sendRaw(ws, JSON.stringify(msg))
}

function sendRaw(ws: WebSocket, text: string): void {
  try {
    ws.send(text)
  } catch {
    // The socket closed meanwhile; its close handler cleans up.
  }
}

/** Pending older-history request of a chat socket, kept in its hibernation-safe attachment. */
interface PendingHistory {
  reqId: string
  at: number
  clientReqId?: string
}

/** One attachment object per console socket, shared: `hist` (pending older page) and `catalogAt`
 *  (last `/` menu request). Each writer merges its field in; none replaces the others. */
interface SocketAttachment {
  hist?: PendingHistory
  catalogAt?: number
}

function getAttachment(ws: WebSocket): SocketAttachment {
  try {
    return (ws.deserializeAttachment?.() as SocketAttachment | null | undefined) ?? {}
  } catch {
    return {}
  }
}

function patchAttachment(ws: WebSocket, patch: Partial<SocketAttachment>): void {
  try {
    ws.serializeAttachment?.({ ...getAttachment(ws), ...patch })
  } catch {
    // a closed socket: nothing to keep
  }
}

function getHist(ws: WebSocket): PendingHistory | undefined {
  return getAttachment(ws).hist
}

function setHist(ws: WebSocket, hist: PendingHistory | undefined): void {
  patchAttachment(ws, { hist })
}
