import { ApiError, type ConsoleApi, type EventCallback, type StatusCallback } from './ConsoleApi'
import type {
  CreateSprintInput,
  Decision,
  DiffFile,
  Project,
  Skill,
  SprintDetail,
  SprintEvent,
  SprintSummary,
} from './types'

/**
 * Typed stub for the real backend (Worker → Durable Object → Mac soda-runner).
 * The Worker does not serve these routes yet; see "실제 실행 구조" in the design doc.
 */
export class HttpApi implements ConsoleApi {
  readonly kind = 'http' as const
  private readonly base: string

  constructor(base = '') {
    this.base = base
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
    const origin = this.base || window.location.origin
    const url = new URL(`/api/sprints/${encodeURIComponent(sprintId)}/events`, origin)
    url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
    url.searchParams.set('since', String(since))
    onStatus?.('connecting')
    const ws = new WebSocket(url)
    let closedByUs = false
    ws.onopen = () => onStatus?.('open')
    ws.onmessage = (m) => {
      try {
        cb(JSON.parse(String(m.data)) as SprintEvent)
      } catch {
        // Ignore frames that are not events (e.g. keepalive).
      }
    }
    ws.onclose = () => {
      if (!closedByUs) onStatus?.('closed')
    }
    return () => {
      closedByUs = true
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
