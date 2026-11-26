import type { CmuxEvent, CmuxStreamMessage, CmuxTask, SlashEntry } from '../api/types'
import type { ToolCallView } from './sprintReducer'

export type ChatItem =
  | {
      key: string
      seq: number
      sub: number
      kind: 'message'
      role: 'user' | 'assistant'
      text: string
      ts?: string
      /** Sent with `cmux agent message`: sender name and cmux message id. */
      via?: 'cmux'
      from?: string
      messageId?: string
    }
  | { key: string; seq: number; sub: number; kind: 'tool'; callId: string }
  | {
      key: string
      seq: number
      sub: number
      kind: 'media'
      role: 'user' | 'assistant'
      ref: string
      mime: string
      source: 'inline' | 'file'
      name?: string
      toolId?: string
      ts?: string
    }
  | { key: string; seq: number; sub: number; kind: 'file'; ref: string; name: string; ext: string; toolId?: string; ts?: string }

export interface CmuxChatState {
  items: ChatItem[]
  tools: Record<string, ToolCallView>
  /** Highest seq seen: resume point for `since`. */
  lastSeq: number
  seen: Record<string, true>
  /** cmux message ids already shown. The same message can repeat in later lines; it shows once. */
  cmuxIds: Record<string, true>
  /**
   * Media already shown per tool call: `<toolId>` (a file of that call) and `<toolId>|<ref>`.
   * A Read of an image gives its path (file) and then the same image inline: shown once. A path a
   * tool's output repeats (Write "File created at …") is shown once too.
   */
  toolMedia: Record<string, true>
  /** Background tasks: the last `tasks` snapshot received. State, not history: never deduped by seq. */
  tasks?: { seq: number; sub: number; items: CmuxTask[] }
  /** Agent tool calls whose result named the subagent: callId → agentId (its transcript opens as a sub-session). */
  agents?: Record<string, string>
  /** First transcript line loaded with older history (lines before it are not loaded yet). */
  historyFrom?: number
  /** Older lines exist before `historyFrom`. undefined: not asked yet. */
  hasMore?: boolean
  /** An older page was asked for and has not fully arrived. */
  historyLoading?: boolean
  historyError?: string
  /** The console's id of the older page in flight: replies to an older request do not end it. */
  historyReq?: string
  /** From the hub: is the Mac runner connected? undefined until the first frame. */
  runnerOnline?: boolean
  unavailable?: string
  /** The session's `/` menu (from the runner on subscribe). */
  catalog?: SlashEntry[]
}

/** Stream frames plus the chat's own history bookkeeping. */
export type CmuxAction =
  | CmuxStreamMessage
  | { type: 'history_request'; clientReqId?: string }
  | { type: 'history_failed'; error: string; clientReqId?: string }
  /** The chat socket (re)opened: a page asked on the old socket will not come. */
  | { type: 'history_reset' }

/** Where the next older page ends: before the first line loaded so far. */
export function historyBefore(state: CmuxChatState): number {
  const firstItem = state.items[0]?.seq
  const candidates = [state.historyFrom, firstItem].filter((x): x is number => typeof x === 'number' && x > 0)
  return candidates.length ? Math.min(...candidates) : state.lastSeq + 1 || 1e12
}

export function initialCmuxState(): CmuxChatState {
  return { items: [], tools: {}, lastSeq: 0, seen: {}, cmuxIds: {}, toolMedia: {} }
}

const keyOf = (e: { seq: number; sub: number }) => `${e.seq}.${e.sub}`
const before = (a: { seq: number; sub: number }, b: { seq: number; sub: number }) => a.seq - b.seq || a.sub - b.sub

/** Pure fold of stream frames. Duplicate (seq, sub) pairs are ignored. */
export function applyCmux(state: CmuxChatState, msg: CmuxAction): CmuxChatState {
  switch (msg.type) {
    case 'history_request':
      return { ...state, historyLoading: true, historyError: undefined, historyReq: msg.clientReqId }
    case 'history_failed':
      if (msg.clientReqId && msg.clientReqId !== state.historyReq) return state // an older request's timer
      return { ...state, historyLoading: false, historyError: msg.error, historyReq: undefined }
    case 'history_reset':
      return state.historyLoading ? { ...state, historyLoading: false, historyReq: undefined } : state
    case 'history': {
      // A reply to an older request (replaced, or timed out): keep its events, leave the loading state alone.
      const stale = !!msg.clientReqId && msg.clientReqId !== state.historyReq
      // Older lines are prepended (sorted by seq, duplicates dropped); they never move lastSeq.
      const lastSeq = state.lastSeq
      // A tasks snapshot is current state: an old page never carries one that counts.
      const older = msg.events.filter((e) => e.kind !== 'tasks')
      const merged = older.length ? applyEvents(state, older) : state
      const next: CmuxChatState = { ...merged, lastSeq: lastSeq || merged.lastSeq }
      if (!msg.final || (stale && msg.error)) return next
      if (msg.error) return { ...next, historyLoading: false, historyError: msg.error, historyReq: undefined }
      if (stale) {
        return { ...next, historyFrom: Math.min(state.historyFrom ?? Infinity, msg.fromSeq), hasMore: state.hasMore === false ? false : msg.hasMore }
      }
      return {
        ...next,
        historyLoading: false,
        historyError: undefined,
        historyReq: undefined,
        historyFrom: Math.min(state.historyFrom ?? Infinity, msg.fromSeq),
        hasMore: msg.hasMore,
      }
    }
    case 'runner':
      return state.runnerOnline === msg.online ? state : { ...state, runnerOnline: msg.online }
    case 'unavailable':
      return { ...state, unavailable: msg.reason }
    case 'reset':
      return { ...initialCmuxState(), runnerOnline: state.runnerOnline, catalog: state.catalog }
    case 'catalog':
      return { ...state, catalog: msg.items }
    case 'events':
      return applyEvents(state, msg.events)
  }
}

function applyEvents(state: CmuxChatState, allEvents: CmuxEvent[]): CmuxChatState {
  // Each snapshot replaces the last one, even with the same or an older seq (re-sent state).
  const snap = allEvents.findLast((e) => e.kind === 'tasks')
  if (snap) state = { ...state, tasks: { seq: snap.seq, sub: snap.sub, items: snap.items } }
  const events = snap ? allEvents.filter((e) => e.kind !== 'tasks') : allEvents
  const fresh = events.filter((e) => !state.seen[keyOf(e)])
  if (fresh.length === 0) return state
  const seen = { ...state.seen }
  const tools = { ...state.tools }
  const items = [...state.items]
  let cmuxIds = state.cmuxIds
  let toolMedia = state.toolMedia ?? {}
  let lastSeq = state.lastSeq
  let agents = state.agents
  let unordered = false
  for (const e of [...fresh].sort(before)) {
    const key = keyOf(e)
    if (seen[key]) continue
    seen[key] = true
    lastSeq = Math.max(lastSeq, e.seq)
    const last = items[items.length - 1]
    let item: ChatItem | undefined
    if (e.kind === 'tasks') {
      continue // handled above
    } else if (e.kind === 'message') {
      if (e.via === 'cmux' && e.messageId) {
        const id = e.messageId.toLowerCase()
        if (cmuxIds[id]) continue
        cmuxIds = { ...cmuxIds, [id]: true }
        item = { key, seq: e.seq, sub: e.sub, kind: 'message', role: e.role, text: e.text, ts: e.ts, via: 'cmux', from: e.from, messageId: e.messageId }
      } else {
        item = { key, seq: e.seq, sub: e.sub, kind: 'message', role: e.role, text: e.text, ts: e.ts }
      }
    } else if (e.kind === 'media') {
      if (e.toolId) {
        const k = `${e.toolId}|${e.ref}`
        if (toolMedia[k] || (e.source === 'inline' && toolMedia[e.toolId])) continue
        toolMedia = { ...toolMedia, [k]: true, ...(e.source === 'file' ? { [e.toolId]: true as const } : {}) }
      }
      item = {
        key,
        seq: e.seq,
        sub: e.sub,
        kind: 'media',
        role: e.role,
        ref: e.ref,
        mime: e.mime,
        source: e.source,
        ...(e.name ? { name: e.name } : {}),
        ...(e.toolId ? { toolId: e.toolId } : {}),
        ...(e.ts ? { ts: e.ts } : {}),
      }
    } else if (e.kind === 'file') {
      if (e.toolId) {
        const k = `${e.toolId}|${e.ref}`
        if (toolMedia[k]) continue // the same file in a tool's input and its output
        toolMedia = { ...toolMedia, [k]: true }
      }
      item = {
        key,
        seq: e.seq,
        sub: e.sub,
        kind: 'file',
        ref: e.ref,
        name: e.name,
        ext: e.ext,
        ...(e.toolId ? { toolId: e.toolId } : {}),
        ...(e.ts ? { ts: e.ts } : {}),
      }
    } else if (e.kind === 'tool_call') {
      const prev = tools[e.id]
      tools[e.id] = { callId: e.id, tool: e.name, argsPreview: e.input, status: prev?.status ?? 'in_progress', output: prev?.output, seq: e.seq }
      if (!prev) item = { key, seq: e.seq, sub: e.sub, kind: 'tool', callId: e.id }
    } else {
      const prev = tools[e.id]
      const status = e.ok ? 'completed' : 'failed'
      if (e.agentId) agents = { ...agents, [e.id]: e.agentId }
      if (prev) tools[e.id] = { ...prev, status, output: e.text }
      else {
        // The call is older than the backlog window: show the result on its own card.
        tools[e.id] = { callId: e.id, tool: '결과', argsPreview: '', status, output: e.text, seq: e.seq }
        item = { key, seq: e.seq, sub: e.sub, kind: 'tool', callId: e.id }
      }
    }
    if (item) {
      if (last && before(item, last) < 0) unordered = true
      items.push(item)
    }
  }
  if (unordered) items.sort(before)
  return { ...state, items, tools, seen, cmuxIds, toolMedia, lastSeq, agents, unavailable: undefined }
}
