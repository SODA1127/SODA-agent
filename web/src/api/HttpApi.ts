import { ApiError, type CmuxCallback, type ConsoleApi, type EventCallback, type StatusCallback } from './ConsoleApi'
import type {
  CmuxSessionList,
  CmuxStreamMessage,
  CreateSprintInput,
  Decision,
  DiffFile,
  Project,
  Skill,
  SprintDetail,
  SprintEvent,
  SprintSummary,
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
    )
  }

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
    since: number,
    onData: (data: string) => void,
    onStatus: StatusCallback | undefined,
    keepalive: boolean,
  ): () => void {
    const origin = this.base || window.location.origin
    const url = new URL(path, origin)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    url.searchParams.set('since', String(since))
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
      if (!closedByUs) onStatus?.('closed')
    }
    return () => {
      closedByUs = true
      clearInterval(ping)
      ws.close()
    }
  }

  private async request<T>(method: string, path: string, body?: unknown): Promise<T> {
    const res = await fetch(this.base + path, {
      method,
      credentials: 'same-origin',
      headers: body === undefined ? undefined : { 'content-type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    })
    if (!res.ok) throw new ApiError(res.status, await res.text().catch(() => res.statusText))
    if (res.status === 204) return undefined as T
    return (await res.json()) as T
  }
}
