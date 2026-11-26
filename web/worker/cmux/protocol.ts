// Wire format between soda-runner, the RunnerHub Durable Object and the console.
// Runner side: runner/sodarun/protocol.py. Console side: web/src/api/types.ts (cmux part).

export const MAX_FRAME_BYTES = 1024 * 1024
/** Outgoing event batches are split around this size. */
export const TARGET_FRAME_BYTES = 256 * 1024
/** Exact texts: the hub answers PING with PONG without waking from hibernation. */
export const PING = '{"type":"ping"}'
export const PONG = '{"type":"pong"}'
export const SESSION_ID_RE = /^[A-Za-z0-9][A-Za-z0-9-]{7,63}$/

export type CmuxEvent = { seq: number; sub: number; ts?: string } & (
  | { kind: 'message'; role: 'user' | 'assistant'; text: string }
  | { kind: 'tool_call'; id: string; name: string; input: string }
  | { kind: 'tool_result'; id: string; ok: boolean; text: string }
)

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
}

/** Runner → hub. */
export type RunnerMessage =
  | { type: 'hello'; version: string }
  | { type: 'sessions'; items: CmuxSessionItem[] }
  | { type: 'transcript'; sessionId: string; events: CmuxEvent[]; cursor: number; reset?: boolean; backlog?: boolean }
  | { type: 'unavailable'; sessionId: string; reason: string }
  | { type: 'ping' }

/** Hub → runner. */
export type HubToRunner = { type: 'subscribe'; sessionId: string; since?: number } | { type: 'unsubscribe'; sessionId: string }

/** Hub → console (WS /api/cmux/sessions/:id/stream). */
export type ConsoleMessage =
  | { type: 'runner'; online: boolean }
  | { type: 'events'; events: CmuxEvent[] }
  | { type: 'reset' }
  | { type: 'unavailable'; reason: string }

const enc = new TextEncoder()

export function byteLength(message: string | ArrayBuffer): number {
  return typeof message === 'string' ? enc.encode(message).byteLength : message.byteLength
}

const isObj = (v: unknown): v is Record<string, unknown> => typeof v === 'object' && v !== null && !Array.isArray(v)
const isStr = (v: unknown): v is string => typeof v === 'string'
const isSeq = (v: unknown): v is number => Number.isInteger(v) && (v as number) >= 0
const MAX_ITEMS = 500

function toEvent(v: unknown): CmuxEvent | null {
  if (!isObj(v) || !isSeq(v.seq) || !isSeq(v.sub)) return null
  const base = { seq: v.seq, sub: v.sub, ...(isStr(v.ts) ? { ts: v.ts } : {}) }
  if (v.kind === 'message' && (v.role === 'user' || v.role === 'assistant') && isStr(v.text)) {
    return { ...base, kind: 'message', role: v.role, text: v.text }
  }
  if (v.kind === 'tool_call' && isStr(v.id) && isStr(v.name) && isStr(v.input)) {
    return { ...base, kind: 'tool_call', id: v.id, name: v.name, input: v.input }
  }
  if (v.kind === 'tool_result' && isStr(v.id) && typeof v.ok === 'boolean' && isStr(v.text)) {
    return { ...base, kind: 'tool_result', id: v.id, ok: v.ok, text: v.text }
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
    case 'hello':
      return { type: 'hello', version: isStr(v.version) ? v.version.slice(0, 32) : 'unknown' }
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
      if (!isStr(v.sessionId) || !SESSION_ID_RE.test(v.sessionId) || !Array.isArray(v.events) || !isSeq(v.cursor)) {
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
      }
    }
    case 'unavailable':
      if (!isStr(v.sessionId) || !SESSION_ID_RE.test(v.sessionId)) return null
      return { type: 'unavailable', sessionId: v.sessionId, reason: isStr(v.reason) ? v.reason.slice(0, 64) : 'unknown' }
    default:
      return null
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
