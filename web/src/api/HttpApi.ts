import {
  ApiError,
  type CmuxCallback,
  type CmuxLiveCallback,
  type ConsoleApi,
  type EventCallback,
  type StatusCallback,
} from './ConsoleApi'
import type {
  CmuxLiveMessage,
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

/**
 * Real backend (Worker → Durable Object → Mac soda-runner).
 * The cmux routes are live. Sprint routes are not served yet (see "실제 실행 구조"),
 * so production pairs this with MockApi for sprints (`createApi`).
 */
export class HttpApi implements ConsoleApi {
  readonly kind = 'http' as const
  readonly cmuxKind = 'http' as const
  private readonly base: string

  constructor(base = '') {
    this.base = base
  }

  listCmuxSessions(): Promise<CmuxSessionList> {
    return this.request('GET', '/api/cmux/sessions')
  }

  listCmuxWorkspaces(): Promise<CmuxWorkspaceList> {
    return this.request('GET', '/api/cmux/workspaces')
  }

  /** Open chat sockets by session, for history requests. */
  private readonly streams = new Map<string, WebSocket>()

  subscribeCmux(sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback): () => void {
    return this.openSocket(
      `/api/cmux/sessions/${encodeURIComponent(sessionId)}/stream`,
      since,
      (data) => {
        const msg = JSON.parse(data) as CmuxStreamMessage
        if (msg && typeof msg === 'object' && 'type' in msg && msg.type !== ('pong' as string)) cb(msg)
      },
      onStatus,
      true,
      (ws) => {
        if (ws) this.streams.set(sessionId, ws)
        else this.streams.delete(sessionId)
      },
    )
  }

  requestCmuxHistory(sessionId: string, beforeSeq: number, limit: number, clientReqId?: string): boolean {
    const ws = this.streams.get(sessionId)
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
    ws.send(JSON.stringify({ type: 'history', beforeSeq, limit, ...(clientReqId ? { clientReqId } : {}) }))
    return true
  }

  requestCmuxCatalog(sessionId: string): boolean {
    const ws = this.streams.get(sessionId)
    if (!ws || ws.readyState !== WebSocket.OPEN) return false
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
    onSocket?: (ws: WebSocket | null) => void,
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
      onSocket?.(ws)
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
      onSocket?.(null)
      if (!closedByUs) onStatus?.('closed')
    }
    return () => {
      closedByUs = true
      clearInterval(ping)
      onSocket?.(null)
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
