// Data contract shared by MockApi and HttpApi.
// Source: docs/plans/2026-11-26-web-console-design.md ("데이터 계약").

export type SprintState = 'running' | 'done' | 'failed' | 'cancelled'
export type Phase = 'planning' | 'guiding' | 'generating' | 'evaluating'
export type Profile = 'read-only' | 'workspace-write' | 'full'
export type Backend = 'lm_studio' | 'claude'

export const PHASES: readonly Phase[] = ['planning', 'guiding', 'generating', 'evaluating']
export const PROFILES: readonly Profile[] = ['read-only', 'workspace-write', 'full']
/** Remote sprints run at most with this profile. `full` is Mac-local only. */
export const REMOTE_PROFILE_CAP: Profile = 'workspace-write'
/** A permission ask with no answer for this long is denied by the runner. */
export const PERMISSION_TIMEOUT_MS = 120_000

export interface Project {
  id: string
  name: string
  repoPath: string
  defaultSkill?: string
  lastSprint?: SprintSummary
}

export interface Skill {
  id: string
  name: string
  profile: Profile
}

export interface SprintSummary {
  id: string
  projectId: string
  goal: string
  skill: string
  state: SprintState
  attempts: number
  branch?: string
  startedAt: string
  endedAt?: string
}

export interface SprintContract {
  steps: string[]
  successCriteria: string[]
  verifyCommands: string[]
}

export interface DiffStat {
  files: number
  additions: number
  deletions: number
}

export interface Evaluation {
  passed: boolean
  score: number
  issues: string[]
}

export interface SprintResult {
  stopReason: string
  diffStat: DiffStat
  evaluation?: Evaluation
}

export type SprintDetail = SprintSummary & {
  contract?: SprintContract
  result?: SprintResult
}

export interface DiffFile {
  path: string
  status: 'added' | 'modified' | 'deleted'
  additions: number
  deletions: number
  patch: string
}

export type ToolStatus = 'in_progress' | 'completed' | 'failed'
export type Decision = 'allow' | 'deny'
export type DecidedBy = 'user' | 'policy' | 'timeout'

export type SprintEventBody =
  | { type: 'phase'; phase: Phase; attempt: number }
  | { type: 'message'; text: string }
  | { type: 'tool_call'; callId: string; tool: string; argsPreview: string }
  | { type: 'tool_update'; callId: string; status: ToolStatus; output?: string }
  | { type: 'permission_ask'; askId: string; tool: string; argsPreview: string; reason: string }
  | { type: 'permission_resolved'; askId: string; decision: Decision; by: DecidedBy }
  | { type: 'handoff'; count: number }
  | { type: 'sensor'; name: string; passed: boolean; evidence?: string }
  | { type: 'done'; state: Exclude<SprintState, 'running'>; stopReason: string }

export type SprintEvent = { seq: number; ts: string; sprintId: string } & SprintEventBody

export interface CreateSprintInput {
  projectId: string
  skill: string
  goal: string
  profile: Profile
  backend: Backend
}

export type ConnectionStatus = 'connecting' | 'open' | 'closed'
