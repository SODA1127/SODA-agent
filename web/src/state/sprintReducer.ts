import type {
  DecidedBy,
  Decision,
  Phase,
  SprintEvent,
  SprintState,
  ToolStatus,
} from '../api/types'

export interface ToolCallView {
  callId: string
  tool: string
  argsPreview: string
  status: ToolStatus
  output?: string
  seq: number
}

export interface PermissionAskView {
  askId: string
  sprintId: string
  tool: string
  argsPreview: string
  reason: string
  /** ISO time the ask was raised. The countdown runs from here. */
  ts: string
  resolved?: { decision: Decision; by: DecidedBy }
}

export interface SensorView {
  name: string
  passed: boolean
  evidence?: string
  attempt: number
  seq: number
}

export interface RoundView {
  attempt: number
  phases: Phase[]
  toolCalls: number
  sensors: SensorView[]
}

export type StreamItem =
  | { kind: 'phase'; seq: number; ts: string; phase: Phase; attempt: number }
  | { kind: 'message'; seq: number; ts: string; text: string }
  | { kind: 'tool'; seq: number; ts: string; callId: string }
  | { kind: 'permission'; seq: number; ts: string; askId: string }
  | { kind: 'handoff'; seq: number; ts: string; count: number }
  | { kind: 'sensor'; seq: number; ts: string; index: number }
  | { kind: 'done'; seq: number; ts: string; state: Exclude<SprintState, 'running'>; stopReason: string }

export interface SprintViewState {
  sprintId: string
  /** Highest seq applied. Events with `seq <= lastSeq` are duplicates and ignored. */
  lastSeq: number
  state: SprintState
  phase: Phase | null
  attempt: number
  items: StreamItem[]
  tools: Record<string, ToolCallView>
  asks: Record<string, PermissionAskView>
  sensors: SensorView[]
  rounds: RoundView[]
  handoffs: number
  stopReason?: string
}

export function initialSprintState(sprintId: string): SprintViewState {
  return {
    sprintId,
    lastSeq: 0,
    state: 'running',
    phase: null,
    attempt: 0,
    items: [],
    tools: {},
    asks: {},
    sensors: [],
    rounds: [],
    handoffs: 0,
  }
}

function withRound(rounds: RoundView[], attempt: number, update: (r: RoundView) => RoundView): RoundView[] {
  const a = Math.max(attempt, 1)
  const idx = rounds.findIndex((r) => r.attempt === a)
  if (idx === -1) {
    const next = [...rounds, update({ attempt: a, phases: [], toolCalls: 0, sensors: [] })]
    return next.sort((x, y) => x.attempt - y.attempt)
  }
  const next = rounds.slice()
  next[idx] = update(rounds[idx])
  return next
}

/**
 * Pure reducer: event stream → screen state. Never mutates `state`.
 * Duplicate or stale events (`seq <= lastSeq`) return the same object.
 * Events for another sprint are ignored too.
 */
export function applyEvent(state: SprintViewState, event: SprintEvent): SprintViewState {
  if (event.seq <= state.lastSeq) return state
  if (event.sprintId !== state.sprintId) return state
  const base = { seq: event.seq, ts: event.ts }
  const s: SprintViewState = { ...state, lastSeq: event.seq }

  switch (event.type) {
    case 'phase':
      return {
        ...s,
        phase: event.phase,
        attempt: event.attempt,
        items: [...s.items, { kind: 'phase', ...base, phase: event.phase, attempt: event.attempt }],
        rounds: withRound(s.rounds, event.attempt, (r) =>
          r.phases.includes(event.phase) ? r : { ...r, phases: [...r.phases, event.phase] },
        ),
      }

    case 'message':
      return { ...s, items: [...s.items, { kind: 'message', ...base, text: event.text }] }

    case 'tool_call': {
      const existing = s.tools[event.callId]
      const tool: ToolCallView = {
        callId: event.callId,
        tool: event.tool,
        argsPreview: event.argsPreview,
        // The update can come first when the stream joined mid-way. Keep its status.
        status: existing?.status ?? 'in_progress',
        output: existing?.output,
        seq: event.seq,
      }
      return {
        ...s,
        tools: { ...s.tools, [event.callId]: tool },
        items: existing ? s.items : [...s.items, { kind: 'tool', ...base, callId: event.callId }],
        rounds: withRound(s.rounds, s.attempt, (r) => ({ ...r, toolCalls: r.toolCalls + 1 })),
      }
    }

    case 'tool_update': {
      const existing = s.tools[event.callId]
      const tool: ToolCallView = existing
        ? { ...existing, status: event.status, output: event.output ?? existing.output }
        : { callId: event.callId, tool: 'unknown', argsPreview: '', status: event.status, output: event.output, seq: event.seq }
      return {
        ...s,
        tools: { ...s.tools, [event.callId]: tool },
        items: existing ? s.items : [...s.items, { kind: 'tool', ...base, callId: event.callId }],
      }
    }

    case 'permission_ask': {
      const ask: PermissionAskView = {
        askId: event.askId,
        sprintId: event.sprintId,
        tool: event.tool,
        argsPreview: event.argsPreview,
        reason: event.reason,
        ts: event.ts,
      }
      return {
        ...s,
        asks: { ...s.asks, [event.askId]: ask },
        items: [...s.items, { kind: 'permission', ...base, askId: event.askId }],
      }
    }

    case 'permission_resolved': {
      const existing = s.asks[event.askId]
      const ask: PermissionAskView = existing
        ? { ...existing, resolved: { decision: event.decision, by: event.by } }
        : {
            askId: event.askId,
            sprintId: event.sprintId,
            tool: 'unknown',
            argsPreview: '',
            reason: '',
            ts: event.ts,
            resolved: { decision: event.decision, by: event.by },
          }
      return {
        ...s,
        asks: { ...s.asks, [event.askId]: ask },
        items: existing ? s.items : [...s.items, { kind: 'permission', ...base, askId: event.askId }],
      }
    }

    case 'handoff':
      return {
        ...s,
        handoffs: Math.max(s.handoffs, event.count),
        items: [...s.items, { kind: 'handoff', ...base, count: event.count }],
      }

    case 'sensor': {
      const sensor: SensorView = {
        name: event.name,
        passed: event.passed,
        evidence: event.evidence,
        attempt: Math.max(s.attempt, 1),
        seq: event.seq,
      }
      return {
        ...s,
        sensors: [...s.sensors, sensor],
        items: [...s.items, { kind: 'sensor', ...base, index: s.sensors.length }],
        rounds: withRound(s.rounds, sensor.attempt, (r) => ({ ...r, sensors: [...r.sensors, sensor] })),
      }
    }

    case 'done':
      return {
        ...s,
        state: event.state,
        stopReason: event.stopReason,
        items: [...s.items, { kind: 'done', ...base, state: event.state, stopReason: event.stopReason }],
      }
  }
}

export function applyEvents(state: SprintViewState, events: SprintEvent[]): SprintViewState {
  return events.reduce(applyEvent, state)
}

/** Asks still waiting for a decision. None once the sprint has ended. */
export function pendingAsks(state: SprintViewState): PermissionAskView[] {
  if (state.state !== 'running') return []
  return Object.values(state.asks)
    .filter((a) => !a.resolved)
    .sort((a, b) => a.ts.localeCompare(b.ts))
}

/** Sensors of the latest attempt that has any. */
export function latestSensors(state: SprintViewState): SensorView[] {
  const last = [...state.rounds].reverse().find((r) => r.sensors.length > 0)
  return last ? last.sensors : []
}
