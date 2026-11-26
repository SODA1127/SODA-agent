import { PERMISSION_TIMEOUT_MS, type DecidedBy, type Decision, type SprintEventBody } from '../types'
import type { Step } from './scenarios'

export interface RunOptions {
  /** 1 = real time, 4 = four times faster, Infinity = no delay. */
  speed: number
  /** Real milliseconds before an unanswered ask is denied. Not scaled by speed. */
  permissionTimeoutMs?: number
  newAskId: () => string
  emit: (body: SprintEventBody) => void
}

/**
 * Plays scenario steps with timers, like a runner that keeps working on the server
 * whether or not anyone is watching. Permission asks pause the run until decided.
 */
export class ScenarioRun {
  private queue: Step[]
  private timer: ReturnType<typeof setTimeout> | undefined
  private askTimer: ReturnType<typeof setTimeout> | undefined
  private waiting: { askId: string; onAllow: Step[]; onDeny: Step[] } | undefined
  private readonly inProgress = new Set<string>()
  private finished = false
  private readonly opts: RunOptions

  constructor(steps: Step[], opts: RunOptions) {
    this.queue = [...steps]
    this.opts = opts
  }

  get isFinished(): boolean {
    return this.finished
  }

  get pendingAskId(): string | undefined {
    return this.waiting?.askId
  }

  start(): void {
    this.next()
  }

  /** Returns false when the ask is not the one this run waits for. */
  decide(askId: string, decision: Decision, by: DecidedBy = 'user'): boolean {
    const w = this.waiting
    if (this.finished || !w || w.askId !== askId) return false
    clearTimeout(this.askTimer)
    this.waiting = undefined
    this.emit({ type: 'permission_resolved', askId, decision, by })
    this.queue.unshift(...(decision === 'allow' ? w.onAllow : w.onDeny))
    this.next()
    return true
  }

  /** Stops the run now: denies a waiting ask, fails open tool calls, emits `done cancelled`. */
  cancel(): boolean {
    if (this.finished) return false
    clearTimeout(this.timer)
    clearTimeout(this.askTimer)
    if (this.waiting) {
      this.emit({ type: 'permission_resolved', askId: this.waiting.askId, decision: 'deny', by: 'policy' })
      this.waiting = undefined
    }
    for (const callId of [...this.inProgress]) {
      this.emit({ type: 'tool_update', callId, status: 'failed', output: 'cancelled' })
    }
    this.emit({ type: 'message', text: '사용자가 스프린트를 취소했습니다. worktree와 브랜치를 정리합니다.' })
    this.emit({ type: 'done', state: 'cancelled', stopReason: 'user_cancelled' })
    this.queue = []
    return true
  }

  /** Stops timers without emitting anything (used when the mock is torn down). */
  dispose(): void {
    clearTimeout(this.timer)
    clearTimeout(this.askTimer)
    this.finished = true
  }

  private emit(body: SprintEventBody): void {
    if (body.type === 'tool_call') this.inProgress.add(body.callId)
    if (body.type === 'tool_update' && body.status !== 'in_progress') this.inProgress.delete(body.callId)
    if (body.type === 'done') this.finished = true
    this.opts.emit(body)
  }

  private next(): void {
    if (this.finished || this.waiting) return
    const step = this.queue.shift()
    if (!step) return
    const speed = this.opts.speed
    const delay = speed === Infinity ? 0 : step.delay / speed
    this.timer = setTimeout(() => this.run(step), delay)
  }

  private run(step: Step): void {
    if (this.finished) return
    if ('event' in step) {
      this.emit(step.event)
      this.next()
      return
    }
    const askId = this.opts.newAskId()
    this.waiting = { askId, onAllow: step.onAllow, onDeny: step.onDeny }
    this.emit({ type: 'permission_ask', askId, ...step.ask })
    this.askTimer = setTimeout(
      () => this.decide(askId, 'deny', 'timeout'),
      this.opts.permissionTimeoutMs ?? PERMISSION_TIMEOUT_MS,
    )
  }
}

/**
 * Walks steps synchronously and returns the event bodies with their delays.
 * Used to build the history of seeded, already finished sprints.
 */
export function walkSteps(
  steps: Step[],
  decision: Decision,
  newAskId: () => string,
): { delay: number; body: SprintEventBody }[] {
  const out: { delay: number; body: SprintEventBody }[] = []
  const visit = (list: Step[]) => {
    for (const step of list) {
      if ('event' in step) {
        out.push({ delay: step.delay, body: step.event })
        continue
      }
      const askId = newAskId()
      out.push({ delay: step.delay, body: { type: 'permission_ask', askId, ...step.ask } })
      out.push({ delay: 8000, body: { type: 'permission_resolved', askId, decision, by: 'user' } })
      visit(decision === 'allow' ? step.onAllow : step.onDeny)
    }
  }
  visit(steps)
  return out
}
