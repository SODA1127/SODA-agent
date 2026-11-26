import type {
  ConnectionStatus,
  CreateSprintInput,
  Decision,
  DiffFile,
  Project,
  Skill,
  SprintDetail,
  SprintEvent,
  SprintSummary,
} from './types'

export type EventCallback = (event: SprintEvent) => void
/** Connection state of one stream. `closed` means the caller should reconnect. */
export type StatusCallback = (status: ConnectionStatus) => void

/**
 * Everything the console needs from the backend.
 * HTTP mapping (HttpApi):
 *   GET  /api/projects                 listProjects
 *   GET  /api/skills                   listSkills
 *   GET  /api/projects/:id/sprints     listSprints
 *   GET  /api/sprints/:id              getSprint
 *   GET  /api/sprints/:id/diff         getDiff
 *   POST /api/sprints                  createSprint
 *   POST /api/sprints/:id/cancel       cancelSprint
 *   POST /api/permissions/:askId       decidePermission
 *   WS   /api/sprints/:id/events?since subscribe
 */
export interface ConsoleApi {
  readonly kind: 'mock' | 'http'
  listProjects(): Promise<Project[]>
  listSkills(): Promise<Skill[]>
  listSprints(projectId: string): Promise<SprintSummary[]>
  getSprint(sprintId: string): Promise<SprintDetail>
  getDiff(sprintId: string): Promise<DiffFile[]>
  createSprint(input: CreateSprintInput): Promise<{ sprintId: string }>
  cancelSprint(sprintId: string): Promise<void>
  decidePermission(askId: string, decision: Decision): Promise<void>
  /**
   * Stream events with `seq > since`. Mimics `WS /api/sprints/:id/events?since=`.
   * Returns an unsubscribe function.
   */
  subscribe(sprintId: string, since: number, cb: EventCallback, onStatus?: StatusCallback): () => void
}

export class ApiError extends Error {
  readonly status: number
  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}
