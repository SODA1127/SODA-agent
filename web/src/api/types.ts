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

// ---- cmux session viewer (view-only) ----------------------------------------
// Wire format: web/worker/cmux/protocol.ts and runner/sodarun/protocol.py.

// ---- attachments (console → session cwd/.soda-attachments) ------------------------------

export const ATTACH_CHUNK_BYTES = 512 * 1024
export const ATTACH_MAX_FILES = 4
export const ATTACH_IMAGE_MAX_BYTES = 20 * 1024 * 1024
export const ATTACH_VIDEO_MAX_BYTES = 200 * 1024 * 1024
export const ATTACH_MIMES = ['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/heic', 'image/heif', 'video/mp4', 'video/quicktime'] as const

export interface AttachmentBegin {
  uploadId: string
  /** Only for the runner's eyes; it is never used in a path or logged. */
  name: string
  mime: string
  size: number
  sha256: string
}

/** What the runner stored: paths relative to the session cwd. */
export interface AttachmentStored {
  kind: 'image' | 'video'
  /** The image (HEIC already as JPEG), or a video's frames. */
  files: string[]
  /** A video's original. */
  original?: string
}

/** `--from` the runner passes to `cmux agent message` (runner/sodarun/remote.py MESSAGE_FROM). */
export const CONSOLE_SENDER = 'SODA 콘솔'

/** Answer to `POST /api/cmux/sessions/:id/messages`. */
export interface SentCmuxMessage {
  /** cmux delivery state: `queued` (Claude is busy), `delivered`, … */
  state?: string
  /** cmux message id; the transcript event of the message carries the same id. */
  messageId?: string
}

export type CmuxEvent = { seq: number; sub: number; ts?: string } & (
  | {
      kind: 'message'
      role: 'user' | 'assistant'
      text: string
      /** Sent with `cmux agent message` (from this console or another agent). */
      via?: 'cmux'
      /** cmux sender name, e.g. `SODA 콘솔`. */
      from?: string
      /** cmux message id: matches the id the send command returned. */
      messageId?: string
    }
  | { kind: 'tool_call'; id: string; name: string; input: string }
  /** `agentId`: an Agent call; its transcript opens as a sub-session. */
  | { kind: 'tool_result'; id: string; ok: boolean; text: string; agentId?: string }
  | {
      /** An image or video Claude showed or made. No bytes: fetch them with `fetchCmuxMedia(ref)`. */
      kind: 'media'
      ref: string
      mime: string
      /** `inline`: an image inside the transcript; `file`: a path on the Mac. */
      source: 'inline' | 'file'
      role: 'user' | 'assistant'
      /** File base name (file refs). */
      name?: string
      /** The tool call it belongs to. */
      toolId?: string
    }
  | {
      /** Any other file the session referenced: a download chip (step-up). */
      kind: 'file'
      ref: string
      name: string
      /** Lower-case extension, '' when none. */
      ext: string
      toolId?: string
    }
  /** Full snapshot of the session's background tasks; replaces the previous one. */
  | { kind: 'tasks'; items: CmuxTask[] }
)

/** Runner → console media frames (answer to a `fetch_media` on the stream socket). */
export type CmuxMediaFrame =
  | { type: 'media_begin'; reqId: string; ref: string; mime: string; size: number }
  | { type: 'media_chunk'; reqId: string; index: number; data: string }
  | { type: 'media_end'; reqId: string; sha256: string }
  | { type: 'media_error'; reqId: string; reason: string }

/** A fetched image, video or poster frame. */
export interface CmuxMediaBlob {
  blob: Blob
  mime: string
  size: number
}

export interface FetchMediaOptions {
  /** `poster`: a JPEG frame of a video instead of the video. */
  variant?: 'poster'
  onProgress?: (received: number, total: number) => void
  signal?: AbortSignal
}

/** A background subagent, shell or workflow of a cmux session (runner/sodarun/tasks.py). */
export interface CmuxTask {
  id: string
  kind: 'agent' | 'bash' | 'workflow'
  /** Redacted on the Mac, at most 120 characters. */
  description: string
  subagentType?: string
  startedAt: string
  status: 'running' | 'completed' | 'failed' | 'stopped'
  endedAt?: string
  /** A subagent: its transcript opens as the sub-session `<sessionId>.agent.<agentId>`. */
  agentId?: string
}

export interface CmuxSession {
  id: string
  agent: string
  cwd: string
  workspace?: string
  surface?: string
  activeWorkspace?: boolean
  activeSurface?: boolean
  /** ISO time of the last activity. */
  updated: string
  /** The Claude Code process is still running. */
  pidExists: boolean
  /** cmux runtime status, e.g. `running` or `idle`. */
  status?: string
  /** cmux workspace title (custom title first), else the cwd basename. */
  title?: string
  /** Short workspace handle, e.g. `workspace:7`. */
  workspaceRef?: string
}

export interface CmuxSessionList {
  runnerOnline: boolean
  lastSeen: string | null
  items: CmuxSession[]
  remote?: RemoteState
}

/** One entry of a session's `/` menu: a Claude Code built-in, skill or command (runner/sodarun/catalog.py). */
export interface SlashEntry {
  /** Without the leading `/`, e.g. `compact` or `superpowers:brainstorming`. */
  name: string
  description: string
  source: 'builtin' | 'user' | 'project' | 'plugin'
  /** Opens a picker or dialog in Claude Code when sent without arguments. */
  interactive?: boolean
  /** `argument-hint` from the frontmatter. */
  hint?: string
}

/** A slash command is one line of at most this many UTF-8 bytes. */
export const MAX_SLASH_BYTES = 2048

/** Answer to `POST /api/cmux/sessions/:id/slash`. */
export interface SentCmuxSlash {
  command?: string
  /** The runner saw the prompt clear within 2 s. */
  confirmed?: boolean
  /** Interactive commands (a panel or picker): the terminal screen 1.2 s later, redacted, ≤ 16 KiB. */
  screen?: string
  screenAt?: string
}

/** Keys a console may press in a session's panel or picker (runner/sodarun/slash.py SESSION_KEYS). */
export const SESSION_KEYS = ['escape', 'left', 'right', 'up', 'down', 'tab', 'enter'] as const
export type SessionKey = (typeof SESSION_KEYS)[number]

/** A session's visible terminal screen (`read_screen`, or after `send_key`). Redacted on the Mac. */
export interface CmuxScreen {
  screen: string
  /** ISO time the runner read it. */
  screenAt: string
}

/** Frames on `WS /api/cmux/sessions/:id/stream`. */
export type CmuxStreamMessage =
  | { type: 'runner'; online: boolean }
  | { type: 'events'; events: CmuxEvent[] }
  | { type: 'reset' }
  | { type: 'unavailable'; reason: string }
  | { type: 'catalog'; items: SlashEntry[] }
  /** An older page, asked for with `requestCmuxHistory` (only this socket gets it). */
  | { type: 'history'; events: CmuxEvent[]; fromSeq: number; toSeq: number; hasMore: boolean; final: boolean; error?: string; clientReqId?: string }

// ---- remote control (step-up required for writes) ------------------------------------

/** Remote control state the Mac runner reports. `disabled`: `~/.config/soda-console/remote.disabled` exists. */
export interface RemoteState {
  disabled: boolean
  roots?: string[]
}

/** A git repo one level under a runner root (`~/Documents/git` by default). */
export interface RepoProject {
  name: string
  /** Absolute path on the Mac. */
  path: string
  branch: string | null
  dirty: boolean
  lastCommitAt: string | null
  /** Ids of cmux sessions whose cwd is inside this project. */
  sessions: string[]
}

export interface RepoProjectList {
  runnerOnline: boolean
  items: RepoProject[]
  remote?: RemoteState
}

/** A Claude Code permission prompt of a cmux session created from the console. `input` is the full, unredacted input. */
export interface CmuxAsk {
  askId: string
  sessionId: string
  cwd: string
  tool: string
  input: string
  reason: string
  /** ISO time the ask was raised. The runner denies it 120 s later. */
  ts: string
  /** Workspace title of the session. */
  title?: string
}

/** One row of the cmux app sidebar (a workspace), mirrored by the Mac runner. */
export interface CmuxWorkspace {
  id: string
  ref: string
  title: string
  /** Sidebar order. */
  index: number
  /** Selected in the cmux app. */
  selected: boolean
  pinned: boolean
  /** Short cwd, e.g. `~` or `~/Documents/…`. */
  cwd: string
  gitBranch?: string
  /** Sidebar status lines, e.g. `claude-code · Running` with an SF Symbol name and a colour. */
  statuses: { key: string; text: string; icon?: string; color?: string; work?: string }[]
  unread: number
  latestNotification?: { title: string; body: string; at: string }
  /** Claude sessions in this workspace, live first, newest first. */
  sessions: { id: string; pidExists: boolean; updated: string }[]
  /** The session the card opens: newest live one, else the newest. */
  primarySessionId?: string
}

export interface CmuxWorkspaceList {
  runnerOnline: boolean
  lastSeen: string | null
  items: CmuxWorkspace[]
}

/** Frames on `WS /api/cmux/live`. */
export type CmuxLiveMessage =
  | { type: 'workspaces'; items: CmuxWorkspace[] }
  | { type: 'runner'; online: boolean; remote?: RemoteState }
  | { type: 'asks'; items: CmuxAsk[] }
  | { type: 'ask'; ask: CmuxAsk }
  | { type: 'ask_closed'; askId: string; by: string }

export interface StepUpState {
  /** The Worker has a TOTP secret. */
  configured: boolean
  active: boolean
  /** ISO time the step-up cookie expires. */
  expiresAt: string | null
}

export interface CreateCmuxSessionInput {
  /** Absolute project path on the Mac (from RepoProject.path). */
  projectPath: string
  prompt: string
  name?: string
}

export interface CreatedCmuxSession {
  sessionId: string
  cwd: string
  title: string
  workspaceRef?: string
}

export interface CreateProjectInput {
  name: string
  description?: string
  /** When set, a session starts in the new project with this prompt. */
  initPrompt?: string
}

export interface CreatedProject {
  name: string
  path: string
  session?: CreatedCmuxSession
  /** The project was made but its first session did not start. */
  sessionError?: string
}

export const PROJECT_NAME_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/
export const MAX_MESSAGE_BYTES = 16 * 1024
