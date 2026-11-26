// Wire format between soda-runner, the RunnerHub Durable Object and the console.
// Runner side: runner/sodarun/protocol.py. Console side: web/src/api/types.ts (cmux part).

export const MAX_FRAME_BYTES = 1024 * 1024
/** Outgoing event batches are split around this size. */
export const TARGET_FRAME_BYTES = 256 * 1024
/** Exact texts: the hub answers PING with PONG without waking from hibernation. */
export const PING = '{"type":"ping"}'
export const PONG = '{"type":"pong"}'
export const SESSION_ID_RE = /^[A-Za-z0-9][A-Za-z0-9-]{7,63}$/
/** Hex id of a subagent (`toolUseResult.agentId`): its transcript is `<session>/subagents/agent-<id>.jsonl`. */
export const AGENT_ID_RE = /^[0-9a-f]{8,40}$/
/**
 * What a chat stream may follow: a session, or a subagent of it as `<sessionId>.agent.<agentId>`
 * (view-only: write commands take SESSION_ID_RE only). Runner side: runner/sodarun/subagents.py.
 */
export const STREAM_ID_RE = /^[A-Za-z0-9][A-Za-z0-9-]{7,63}(?:\.agent\.[0-9a-f]{8,40})?$/
export const isSubStream = (id: string) => id.includes('.agent.')
/** cmux agent message id (a UUID today). */
export const MESSAGE_ID_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/

export type CmuxEvent = { seq: number; sub: number; ts?: string } & (
  | { kind: 'message'; role: 'user' | 'assistant'; text: string; via?: 'cmux'; from?: string; messageId?: string }
  | { kind: 'tool_call'; id: string; name: string; input: string }
  | { kind: 'tool_result'; id: string; ok: boolean; text: string; agentId?: string }
  | {
      kind: 'media'
      /** `<line>:<index>` (inline image) or `p:<sha1(path)[:16]>` (file). Fetch it with `fetch_media`. */
      ref: string
      mime: string
      source: 'inline' | 'file'
      role: 'user' | 'assistant'
      /** File base name (file refs). */
      name?: string
      /** The tool call this media belongs to. */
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
  | { kind: 'tasks'; items: CmuxTask[] }
)

// ---- media (Claude → console) ----------------------------------------------
// console ─fetch_media{reqId, sessionId, ref, variant?}─▶ hub ─(own reqId)─▶ runner
// runner ─media_begin → media_chunk × N → media_end | media_error─▶ hub ─(console's reqId)─▶ console
// console ─media_ack{reqId, index}─▶ hub ─▶ runner (the runner keeps at most 4 chunks ahead of the last ack)
// The hub forwards and never stores. Read-only: the password session is enough (no step-up).
// Downloads (any referenced file, the original bytes): POST /api/cmux/sessions/:id/downloads {ref}
// needs the step-up and returns a one-use ticket (60 s); the console then sends
// fetch_file{reqId, sessionId, ref, ticket} on its stream socket and the hub forwards
// fetch_file{…, stepUp: true} — the only way that flag reaches the runner. Same media_* frames back.

export const MEDIA_REF_RE = /^(?:\d{1,9}:\d{1,4}|p:[0-9a-f]{16})$/
/** reqId the console picks; unique per stream socket. */
export const MEDIA_REQ_RE = /^[A-Za-z0-9_-]{8,64}$/
const MEDIA_EVENT_MIMES = new Set([
  'image/png', 'image/jpeg', 'image/webp', 'image/gif', 'image/heic', 'video/mp4', 'video/quicktime', 'video/webm',
])
/** What the runner sends (HEIC is converted to JPEG on the Mac). */
export const MEDIA_SERVED_MIMES = new Set(['image/png', 'image/jpeg', 'image/webp', 'image/gif', 'video/mp4', 'video/quicktime', 'video/webm'])
export const MEDIA_MAX_BYTES = 100 * 1024 * 1024
export const DOWNLOAD_TICKET_RE = /^[a-f0-9]{32}$/
export const DOWNLOAD_TICKET_MS = 60_000
const MIME_RE = /^[a-z]+\/[a-z0-9.+-]{1,100}$/
/** Raw bytes per media chunk (as for attachments). */
export const MEDIA_CHUNK_BYTES = 512 * 1024

export type MediaFrame =
  | { type: 'media_begin'; reqId: string; ref: string; mime: string; size: number }
  | { type: 'media_chunk'; reqId: string; index: number; data: string }
  | { type: 'media_end'; reqId: string; sha256: string }
  | { type: 'media_error'; reqId: string; reason: string }

/** Console → hub on the session stream socket. */
export type MediaRequest =
  /** `window` is set by the hub only (the socket's chunk credit); a console's own is never parsed. */
  | { type: 'fetch_media'; reqId: string; sessionId: string; ref: string; variant?: 'poster'; window?: number }
  | { type: 'media_ack'; reqId: string; index: number }
  | { type: 'media_cancel'; reqId: string }
  | { type: 'fetch_file'; reqId: string; sessionId: string; ref: string; ticket: string }

/** Hub → runner: a download the console passed the step-up for. */
export type FileFetch = { type: 'fetch_file'; reqId: string; sessionId: string; ref: string; stepUp: true; window: number }

/**
 * A background task of the session (runner/sodarun/tasks.py). A `tasks` event is a full
 * snapshot that replaces the previous one; the runner sends it with every subscribe answer.
 */
export interface CmuxTask {
  /** The launching tool_use id. */
  id: string
  kind: 'agent' | 'bash' | 'workflow'
  /** Redacted on the Mac, at most 120 characters. Never the prompt or the report. */
  description: string
  subagentType?: string
  startedAt: string
  status: 'running' | 'completed' | 'failed' | 'stopped'
  endedAt?: string
  /** A subagent: its transcript opens as the sub-session `<sessionId>.agent.<agentId>`. */
  agentId?: string
}

export interface CmuxSessionItem {
  id: string
  agent: string
  cwd: string
  workspace?: string
  surface?: string
  activeWorkspace?: boolean
  activeSurface?: boolean
  updated: string
  pidExists: boolean
  status?: string
  /** cmux workspace title (custom title first), else the cwd basename. Redacted on the Mac. */
  title?: string
  /** Short workspace handle, e.g. `workspace:7`. */
  workspaceRef?: string
}

export interface CmuxSessionList {
  runnerOnline: boolean
  /** ISO time of the last message from the runner, or null if never. */
  lastSeen: string | null
  items: CmuxSessionItem[]
  /** Remote control state reported by the runner (`remote.disabled` on the Mac). */
  remote?: RemoteState
}

export interface RemoteState {
  disabled: boolean
  roots?: string[]
}

/** A git repo one level under a runner root. */
export interface RepoProject {
  name: string
  path: string
  branch: string | null
  dirty: boolean
  lastCommitAt: string | null
  /** cmux session ids whose cwd is in this project. */
  sessions: string[]
}

export interface RepoProjectList {
  runnerOnline: boolean
  items: RepoProject[]
  remote?: RemoteState
}

/** One row of the cmux sidebar (a workspace), as the runner mirrors it. Text is redacted on the Mac. */
export interface CmuxWorkspace {
  id: string
  ref: string
  title: string
  /** Sidebar order. */
  index: number
  /** Selected in the cmux app. */
  selected: boolean
  pinned: boolean
  /** Short cwd (`~/…`). */
  cwd: string
  gitBranch?: string
  statuses: { key: string; text: string; icon?: string; color?: string; work?: string }[]
  unread: number
  latestNotification?: { title: string; body: string; at: string }
  /** Claude sessions in this workspace, live first, newest first. */
  sessions: { id: string; pidExists: boolean; updated: string }[]
  primarySessionId?: string
}

export interface CmuxWorkspaceList {
  runnerOnline: boolean
  lastSeen: string | null
  items: CmuxWorkspace[]
}

/** A Claude Code permission prompt of a console-created cmux session. `input` is not redacted. */
export interface CmuxAsk {
  askId: string
  sessionId: string
  cwd: string
  tool: string
  input: string
  reason: string
  ts: string
  title?: string
}

/** One entry of a session's `/` menu: a Claude Code built-in, skill or command (runner/sodarun/catalog.py). */
export interface SlashEntry {
  /** Without the leading `/`, e.g. `compact`, `frontend:component`, `superpowers:brainstorming`. */
  name: string
  description: string
  source: 'builtin' | 'user' | 'project' | 'plugin'
  /** Opens a picker or dialog in Claude Code when sent without arguments. */
  interactive?: boolean
  /** `argument-hint` from the frontmatter. */
  hint?: string
}

/** Keys a console may press in a session's panel (runner/sodarun/slash.py SESSION_KEYS). */
export const SESSION_KEYS = ['escape', 'left', 'right', 'up', 'down', 'tab', 'enter'] as const
export type SessionKey = (typeof SESSION_KEYS)[number]

export const SLASH_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$/
export const MAX_SLASH_BYTES = 2048
export const MAX_CATALOG_ITEMS = 500
const SLASH_SOURCES = new Set(['builtin', 'user', 'project', 'plugin'])

/** Runner → hub. */
export type RunnerMessage =
  | { type: 'hello'; version: string; remote?: RemoteState }
  | { type: 'status'; remote: RemoteState }
  | { type: 'sessions'; items: CmuxSessionItem[] }
  | { type: 'transcript'; sessionId: string; events: CmuxEvent[]; cursor: number; reset?: boolean; backlog?: boolean; history?: HistoryPage }
  | { type: 'unavailable'; sessionId: string; reason: string }
  | { type: 'catalog'; sessionId: string; items: SlashEntry[] }
  | { type: 'projects'; items: RepoProject[] }
  | { type: 'workspaces'; items: CmuxWorkspace[] }
  | { type: 'command_result'; reqId: string; ok: boolean; error?: string; data?: unknown }
  | { type: 'permission_ask'; ask: CmuxAsk }
  | { type: 'permission_closed'; askId: string; by: string }
  | MediaFrame
  | { type: 'ping' }

/** Write commands, as the console sends them (the hub adds `reqId`). */
export type ConsoleCommand =
  | { type: 'send_message'; sessionId: string; text: string }
  | { type: 'send_slash'; sessionId: string; text: string }
  /** The session's visible terminal screen (read only; still a step-up action). */
  | { type: 'read_screen'; sessionId: string }
  /** One allowed key to the session's surface (a panel or picker): SESSION_KEYS only. */
  | { type: 'send_key'; sessionId: string; key: SessionKey }
  | { type: 'create_project'; name: string; description?: string; initPrompt?: string }
  | { type: 'create_session'; projectPath: string; prompt: string; name?: string }
  | { type: 'permission_decision'; askId: string; allow: boolean }
  | { type: 'trust_folder'; sessionId: string }
  | { type: 'close_session'; sessionId: string }
  | { type: 'attach_begin'; uploadId: string; sessionId: string; name: string; mime: string; size: number; sha256: string }
  | { type: 'attach_chunk'; uploadId: string; index: number; data: string }
  | { type: 'attach_end'; uploadId: string }
  | { type: 'attach_abort'; uploadId: string }

/** Hub → runner. */
export type HubToRunner =
  | { type: 'subscribe'; sessionId: string; since?: number }
  | { type: 'unsubscribe'; sessionId: string }
  | ({ reqId: string } & ConsoleCommand)
  | { type: 'list_projects'; reqId: string }
  | Exclude<MediaRequest, { type: 'fetch_file' }>
  | FileFetch
  | { type: 'history'; reqId: string; sessionId: string; beforeSeq: number; limit: number }
  /** A fresh `/` menu for this session (a console asked: it had none). */
  | { type: 'catalog'; sessionId: string }

/** Page info of an older-history frame (runner → hub → the one console that asked). */
export interface HistoryPage {
  reqId: string
  fromSeq: number
  toSeq: number
  hasMore: boolean
  /** Last frame of the page. */
  final: boolean
  error?: string
}

export const HISTORY_MAX_LIMIT = 200
export const HISTORY_MAX_SEQ = 1e12

/** Console → hub on its stream socket. */
export type ConsoleStreamRequest =
  /** The page of lines before `beforeSeq` (`clientReqId` is echoed back on the answer). */
  | { type: 'history'; beforeSeq: number; limit: number; clientReqId?: string }
  /** The console has no `/` menu for this session (rate-limited by the hub). */
  | { type: 'catalog_request' }

export function parseConsoleStreamMessage(text: string): ConsoleStreamRequest | null {
  let v: unknown
  try {
    v = JSON.parse(text)
  } catch {
    return null
  }
  if (isObj(v) && v.type === 'catalog_request') return { type: 'catalog_request' }
  if (!isObj(v) || v.type !== 'history') return null
  const { beforeSeq, limit } = v
  if (!Number.isSafeInteger(beforeSeq) || (beforeSeq as number) < 1 || (beforeSeq as number) > HISTORY_MAX_SEQ) return null
  if (!Number.isSafeInteger(limit) || (limit as number) < 1 || (limit as number) > HISTORY_MAX_LIMIT) return null
  const id = v.clientReqId
  const clientReqId = typeof id === 'string' && /^[A-Za-z0-9_-]{1,32}$/.test(id) ? id : undefined
  return { type: 'history', beforeSeq: beforeSeq as number, limit: limit as number, ...(clientReqId ? { clientReqId } : {}) }
}

/** Hub → console on `WS /api/cmux/live`: runner state and open permission asks. */
export type LiveMessage =
  | { type: 'runner'; online: boolean; remote?: RemoteState }
  | { type: 'asks'; items: CmuxAsk[] }
  | { type: 'ask'; ask: CmuxAsk }
  | { type: 'ask_closed'; askId: string; by: string }
  | { type: 'workspaces'; items: CmuxWorkspace[] }

/** Hub → console (WS /api/cmux/sessions/:id/stream). */
export type ConsoleMessage =
  | { type: 'runner'; online: boolean }
  | { type: 'events'; events: CmuxEvent[] }
  | { type: 'reset' }
  | { type: 'unavailable'; reason: string }
  | MediaFrame
  | { type: 'catalog'; items: SlashEntry[] }
  | ({ type: 'history'; events: CmuxEvent[]; clientReqId?: string } & Omit<HistoryPage, 'reqId'>)

const enc = new TextEncoder()

export function byteLength(message: string | ArrayBuffer): number {
  return typeof message === 'string' ? enc.encode(message).byteLength : message.byteLength
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const isStr = (v: unknown): v is string => typeof v === 'string'
const isSeq = (v: unknown): v is number => Number.isInteger(v) && (v as number) >= 0
const MAX_ITEMS = 500

export const MAX_TASKS = 50
export const TASK_DESCRIPTION_CHARS = 120
const TASK_KINDS = new Set(['agent', 'bash', 'workflow'])
const TASK_STATUSES = new Set(['running', 'completed', 'failed', 'stopped'])
const TASK_ID_RE = /^[A-Za-z0-9_.:-]{1,128}$/
const isTime = (v: unknown): v is string => isStr(v) && v.length <= 40 && !Number.isNaN(Date.parse(v))

function toTask(v: unknown): CmuxTask | null {
  if (!isObj(v) || !isStr(v.id) || !TASK_ID_RE.test(v.id) || !isStr(v.description) || !isTime(v.startedAt)) return null
  if (!isStr(v.kind) || !TASK_KINDS.has(v.kind) || !isStr(v.status) || !TASK_STATUSES.has(v.status)) return null
  const task: CmuxTask = {
    id: v.id,
    kind: v.kind as CmuxTask['kind'],
    description: v.description.slice(0, TASK_DESCRIPTION_CHARS),
    startedAt: v.startedAt,
    status: v.status as CmuxTask['status'],
  }
  if (isStr(v.subagentType) && v.subagentType.trim()) task.subagentType = v.subagentType.slice(0, 64)
  if (isTime(v.endedAt)) task.endedAt = v.endedAt
  if (isStr(v.agentId) && AGENT_ID_RE.test(v.agentId)) task.agentId = v.agentId
  return task
}

function toEvent(v: unknown): CmuxEvent | null {
  if (!isObj(v) || !isSeq(v.seq) || !isSeq(v.sub)) return null
  const base = { seq: v.seq, sub: v.sub, ...(isStr(v.ts) ? { ts: v.ts } : {}) }
  if (v.kind === 'message' && (v.role === 'user' || v.role === 'assistant') && isStr(v.text)) {
    // `cmux agent message` text: who sent it and its cmux id (the console matches its sent bubble by id).
    const cmux =
      v.via === 'cmux' && isStr(v.messageId) && MESSAGE_ID_RE.test(v.messageId)
        ? { via: 'cmux' as const, messageId: v.messageId, from: isStr(v.from) ? v.from.slice(0, 256) : '' }
        : {}
    return { ...base, kind: 'message', role: v.role, text: v.text, ...cmux }
  }
  if (v.kind === 'tool_call' && isStr(v.id) && isStr(v.name) && isStr(v.input)) {
    return { ...base, kind: 'tool_call', id: v.id, name: v.name, input: v.input }
  }
  if (v.kind === 'tool_result' && isStr(v.id) && typeof v.ok === 'boolean' && isStr(v.text)) {
    const agent = isStr(v.agentId) && AGENT_ID_RE.test(v.agentId) ? { agentId: v.agentId } : {}
    return { ...base, kind: 'tool_result', id: v.id, ok: v.ok, text: v.text, ...agent }
  }
  if (
    v.kind === 'media' &&
    isStr(v.ref) &&
    MEDIA_REF_RE.test(v.ref) &&
    isStr(v.mime) &&
    MEDIA_EVENT_MIMES.has(v.mime) &&
    (v.source === 'inline' || v.source === 'file') &&
    (v.role === 'user' || v.role === 'assistant')
  ) {
    return {
      ...base,
      kind: 'media',
      ref: v.ref,
      mime: v.mime,
      source: v.source,
      role: v.role,
      ...(isStr(v.name) && v.name ? { name: v.name.slice(0, 200) } : {}),
      ...(isStr(v.toolId) && v.toolId ? { toolId: v.toolId.slice(0, 128) } : {}),
    }
  }
  if (v.kind === 'file' && isStr(v.ref) && MEDIA_REF_RE.test(v.ref) && isStr(v.name) && v.name) {
    return {
      ...base,
      kind: 'file',
      ref: v.ref,
      name: v.name.slice(0, 200),
      ext: isStr(v.ext) && /^[a-z0-9]{0,12}$/.test(v.ext) ? v.ext : '',
      ...(isStr(v.toolId) && v.toolId ? { toolId: v.toolId.slice(0, 128) } : {}),
    }
  }
  if (v.kind === 'tasks' && Array.isArray(v.items)) {
    return { ...base, kind: 'tasks', items: v.items.slice(0, MAX_TASKS).map(toTask).filter((x): x is CmuxTask => x !== null) }
  }
  return null
}

function toSession(v: unknown): CmuxSessionItem | null {
  if (!isObj(v) || !isStr(v.id) || !SESSION_ID_RE.test(v.id)) return null
  const item: CmuxSessionItem = {
    id: v.id,
    agent: isStr(v.agent) ? v.agent : 'claude',
    cwd: isStr(v.cwd) ? v.cwd.slice(0, 1024) : '',
    updated: isStr(v.updated) ? v.updated : '',
    pidExists: v.pidExists === true,
  }
  if (isStr(v.workspace)) item.workspace = v.workspace.slice(0, 64)
  if (isStr(v.surface)) item.surface = v.surface.slice(0, 64)
  if (typeof v.activeWorkspace === 'boolean') item.activeWorkspace = v.activeWorkspace
  if (typeof v.activeSurface === 'boolean') item.activeSurface = v.activeSurface
  if (isStr(v.status)) item.status = v.status.slice(0, 32)
  if (isStr(v.title) && v.title.trim()) item.title = v.title.slice(0, 200)
  if (isStr(v.workspaceRef) && /^workspace:\d{1,20}$/.test(v.workspaceRef)) item.workspaceRef = v.workspaceRef
  return item
}

export const PROJECT_NAME_RE = /^[a-z0-9][a-z0-9._-]{0,63}$/
export const UPLOAD_ID_RE = /^[a-f0-9]{32}$/
/** Raw bytes per attachment chunk; base64 of it plus framing stays well under MAX_FRAME_BYTES. */
export const ATTACH_CHUNK_BYTES = 512 * 1024
export const ATTACH_CHUNK_B64_CHARS = Math.ceil(ATTACH_CHUNK_BYTES / 3) * 4
const ATTACH_MIMES = new Set([
  'image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif', 'image/heic', 'image/heif',
  'image/heic-sequence', 'image/heif-sequence', 'video/mp4', 'video/quicktime',
])
const ATTACH_MAX_BYTES = 200 * 1024 * 1024
const B64_RE = /^[A-Za-z0-9+/]*={0,2}$/
export const ASK_ID_RE = /^[a-f0-9]{24}$/
export const MAX_TEXT_BYTES = 16 * 1024
export const MAX_NAME_CHARS = 64
export const MAX_DESCRIPTION_CHARS = 2000
const MAX_INPUT_CHARS = 70_000

function toRemote(v: unknown): RemoteState | undefined {
  if (!isObj(v) || typeof v.disabled !== 'boolean') return undefined
  const out: RemoteState = { disabled: v.disabled }
  if (Array.isArray(v.roots)) out.roots = v.roots.filter(isStr).slice(0, 16).map((r) => r.slice(0, 512))
  return out
}

function toProject(v: unknown): RepoProject | null {
  if (!isObj(v) || !isStr(v.name) || !isStr(v.path)) return null
  return {
    name: v.name.slice(0, 128),
    path: v.path.slice(0, 1024),
    branch: isStr(v.branch) ? v.branch.slice(0, 256) : null,
    dirty: v.dirty === true,
    lastCommitAt: isStr(v.lastCommitAt) ? v.lastCommitAt.slice(0, 40) : null,
    sessions: Array.isArray(v.sessions) ? v.sessions.filter((s): s is string => isStr(s) && SESSION_ID_RE.test(s)).slice(0, 50) : [],
  }
}

const COLOR_RE = /^#[0-9A-Fa-f]{6}$/
const ICON_RE = /^[a-z0-9.]{1,48}$/
const KEY_RE = /^[a-z][a-z0-9_]{0,63}$/

function toWorkspace(v: unknown): CmuxWorkspace | null {
  if (!isObj(v) || !isStr(v.id) || v.id.length > 64) return null
  const statuses: CmuxWorkspace['statuses'] = []
  for (const s of Array.isArray(v.statuses) ? v.statuses.slice(0, 4) : []) {
    if (!isObj(s) || !isStr(s.key) || !KEY_RE.test(s.key) || !isStr(s.text)) continue
    statuses.push({
      key: s.key,
      text: s.text.slice(0, 160),
      ...(isStr(s.icon) && ICON_RE.test(s.icon) ? { icon: s.icon } : {}),
      ...(isStr(s.color) && COLOR_RE.test(s.color) ? { color: s.color } : {}),
      ...(isStr(s.work) && KEY_RE.test(s.work) ? { work: s.work } : {}),
    })
  }
  const sessions: CmuxWorkspace['sessions'] = []
  for (const s of Array.isArray(v.sessions) ? v.sessions.slice(0, 50) : []) {
    if (isObj(s) && isStr(s.id) && SESSION_ID_RE.test(s.id)) {
      sessions.push({ id: s.id, pidExists: s.pidExists === true, updated: isStr(s.updated) ? s.updated.slice(0, 40) : '' })
    }
  }
  const n = v.latestNotification
  const ws: CmuxWorkspace = {
    id: v.id,
    ref: isStr(v.ref) && /^workspace:\d{1,20}$/.test(v.ref) ? v.ref : '',
    title: isStr(v.title) ? v.title.slice(0, 200) : '',
    index: Number.isSafeInteger(v.index) ? (v.index as number) : 0,
    selected: v.selected === true,
    pinned: v.pinned === true,
    cwd: isStr(v.cwd) ? v.cwd.slice(0, 1024) : '',
    statuses,
    unread: Number.isSafeInteger(v.unread) && (v.unread as number) >= 0 ? Math.min(v.unread as number, 999) : 0,
    sessions,
  }
  if (isStr(v.gitBranch)) ws.gitBranch = v.gitBranch.slice(0, 200)
  if (isObj(n) && isStr(n.title) && isStr(n.body)) {
    ws.latestNotification = { title: n.title.slice(0, 200), body: n.body.slice(0, 300), at: isStr(n.at) ? n.at.slice(0, 40) : '' }
  }
  if (isStr(v.primarySessionId) && sessions.some((s) => s.id === v.primarySessionId)) ws.primarySessionId = v.primarySessionId
  return ws
}

function toAsk(v: Record<string, unknown>): CmuxAsk | null {
  if (!isStr(v.askId) || !ASK_ID_RE.test(v.askId) || !isStr(v.sessionId) || !isStr(v.tool) || !isStr(v.input)) return null
  const ask: CmuxAsk = {
    askId: v.askId,
    sessionId: v.sessionId.slice(0, 64),
    cwd: isStr(v.cwd) ? v.cwd.slice(0, 1024) : '',
    tool: v.tool.slice(0, 128),
    input: v.input.slice(0, MAX_INPUT_CHARS),
    reason: isStr(v.reason) ? v.reason.slice(0, 500) : '',
    ts: isStr(v.ts) && !Number.isNaN(Date.parse(v.ts)) ? v.ts : new Date().toISOString(),
  }
  if (isStr(v.title) && v.title.trim()) ask.title = v.title.slice(0, 200)
  return ask
}

const utf8Len = (s: string) => enc.encode(s).byteLength
const hasNul = (s: string) => s.includes('\u0000')
/** Control characters, line/paragraph separators, and `\` (cmux send turns `\n` into Enter). */
const SLASH_BAD_CHAR = /[\u0000-\u001f\u007f-\u009f\u2028\u2029\\]/
const SLASH_TEXT_RE = /^\/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})(?: [^]*)?$/

/** `/name` or `/name args`: one line, at most 2 KiB, no control characters or backslashes. */
export function checkSlashText(text: unknown): string | { error: string } {
  if (!isStr(text) || !text.trim()) return { error: 'bad_input' }
  if (utf8Len(text) > MAX_SLASH_BYTES) return { error: 'too_large' }
  if (SLASH_BAD_CHAR.test(text)) return { error: 'bad_input' }
  const t = text.replace(/ +$/, '')
  if (!SLASH_TEXT_RE.test(t)) return { error: 'bad_input' }
  return t
}

function toSlashEntry(v: unknown): SlashEntry | null {
  if (!isObj(v) || !isStr(v.name) || !SLASH_NAME_RE.test(v.name) || !isStr(v.source) || !SLASH_SOURCES.has(v.source)) return null
  return {
    name: v.name,
    description: isStr(v.description) ? v.description.slice(0, 200) : '',
    source: v.source as SlashEntry['source'],
    ...(v.interactive === true ? { interactive: true } : {}),
    ...(isStr(v.hint) && v.hint ? { hint: v.hint.slice(0, 100) } : {}),
  }
}

/**
 * Validates a write command from the console (also checked again on the runner).
 * Returns the command or `{ error }` with a short code.
 */
export function parseConsoleCommand(type: ConsoleCommand['type'], body: unknown): ConsoleCommand | { error: string } {
  if (!isObj(body)) return { error: 'bad_request' }
  const optStr = (k: string) => (body[k] === undefined || body[k] === null ? undefined : body[k])
  switch (type) {
    case 'send_message': {
      const { sessionId, text } = body
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      if (!isStr(text) || !text.trim() || hasNul(text)) return { error: 'bad_input' }
      if (utf8Len(text) > MAX_TEXT_BYTES) return { error: 'too_large' }
      return { type, sessionId, text }
    }
    case 'read_screen': {
      const { sessionId } = body
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      return { type, sessionId }
    }
    case 'send_key': {
      const { sessionId, key } = body
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      if (!isStr(key) || !SESSION_KEYS.includes(key as SessionKey)) return { error: 'bad_key' }
      return { type, sessionId, key: key as SessionKey }
    }
    case 'send_slash': {
      const { sessionId } = body
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      const text = checkSlashText(body.text)
      if (!isStr(text)) return text
      return { type, sessionId, text }
    }
    case 'create_project': {
      const { name } = body
      const description = optStr('description')
      const initPrompt = optStr('initPrompt')
      if (!isStr(name) || !PROJECT_NAME_RE.test(name)) return { error: 'bad_name' }
      if (description !== undefined && (!isStr(description) || description.length > MAX_DESCRIPTION_CHARS || hasNul(description))) {
        return { error: 'bad_input' }
      }
      if (initPrompt !== undefined && (!isStr(initPrompt) || hasNul(initPrompt))) return { error: 'bad_input' }
      if (isStr(initPrompt) && utf8Len(initPrompt) > MAX_TEXT_BYTES) return { error: 'too_large' }
      return {
        type,
        name,
        ...(isStr(description) && description.trim() ? { description } : {}),
        ...(isStr(initPrompt) && initPrompt.trim() ? { initPrompt } : {}),
      }
    }
    case 'create_session': {
      const { projectPath, prompt } = body
      const name = optStr('name')
      if (!isStr(projectPath) || !projectPath.startsWith('/') || projectPath.length > 4096 || hasNul(projectPath)) {
        return { error: 'bad_path' }
      }
      if (!isStr(prompt) || !prompt.trim() || hasNul(prompt)) return { error: 'bad_input' }
      if (utf8Len(prompt) > MAX_TEXT_BYTES) return { error: 'too_large' }
      if (name !== undefined && (!isStr(name) || name.length > MAX_NAME_CHARS || /[\u0000-\u001f\u007f]/.test(name))) {
        return { error: 'bad_input' }
      }
      return { type, projectPath, prompt, ...(isStr(name) && name.trim() ? { name: name.trim() } : {}) }
    }
    case 'trust_folder':
    case 'close_session': {
      const { sessionId } = body
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      return { type, sessionId }
    }
    case 'permission_decision': {
      const { askId, allow } = body
      if (!isStr(askId) || !ASK_ID_RE.test(askId) || typeof allow !== 'boolean') return { error: 'bad_request' }
      return { type, askId, allow }
    }
    case 'attach_begin': {
      const { uploadId, sessionId, name, mime, size, sha256 } = body
      if (!isStr(uploadId) || !UPLOAD_ID_RE.test(uploadId)) return { error: 'bad_request' }
      if (!isStr(sessionId) || !SESSION_ID_RE.test(sessionId)) return { error: 'bad_session_id' }
      if (!isStr(mime) || !ATTACH_MIMES.has(mime.toLowerCase())) return { error: 'bad_type' }
      if (!Number.isSafeInteger(size) || (size as number) <= 0) return { error: 'bad_input' }
      if ((size as number) > ATTACH_MAX_BYTES) return { error: 'too_large' }
      if (!isStr(sha256) || !/^[a-f0-9]{64}$/.test(sha256)) return { error: 'bad_input' }
      // The file name is only for the runner's eyes (it never uses it in a path or a log).
      const safeName = isStr(name) ? name.replace(/[\u0000-\u001f\u007f]/g, '').slice(0, 200) : ''
      return { type, uploadId, sessionId, name: safeName, mime: mime.toLowerCase(), size: size as number, sha256 }
    }
    case 'attach_chunk': {
      const { uploadId, index, data } = body
      if (!isStr(uploadId) || !UPLOAD_ID_RE.test(uploadId)) return { error: 'bad_request' }
      if (!Number.isSafeInteger(index) || (index as number) < 0 || (index as number) > 1000) return { error: 'bad_input' }
      if (!isStr(data) || !data || data.length > ATTACH_CHUNK_B64_CHARS || !B64_RE.test(data)) return { error: 'bad_input' }
      return { type, uploadId, index: index as number, data }
    }
    case 'attach_end':
    case 'attach_abort': {
      const { uploadId } = body
      if (!isStr(uploadId) || !UPLOAD_ID_RE.test(uploadId)) return { error: 'bad_request' }
      return { type, uploadId }
    }
  }
}

/** Parses and validates a runner frame. Returns null for anything unexpected. */
export function parseRunnerMessage(text: string): RunnerMessage | null {
  let v: unknown
  try {
    v = JSON.parse(text)
  } catch {
    return null
  }
  if (!isObj(v)) return null
  switch (v.type) {
    case 'ping':
      return { type: 'ping' }
    case 'hello': {
      const remote = toRemote(v.remote)
      return { type: 'hello', version: isStr(v.version) ? v.version.slice(0, 32) : 'unknown', ...(remote ? { remote } : {}) }
    }
    case 'status': {
      const remote = toRemote(v.remote)
      return remote ? { type: 'status', remote } : null
    }
    case 'projects':
      if (!Array.isArray(v.items)) return null
      return {
        type: 'projects',
        items: v.items
          .slice(0, MAX_ITEMS)
          .map(toProject)
          .filter((x): x is RepoProject => x !== null),
      }
    case 'workspaces':
      if (!Array.isArray(v.items)) return null
      return {
        type: 'workspaces',
        items: v.items
          .slice(0, MAX_ITEMS)
          .map(toWorkspace)
          .filter((x): x is CmuxWorkspace => x !== null),
      }
    case 'command_result':
      if (!isStr(v.reqId) || typeof v.ok !== 'boolean') return null
      return {
        type: 'command_result',
        reqId: v.reqId.slice(0, 64),
        ok: v.ok,
        ...(isStr(v.error) ? { error: v.error.slice(0, 64) } : {}),
        ...(v.data !== undefined ? { data: v.data } : {}),
      }
    case 'permission_ask': {
      const ask = toAsk(v)
      return ask ? { type: 'permission_ask', ask } : null
    }
    case 'permission_closed':
      if (!isStr(v.askId) || !ASK_ID_RE.test(v.askId)) return null
      return { type: 'permission_closed', askId: v.askId, by: isStr(v.by) ? v.by.slice(0, 32) : 'unknown' }
    case 'sessions':
      if (!Array.isArray(v.items)) return null
      return {
        type: 'sessions',
        items: v.items
          .slice(0, MAX_ITEMS)
          .map(toSession)
          .filter((x): x is CmuxSessionItem => x !== null),
      }
    case 'transcript': {
      if (!isStr(v.sessionId) || !STREAM_ID_RE.test(v.sessionId) || !Array.isArray(v.events) || !isSeq(v.cursor)) {
        return null
      }
      const events = v.events.map(toEvent).filter((x): x is CmuxEvent => x !== null)
      return {
        type: 'transcript',
        sessionId: v.sessionId,
        events,
        cursor: v.cursor,
        ...(v.reset === true ? { reset: true } : {}),
        ...(v.backlog === true ? { backlog: true } : {}),
        ...(v.history === true ? toHistory(v) : {}),
      }
    }
    case 'catalog': {
      if (!isStr(v.sessionId) || !SESSION_ID_RE.test(v.sessionId) || !Array.isArray(v.items)) return null
      const seen = new Set<string>()
      const items: SlashEntry[] = []
      for (const raw of v.items.slice(0, MAX_CATALOG_ITEMS)) {
        const e = toSlashEntry(raw)
        if (e && !seen.has(e.name)) {
          seen.add(e.name)
          items.push(e)
        }
      }
      return { type: 'catalog', sessionId: v.sessionId, items }
    }
    case 'unavailable':
      if (!isStr(v.sessionId) || !STREAM_ID_RE.test(v.sessionId)) return null
      return { type: 'unavailable', sessionId: v.sessionId, reason: isStr(v.reason) ? v.reason.slice(0, 64) : 'unknown' }
    case 'media_begin':
    case 'media_chunk':
    case 'media_end':
    case 'media_error':
      return toMediaFrame(v)
    default:
      return null
  }
}

const HUB_REQ_RE = /^[A-Za-z0-9_-]{8,64}$/

function toMediaFrame(v: Record<string, unknown>): MediaFrame | null {
  if (!isStr(v.reqId) || !HUB_REQ_RE.test(v.reqId)) return null
  const reqId = v.reqId
  switch (v.type) {
    case 'media_begin':
      // Media transfers are held to MEDIA_SERVED_MIMES by the relay; a download may be any type.
      if (!isStr(v.ref) || !MEDIA_REF_RE.test(v.ref) || !isStr(v.mime) || !MIME_RE.test(v.mime)) return null
      if (!Number.isSafeInteger(v.size) || (v.size as number) < 0 || (v.size as number) > MEDIA_MAX_BYTES) return null
      return { type: 'media_begin', reqId, ref: v.ref, mime: v.mime, size: v.size as number }
    case 'media_chunk':
      if (!Number.isSafeInteger(v.index) || (v.index as number) < 0 || (v.index as number) > 10_000) return null
      if (!isStr(v.data) || !v.data || v.data.length > ATTACH_CHUNK_B64_CHARS || !B64_RE.test(v.data)) return null
      return { type: 'media_chunk', reqId, index: v.index as number, data: v.data }
    case 'media_end':
      if (!isStr(v.sha256) || !/^[a-f0-9]{64}$/.test(v.sha256)) return null
      return { type: 'media_end', reqId, sha256: v.sha256 }
    default:
      return { type: 'media_error', reqId, reason: isStr(v.reason) && /^[a-z_]{1,32}$/.test(v.reason) ? v.reason : 'runner_error' }
  }
}

/** A console's media request on its session stream socket, or null. */
export function parseMediaRequest(text: string): MediaRequest | null {
  if (text.length > 4096) return null
  let v: unknown
  try {
    v = JSON.parse(text)
  } catch {
    return null
  }
  if (!isObj(v) || !isStr(v.reqId) || !MEDIA_REQ_RE.test(v.reqId)) return null
  switch (v.type) {
    case 'fetch_media':
      if (!isStr(v.sessionId) || !SESSION_ID_RE.test(v.sessionId) || !isStr(v.ref) || !MEDIA_REF_RE.test(v.ref)) return null
      if (v.variant !== undefined && v.variant !== 'poster') return null
      return { type: 'fetch_media', reqId: v.reqId, sessionId: v.sessionId, ref: v.ref, ...(v.variant ? { variant: 'poster' as const } : {}) }
    case 'media_ack':
      if (!Number.isSafeInteger(v.index) || (v.index as number) < 0 || (v.index as number) > 10_000) return null
      return { type: 'media_ack', reqId: v.reqId, index: v.index as number }
    case 'media_cancel':
      return { type: 'media_cancel', reqId: v.reqId }
    case 'fetch_file':
      if (!isStr(v.sessionId) || !SESSION_ID_RE.test(v.sessionId) || !isStr(v.ref) || !MEDIA_REF_RE.test(v.ref)) return null
      if (!isStr(v.ticket) || !DOWNLOAD_TICKET_RE.test(v.ticket)) return null
      return { type: 'fetch_file', reqId: v.reqId, sessionId: v.sessionId, ref: v.ref, ticket: v.ticket }
    default:
      return null
  }
}

function toHistory(v: Record<string, unknown>): { history?: HistoryPage } {
  if (!isStr(v.reqId) || !isSeq(v.fromSeq) || !isSeq(v.toSeq) || typeof v.hasMore !== 'boolean') return {}
  return {
    history: {
      reqId: v.reqId.slice(0, 64),
      fromSeq: v.fromSeq,
      toSeq: v.toSeq,
      hasMore: v.hasMore,
      final: v.final === true,
      ...(isStr(v.error) ? { error: v.error.slice(0, 64) } : {}),
    },
  }
}

/** Splits events into `{type:'events'}` frames of about `target` bytes. */
export function eventFrames(events: CmuxEvent[], target = TARGET_FRAME_BYTES): string[] {
  const frames: string[] = []
  let batch: string[] = []
  let size = 0
  const flush = () => {
    if (batch.length) frames.push(`{"type":"events","events":[${batch.join(',')}]}`)
    batch = []
    size = 0
  }
  for (const e of events) {
    const s = JSON.stringify(e)
    const n = byteLength(s) + 1
    if (n > MAX_FRAME_BYTES - 1024) continue
    if (batch.length && size + n > target) flush()
    batch.push(s)
    size += n
  }
  flush()
  return frames
}
