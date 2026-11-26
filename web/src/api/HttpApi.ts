import {
  ApiError,
  type CmuxCallback,
  type CmuxLiveCallback,
  type ConsoleApi,
  type EventCallback,
  type StatusCallback,
} from './ConsoleApi'
import { fetchOverChannel, MediaFetchError } from './mediaTransfer'
import type {
  CmuxLiveMessage,
  CmuxMediaBlob,
  CmuxMediaFrame,
  FetchMediaOptions,
  CmuxSessionList,
  CmuxWorkspaceList,
  CreateCmuxSessionInput,
  CreatedCmuxSession,
  CreatedProject,
  CreateProjectInput,
  RepoProjectList,
  StepUpState,
  CmuxStreamMessage,
  CreateSprintInput,
  Decision,
  DiffFile,
  Project,
  Skill,
  SprintDetail,
  SprintEvent,
  SprintSummary,
  SentCmuxMessage,
  SentCmuxSlash,
  CmuxScreen,
  SessionKey,
  AttachmentBegin,
  AttachmentStored,
} from './types'

/** Keepalive text; the RunnerHub answers it without waking (WebSocket auto-response). */
export const WS_PING = '{"type":"ping"}'
const WS_PING_MS = 30_000
/** How long a media fetch waits for the session's stream socket to open. */
const MEDIA_SOCKET_WAIT_MS = 10_000

interface MediaListener {
  ws: WebSocket
  onFrame: (f: CmuxMediaFrame) => void
  onClose: () => void
}

/**
 * Real backend (Worker → Durable Object → Mac soda-runner).
 * The cmux routes are live. Sprint routes are not served yet (see "실제 실행 구조"),
 * so production pairs this with MockApi for sprints (`createApi`).
 */
export class HttpApi implements ConsoleApi {
  readonly kind = 'http' as const
  readonly cmuxKind = 'http' as const
  private readonly base: string
  /** Open chat sockets per session (history pages and media fetches go over them). */
  private readonly streams = new Map<string, Set<WebSocket>>()
  private readonly mediaListeners = new Map<string, MediaListener>()

  constructor(base = '') {
    this.base = base
  }

  listCmuxSessions(): Promise<CmuxSessionList> {
    return this.request('GET', '/api/cmux/sessions')
  }

  listCmuxWorkspaces(): Promise<CmuxWorkspaceList> {
    return this.request('GET', '/api/cmux/workspaces')
  }

  subscribeCmux(sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback): () => void {
    return this.openSocket(
      `/api/cmux/sessions/${encodeURIComponent(sessionId)}/stream`,
      since,
      (data) => {
        const msg = JSON.parse(data) as CmuxStreamMessage | CmuxMediaFrame
        if (!msg || typeof msg !== 'object' || !('type' in msg) || msg.type === ('pong' as string)) return
        if (msg.type.startsWith('media_')) {
          const f = msg as CmuxMediaFrame
          this.mediaListeners.get(f.reqId)?.onFrame(f)
        } else cb(msg as CmuxStreamMessage)
      },
      onStatus,
      true,
      {
        open: (ws) => {
          const set = this.streams.get(sessionId) ?? new Set()
          set.add(ws)
          this.streams.set(sessionId, set)
        },
        close: (ws) => {
          this.streams.get(sessionId)?.delete(ws)
          for (const l of [...this.mediaListeners.values()]) if (l.ws === ws) l.onClose()
        },
      },
    )
  }

  async fetchCmuxMedia(sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob> {
    const ws = await this.streamSocket(sessionId)
    if (!ws) throw new MediaFetchError('disconnected')
    return fetchOverChannel(
      {
        send: (text) => ws.send(text),
        listen: (reqId, onFrame, onClose) => {
          this.mediaListeners.set(reqId, { ws, onFrame, onClose })
          return () => this.mediaListeners.delete(reqId)
        },
      },
      sessionId,
      ref,
      opts,
    )
  }

  async downloadCmuxFile(sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob> {
    const { ticket } = await this.request<{ ticket: string }>('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/downloads`, { ref })
    const ws = await this.streamSocket(sessionId)
    if (!ws) throw new MediaFetchError('disconnected')
    return fetchOverChannel(
      {
        send: (text) => ws.send(text),
        listen: (reqId, onFrame, onClose) => {
          this.mediaListeners.set(reqId, { ws, onFrame, onClose })
          return () => this.mediaListeners.delete(reqId)
        },
      },
      sessionId,
      ref,
      opts,
      undefined,
      { ticket },
    )
  }

  /** An open stream socket of the session, if there is one now. */
  private openStream(sessionId: string): WebSocket | undefined {
    for (const ws of this.streams.get(sessionId) ?? []) if (ws.readyState === WebSocket.OPEN) return ws
    return undefined
  }

  /** An open stream socket of the session, waiting a little for one to open. */
  private async streamSocket(sessionId: string): Promise<WebSocket | undefined> {
    const deadline = Date.now() + MEDIA_SOCKET_WAIT_MS
    for (;;) {
      const ws = this.openStream(sessionId)
      if (ws) return ws
      if (Date.now() > deadline) return undefined
      await new Promise((r) => setTimeout(r, 200))
    }
  }

  requestCmuxHistory(sessionId: string, beforeSeq: number, limit: number, clientReqId?: string): boolean {
    const ws = this.openStream(sessionId)
    if (!ws) return false
    ws.send(JSON.stringify({ type: 'history', beforeSeq, limit, ...(clientReqId ? { clientReqId } : {}) }))
    return true
  }

  requestCmuxCatalog(sessionId: string): boolean {
    const ws = this.openStream(sessionId)
    if (!ws) return false
    ws.send(JSON.stringify({ type: 'catalog_request' }))
    return true
  }

  subscribeCmuxLive(cb: CmuxLiveCallback, onStatus?: StatusCallback): () => void {
    return this.openSocket(
      '/api/cmux/live',
      undefined,
      (data) => {
        const msg = JSON.parse(data) as CmuxLiveMessage
        if (msg && typeof msg === 'object' && 'type' in msg && msg.type !== ('pong' as string)) cb(msg)
      },
      onStatus,
      true,
    )
  }

  listRepoProjects(): Promise<RepoProjectList> {
    return this.request('GET', '/api/projects')
  }

  async createProject(input: CreateProjectInput): Promise<CreatedProject> {
    return (await this.request<{ data: CreatedProject }>('POST', '/api/projects', input)).data
  }

  async createCmuxSession(input: CreateCmuxSessionInput): Promise<CreatedCmuxSession> {
    return (await this.request<{ data: CreatedCmuxSession }>('POST', '/api/cmux/sessions', input)).data
  }

  async sendCmuxMessage(sessionId: string, text: string): Promise<SentCmuxMessage> {
    const r = await this.request<{ data?: { state?: unknown; messageId?: unknown } }>(
      'POST',
      `/api/cmux/sessions/${encodeURIComponent(sessionId)}/messages`,
      { text },
    )
    const state = typeof r.data?.state === 'string' ? r.data.state : undefined
    const messageId = typeof r.data?.messageId === 'string' && r.data.messageId.length <= 128 ? r.data.messageId : undefined
    return { ...(state ? { state } : {}), ...(messageId ? { messageId } : {}) }
  }

  async sendCmuxSlash(sessionId: string, text: string): Promise<SentCmuxSlash> {
    const r = await this.request<{ data?: { command?: unknown; confirmed?: unknown } }>(
      'POST',
      `/api/cmux/sessions/${encodeURIComponent(sessionId)}/slash`,
      { text },
    )
    return {
      ...(typeof r.data?.command === 'string' ? { command: r.data.command.slice(0, 128) } : {}),
      ...(typeof r.data?.confirmed === 'boolean' ? { confirmed: r.data.confirmed } : {}),
      ...toScreen(r.data),
    }
  }

  async readCmuxScreen(sessionId: string): Promise<CmuxScreen> {
    const r = await this.request<{ data?: unknown }>('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/screen`, {})
    return { screen: '', screenAt: new Date().toISOString(), ...toScreen(r.data) }
  }

  async sendCmuxKey(sessionId: string, key: SessionKey): Promise<CmuxScreen> {
    const r = await this.request<{ data?: unknown }>('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/key`, { key })
    return { screen: '', screenAt: new Date().toISOString(), ...toScreen(r.data) }
  }

  async beginAttachment(sessionId: string, meta: AttachmentBegin): Promise<void> {
    await this.request('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/attachments`, meta)
  }

  async sendAttachmentChunk(uploadId: string, index: number, data: string): Promise<void> {
    await this.request('POST', `/api/cmux/attachments/${encodeURIComponent(uploadId)}/chunks`, { index, data })
  }

  async endAttachment(uploadId: string): Promise<AttachmentStored> {
    const r = await this.request<{ data?: unknown }>('POST', `/api/cmux/attachments/${encodeURIComponent(uploadId)}/end`, {})
    return toStored(r.data)
  }

  async abortAttachment(uploadId: string): Promise<void> {
    await this.request('POST', `/api/cmux/attachments/${encodeURIComponent(uploadId)}/abort`, {})
  }

  async trustCmuxFolder(sessionId: string): Promise<void> {
    await this.request('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/trust`, {})
  }

  async closeCmuxSession(sessionId: string): Promise<void> {
    await this.request('POST', `/api/cmux/sessions/${encodeURIComponent(sessionId)}/close`, {})
  }

  async decideCmuxPermission(askId: string, decision: Decision): Promise<void> {
    await this.request('POST', `/api/cmux/permissions/${encodeURIComponent(askId)}`, { decision })
  }

  getStepUp(): Promise<StepUpState> {
    return this.request('GET', '/api/stepup')
  }

  async verifyStepUp(code: string): Promise<StepUpState> {
    const r = await this.request<StepUpState>('POST', '/api/stepup', { code })
    return { configured: true, active: r.active, expiresAt: r.expiresAt }
  }

  async lockStepUp(): Promise<void> {
    await this.request('POST', '/api/stepup', { lock: true })
  }

  /**
   * The real git projects on the Mac come from `listRepoProjects`. Sprint projects have no
   * backend yet, so production pairs this class with MockApi for them (see createApi).
   */
  listProjects(): Promise<Project[]> {
    return this.request('GET', '/api/projects')
  }

  listSkills(): Promise<Skill[]> {
    return this.request('GET', '/api/skills')
  }

  listSprints(projectId: string): Promise<SprintSummary[]> {
    return this.request('GET', `/api/projects/${encodeURIComponent(projectId)}/sprints`)
  }

  getSprint(sprintId: string): Promise<SprintDetail> {
    return this.request('GET', `/api/sprints/${encodeURIComponent(sprintId)}`)
  }

  getDiff(sprintId: string): Promise<DiffFile[]> {
    return this.request('GET', `/api/sprints/${encodeURIComponent(sprintId)}/diff`)
  }

  createSprint(input: CreateSprintInput): Promise<{ sprintId: string }> {
    return this.request('POST', '/api/sprints', input)
  }

  async cancelSprint(sprintId: string): Promise<void> {
    await this.request('POST', `/api/sprints/${encodeURIComponent(sprintId)}/cancel`)
  }

  async decidePermission(askId: string, decision: Decision): Promise<void> {
    await this.request('POST', `/api/permissions/${encodeURIComponent(askId)}`, { decision })
  }

  subscribe(sprintId: string, since: number, cb: EventCallback, onStatus?: StatusCallback): () => void {
    return this.openSocket(
      `/api/sprints/${encodeURIComponent(sprintId)}/events`,
      since,
      (data) => cb(JSON.parse(data) as SprintEvent),
      onStatus,
      false,
    )
  }

  private openSocket(
    path: string,
    since: number | undefined,
    onData: (data: string) => void,
    onStatus: StatusCallback | undefined,
    keepalive: boolean,
    track?: { open: (ws: WebSocket) => void; close: (ws: WebSocket) => void },
  ): () => void {
    const origin = this.base || window.location.origin
    const url = new URL(path, origin)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    if (since !== undefined) url.searchParams.set('since', String(since))
    onStatus?.('connecting')
    let closedByUs = false
    let ping: ReturnType<typeof setInterval> | undefined
    let ws: WebSocket
    try {
      ws = new WebSocket(url)
    } catch {
      setTimeout(() => !closedByUs && onStatus?.('closed'), 0)
      return () => {
        closedByUs = true
      }
    }
    ws.onopen = () => {
      track?.open(ws)
      onStatus?.('open')
      if (keepalive) ping = setInterval(() => ws.readyState === WebSocket.OPEN && ws.send(WS_PING), WS_PING_MS)
    }
    ws.onmessage = (m) => {
      try {
        onData(String(m.data))
      } catch {
        // Ignore frames that do not parse (e.g. keepalive).
      }
    }
    ws.onclose = () => {
      clearInterval(ping)
      track?.close(ws)
      if (!closedByUs) onStatus?.('closed')
    }
    return () => {
      closedByUs = true
      clearInterval(ping)
      track?.close(ws)
      ws.close()
    }
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    let res: Response
    try {
      res = await fetch(this.base + path, {
        method,
        credentials: 'same-origin',
        headers: body === undefined ? undefined : { 'content-type': 'application/json' },
        body: body === undefined ? undefined : JSON.stringify(body),
      })
    } catch {
      throw new ApiError(0, 'network error', 'network')
    }
    if (!res.ok) {
      const text = await res.text().catch(() => res.statusText)
      let code: string | undefined
      try {
        const v = JSON.parse(text) as { error?: unknown }
        if (typeof v.error === 'string') code = v.error
      } catch {
        // not JSON
      }
      throw new ApiError(res.status, text, code)
    }
    if (res.status === 204) return undefined as T
    return (await res.json()) as T
  }
}

const ATTACH_PATH_RE = /^\.soda-attachments\/[A-Za-z0-9._-]{1,128}$/

/** The runner's answer to attach_end, keeping only well-formed relative paths. */
export function toStored(v: unknown): AttachmentStored {
  const d = (typeof v === 'object' && v !== null ? v : {}) as Record<string, unknown>
  const files = Array.isArray(d.files) ? d.files.filter((f): f is string => typeof f === 'string' && ATTACH_PATH_RE.test(f)).slice(0, 8) : []
  const original = typeof d.original === 'string' && ATTACH_PATH_RE.test(d.original) ? d.original : undefined
  return { kind: d.kind === 'video' ? 'video' : 'image', files, ...(original ? { original } : {}) }
}

/** `screen`/`screenAt` from a runner answer, when present (the runner caps the screen at 16 KiB). */
function toScreen(data: unknown): Partial<CmuxScreen> {
  if (!data || typeof data !== 'object') return {}
  const d = data as { screen?: unknown; screenAt?: unknown }
  if (typeof d.screen !== 'string') return {}
  return { screen: d.screen.slice(0, 32_768), ...(typeof d.screenAt === 'string' ? { screenAt: d.screenAt.slice(0, 40) } : {}) }
}
