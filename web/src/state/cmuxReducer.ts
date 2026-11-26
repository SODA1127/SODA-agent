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

export interface CmuxChatState {
  items: ChatItem[]
  tools: Record<string, ToolCallView>
  /** Highest seq seen: resume point for `since`. */
  lastSeq: number
  seen: Record<string, true>
  /** cmux message ids already shown. The same message can repeat in later lines; it shows once. */
  cmuxIds: Record<string, true>
  /** Newest background tasks snapshot (the `tasks` event with the highest seq, sub). */
  tasks?: { seq: number; sub: number; items: CmuxTask[] }
  /** From the hub: is the Mac runner connected? undefined until the first frame. */
  runnerOnline?: boolean
  unavailable?: string
  /** The session's `/` menu (from the runner on subscribe). */
  catalog?: SlashEntry[]
}

export function initialCmuxState(): CmuxChatState {
  return { items: [], tools: {}, lastSeq: 0, seen: {}, cmuxIds: {} }
}

const keyOf = (e: { seq: number; sub: number }) => `${e.seq}.${e.sub}`
const before = (a: { seq: number; sub: number }, b: { seq: number; sub: number }) => a.seq - b.seq || a.sub - b.sub

/** Pure fold of stream frames. Duplicate (seq, sub) pairs are ignored. */
export function applyCmux(state: CmuxChatState, msg: CmuxStreamMessage): CmuxChatState {
  switch (msg.type) {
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

function applyEvents(state: CmuxChatState, events: CmuxEvent[]): CmuxChatState {
  const fresh = events.filter((e) => !state.seen[keyOf(e)])
  if (fresh.length === 0) return state
  const seen = { ...state.seen }
  const tools = { ...state.tools }
  const items = [...state.items]
  let cmuxIds = state.cmuxIds
  let lastSeq = state.lastSeq
  let tasks = state.tasks
  let unordered = false
  for (const e of [...fresh].sort(before)) {
    const key = keyOf(e)
    if (seen[key]) continue
    seen[key] = true
    lastSeq = Math.max(lastSeq, e.seq)
    const last = items[items.length - 1]
    let item: ChatItem | undefined
    if (e.kind === 'tasks') {
      if (!tasks || before(tasks, e) < 0) tasks = { seq: e.seq, sub: e.sub, items: e.items }
    } else if (e.kind === 'message') {
      if (e.via === 'cmux' && e.messageId) {
        const id = e.messageId.toLowerCase()
        if (cmuxIds[id]) continue
        cmuxIds = { ...cmuxIds, [id]: true }
        item = { key, seq: e.seq, sub: e.sub, kind: 'message', role: e.role, text: e.text, ts: e.ts, via: 'cmux', from: e.from, messageId: e.messageId }
      } else {
        item = { key, seq: e.seq, sub: e.sub, kind: 'message', role: e.role, text: e.text, ts: e.ts }
      }
    } else if (e.kind === 'tool_call') {
      const prev = tools[e.id]
      tools[e.id] = { callId: e.id, tool: e.name, argsPreview: e.input, status: prev?.status ?? 'in_progress', output: prev?.output, seq: e.seq }
      if (!prev) item = { key, seq: e.seq, sub: e.sub, kind: 'tool', callId: e.id }
    } else {
      const prev = tools[e.id]
      const status = e.ok ? 'completed' : 'failed'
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
  return { ...state, items, tools, seen, cmuxIds, lastSeq, tasks, unavailable: undefined }
}
