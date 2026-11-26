import {
  ApiError,
  type CmuxCallback,
  type CmuxLiveCallback,
  type ConsoleApi,
  type EventCallback,
  type StatusCallback,
} from '../ConsoleApi'
import {
  PROFILES,
  REMOTE_PROFILE_CAP,
  type AttachmentBegin,
  type CmuxSessionList,
  type CreateCmuxSessionInput,
  type CreateProjectInput,
  type CreateSprintInput,
  type Decision,
  type DiffFile,
  type FetchMediaOptions,
  type SessionKey,
  type Project,
  type Skill,
  type SprintDetail,
  type SprintEvent,
  type SprintEventBody,
  type SprintSummary,
} from '../types'
import { MockCmux } from './cmux'
import { ScenarioRun, walkSteps } from './runner'
import { buildScenario, SCENARIO_IDS, type Scenario, type ScenarioId } from './scenarios'
import { SEED_PROJECTS, SEED_SKILLS, SEED_SPRINTS, type SeedSprint } from './seed'

export interface MockApiOptions {
  /** Scenario playback speed. 1 = real time, Infinity = instant. */
  speed?: number
  /** Simulated network latency for requests and stream connects (ms). */
  latency?: number
  /** Load seeded projects and sprints. Default true. */
  seed?: boolean
  /** Start the seeded live sprints right away. Default true. */
  autoStart?: boolean
  /** Real ms before an unanswered permission ask is denied. Default 120 000. */
  permissionTimeoutMs?: number
  now?: () => number
  /** Mock Mac runner state for the cmux screens. Default true. */
  cmuxRunnerOnline?: boolean
  /** Start with the TOTP step-up done (writes work without the code modal). */
  stepUpActive?: boolean
  /** Raise a cmux permission ask on load. */
  cmuxAsk?: boolean
  /** The mock Mac has `remote.disabled`. */
  remoteDisabled?: boolean
  /** Add a console-created session that waits for folder trust. */
  cmuxTrust?: boolean
  /** The next this many cmux sends fail (`cmux_failed`). */
  cmuxSendFailures?: number
  /** The transcript line of a sent message arrives before the send result. */
  cmuxEventFirst?: boolean
  /** The next this many slash commands answer `busy`. */
  cmuxSlashBusy?: number
  /** Chat streams send no `/` menu on subscribe (only when asked). */
  cmuxNoCatalog?: boolean
  /** The home cmux session gets a long transcript (history paging). */
  cmuxLongHistory?: boolean | 'sparse'
  /** Older pages answer this much later (ms). */
  cmuxHistoryDelayMs?: number
  /** The next this many older-page requests are never answered (a lost reply). */
  cmuxHistoryDrop?: number
  /** The next this many attachment uploads fail half way (`runner_error`). */
  cmuxAttachFailures?: number
}

interface Subscriber {
  cb: EventCallback
  onStatus?: StatusCallback
  since: number
  open: boolean
  closed: boolean
}

interface SprintRecord {
  detail: SprintDetail
  scenario: Scenario
  events: SprintEvent[]
  diff: DiffFile[]
  run?: ScenarioRun
  subs: Set<Subscriber>
}

const clone = <T>(v: T): T => structuredClone(v)
/** Seeded history is stretched so finished sprints look like real multi-minute runs. */
const HISTORY_TIME_SCALE = 7

export class MockApi implements ConsoleApi {
  readonly kind = 'mock' as const
  readonly cmuxKind = 'mock' as const
  readonly cmux: MockCmux
  private readonly speed: number
  private readonly latency: number
  private readonly permissionTimeoutMs: number | undefined
  private readonly now: () => number
  private projects: Omit<Project, 'lastSprint'>[] = []
  private skills: Skill[] = []
  private readonly sprints = new Map<string, SprintRecord>()
  private readonly asks = new Map<string, string>()
  private sprintCounter = 140
  private askCounter = 0
  private scenarioCursor = 0
  private forcedScenario: ScenarioId | undefined
  private downUntil = 0
  private downTimer: ReturnType<typeof setTimeout> | undefined
  private readonly pendingTimers = new Set<ReturnType<typeof setTimeout>>()

  constructor(opts: MockApiOptions = {}) {
    this.speed = opts.speed ?? 1
    this.latency = opts.latency ?? 120
    this.permissionTimeoutMs = opts.permissionTimeoutMs
    this.now = opts.now ?? Date.now
    if (opts.seed ?? true) this.loadSeed(opts.autoStart ?? true)
    this.cmux = new MockCmux({
      speed: this.speed,
      latency: this.latency,
      now: this.now,
      runnerOnline: opts.cmuxRunnerOnline,
      autoStart: opts.autoStart ?? true,
      stepUpActive: opts.stepUpActive,
      ask: opts.cmuxAsk,
      remoteDisabled: opts.remoteDisabled,
      trust: opts.cmuxTrust,
      sendFailures: opts.cmuxSendFailures,
      eventFirst: opts.cmuxEventFirst,
      slashBusy: opts.cmuxSlashBusy,
      noCatalog: opts.cmuxNoCatalog,
      longHistory: opts.cmuxLongHistory,
      historyDelayMs: opts.cmuxHistoryDelayMs,
      historyDrop: opts.cmuxHistoryDrop,
      attachFailures: opts.cmuxAttachFailures,
      askTimeoutMs: opts.permissionTimeoutMs,
    })
  }

  // ---- mock-only controls -------------------------------------------------

  /** Use this scenario for the next created sprint (otherwise round-robin). */
  setNextScenario(id: ScenarioId | undefined): void {
    this.forcedScenario = id
  }

  /** Drop every open stream and refuse new ones for `ms`. Clients should reconnect with `since`. */
  simulateDisconnect(ms = 4000): void {
    this.downUntil = this.now() + ms
    for (const rec of this.sprints.values()) {
      for (const sub of rec.subs) this.closeSub(rec, sub)
    }
    this.cmux.disconnect(ms)
    clearTimeout(this.downTimer)
    this.downTimer = setTimeout(() => (this.downUntil = 0), ms)
  }

  get isDown(): boolean {
    return this.downUntil > this.now()
  }

  addProject(project: Omit<Project, 'lastSprint'>): void {
    this.projects.push(project)
  }

  addSkill(skill: Skill): void {
    this.skills.push(skill)
  }

  /** Stops all timers. */
  dispose(): void {
    for (const rec of this.sprints.values()) rec.run?.dispose()
    for (const t of this.pendingTimers) clearTimeout(t)
    clearTimeout(this.downTimer)
    this.cmux.dispose()
  }

  // ---- ConsoleApi ---------------------------------------------------------

  async listProjects(): Promise<Project[]> {
    await this.wait()
    return this.projects.map((p) => {
      const last = this.sprintsOf(p.id)[0]
      return clone({ ...p, lastSprint: last ? summaryOf(last.detail) : undefined })
    })
  }

  async listSkills(): Promise<Skill[]> {
    await this.wait()
    return clone(this.skills)
  }

  async listSprints(projectId: string): Promise<SprintSummary[]> {
    await this.wait()
    if (!this.projects.some((p) => p.id === projectId)) throw new ApiError(404, 'project not found')
    return this.sprintsOf(projectId).map((r) => clone(summaryOf(r.detail)))
  }

  async getSprint(sprintId: string): Promise<SprintDetail> {
    await this.wait()
    return clone(this.record(sprintId).detail)
  }

  async getDiff(sprintId: string): Promise<DiffFile[]> {
    await this.wait()
    const rec = this.record(sprintId)
    return rec.detail.state === 'done' ? clone(rec.diff) : []
  }

  async createSprint(input: CreateSprintInput): Promise<{ sprintId: string }> {
    await this.wait()
    if (!this.projects.some((p) => p.id === input.projectId)) throw new ApiError(400, 'unknown project')
    if (!this.skills.some((s) => s.id === input.skill)) throw new ApiError(400, 'unknown skill')
    if (!input.goal.trim()) throw new ApiError(400, 'goal is required')
    if (PROFILES.indexOf(input.profile) > PROFILES.indexOf(REMOTE_PROFILE_CAP)) {
      throw new ApiError(400, `remote sprints are capped at ${REMOTE_PROFILE_CAP}`)
    }
    const id = this.forcedScenario ?? SCENARIO_IDS[this.scenarioCursor++ % SCENARIO_IDS.length]
    this.forcedScenario = undefined
    const rec = this.addSprint(
      { projectId: input.projectId, skill: input.skill, goal: input.goal.trim(), scenario: () => buildScenario(id) },
      this.now(),
    )
    this.startRun(rec)
    return { sprintId: rec.detail.id }
  }

  async cancelSprint(sprintId: string): Promise<void> {
    await this.wait()
    const rec = this.record(sprintId)
    if (!rec.run || !rec.run.cancel()) throw new ApiError(409, 'sprint is not running')
  }

  async decidePermission(askId: string, decision: Decision): Promise<void> {
    await this.wait()
    const sprintId = this.asks.get(askId)
    const rec = sprintId ? this.sprints.get(sprintId) : undefined
    if (!rec) throw new ApiError(404, 'ask not found')
    if (!rec.run || !rec.run.decide(askId, decision, 'user')) throw new ApiError(409, 'ask already resolved')
  }

  subscribe(sprintId: string, since: number, cb: EventCallback, onStatus?: StatusCallback): () => void {
    const rec = this.sprints.get(sprintId)
    const sub: Subscriber = { cb, onStatus, since, open: false, closed: false }
    onStatus?.('connecting')
    this.later(() => {
      if (sub.closed) return
      if (!rec || this.isDown) {
        sub.closed = true
        onStatus?.('closed')
        return
      }
      sub.open = true
      rec.subs.add(sub)
      onStatus?.('open')
      for (const e of rec.events) if (e.seq > since) cb(clone(e))
    }, this.latency)
    return () => {
      sub.closed = true
      rec?.subs.delete(sub)
    }
  }

  listCmuxSessions(): Promise<CmuxSessionList> {
    return this.cmux.list()
  }

  listCmuxWorkspaces() {
    return this.cmux.listWorkspaces()
  }

  /** Open mock chat streams (history answers go to the newest one of a session). */
  private readonly cmuxStreams = new Map<string, CmuxCallback>()

  subscribeCmux(sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback): () => void {
    this.cmuxStreams.set(sessionId, cb)
    const stop = this.cmux.subscribe(sessionId, since, cb, onStatus)
    return () => {
      if (this.cmuxStreams.get(sessionId) === cb) this.cmuxStreams.delete(sessionId)
      stop()
    }
  }

  requestCmuxCatalog(sessionId: string): boolean {
    const cb = this.cmuxStreams.get(sessionId)
    if (!cb) return false
    this.cmux.catalog(sessionId, (m) => this.cmuxStreams.get(sessionId) === cb && cb(m))
    return true
  }

  requestCmuxHistory(sessionId: string, beforeSeq: number, limit: number, clientReqId?: string): boolean {
    const cb = this.cmuxStreams.get(sessionId)
    if (!cb) return false
    this.cmux.history(sessionId, beforeSeq, limit, (m) => {
      if (this.cmuxStreams.get(sessionId) === cb) cb(m.type === 'history' && clientReqId ? { ...m, clientReqId } : m)
    })
    return true
  }

  fetchCmuxMedia(sessionId: string, ref: string, opts?: FetchMediaOptions) {
    return this.cmux.fetchMedia(sessionId, ref, opts)
  }

  downloadCmuxFile(sessionId: string, ref: string, opts?: FetchMediaOptions) {
    return this.cmux.downloadFile(sessionId, ref, opts)
  }

  listRepoProjects() {
    return this.cmux.listProjects()
  }

  createProject(input: CreateProjectInput) {
    return this.cmux.createProject(input)
  }

  createCmuxSession(input: CreateCmuxSessionInput) {
    return this.cmux.createSession(input)
  }

  sendCmuxMessage(sessionId: string, text: string) {
    return this.cmux.sendMessage(sessionId, text)
  }

  sendCmuxSlash(sessionId: string, text: string) {
    return this.cmux.sendSlash(sessionId, text)
  }

  readCmuxScreen(sessionId: string) {
    return this.cmux.readScreen(sessionId)
  }

  sendCmuxKey(sessionId: string, key: SessionKey) {
    return this.cmux.sendKey(sessionId, key)
  }

  beginAttachment(sessionId: string, meta: AttachmentBegin) {
    return this.cmux.beginAttachment(sessionId, meta)
  }

  sendAttachmentChunk(uploadId: string, index: number, data: string) {
    return this.cmux.attachmentChunk(uploadId, index, data)
  }

  endAttachment(uploadId: string) {
    return this.cmux.endAttachment(uploadId)
  }

  abortAttachment(uploadId: string) {
    return this.cmux.abortAttachment(uploadId)
  }

  trustCmuxFolder(sessionId: string) {
    return this.cmux.trustFolder(sessionId)
  }

  closeCmuxSession(sessionId: string) {
    return this.cmux.closeSession(sessionId)
  }

  decideCmuxPermission(askId: string, decision: Decision) {
    return this.cmux.decide(askId, decision)
  }

  subscribeCmuxLive(cb: CmuxLiveCallback, onStatus?: StatusCallback): () => void {
    return this.cmux.subscribeLive(cb, onStatus)
  }

  getStepUp() {
    return this.cmux.stepUpState()
  }

  verifyStepUp(code: string) {
    return this.cmux.verifyStepUp(code)
  }

  lockStepUp() {
    return this.cmux.lockStepUp()
  }

  // ---- internals ----------------------------------------------------------

  private loadSeed(autoStart: boolean): void {
    this.projects = clone(SEED_PROJECTS)
    this.skills = clone(SEED_SKILLS)
    const now = this.now()
    for (const seed of SEED_SPRINTS) {
      if (seed.live) {
        const rec = this.addSprint(seed, now)
        if (autoStart) this.startRun(rec)
        continue
      }
      const start = now - (seed.startedAgoMin ?? 60) * 60_000
      const rec = this.addSprint(seed, start)
      let t = start
      for (const { delay, body } of walkSteps(rec.scenario.steps, seed.decision ?? 'allow', () => this.newAskId(rec))) {
        t += delay * HISTORY_TIME_SCALE
        this.emit(rec, body, t)
      }
    }
  }

  private addSprint(seed: SeedSprint, startMs: number): SprintRecord {
    const id = `sp-${String(++this.sprintCounter).padStart(4, '0')}`
    const scenario = seed.scenario()
    const rec: SprintRecord = {
      detail: {
        id,
        projectId: seed.projectId,
        goal: seed.goal,
        skill: seed.skill,
        state: 'running',
        attempts: 0,
        branch: `soda/${id}`,
        startedAt: new Date(startMs).toISOString(),
        contract: scenario.contract,
      },
      scenario,
      events: [],
      diff: scenario.diff,
      subs: new Set(),
    }
    this.sprints.set(id, rec)
    return rec
  }

  private startRun(rec: SprintRecord): void {
    rec.run = new ScenarioRun(rec.scenario.steps, {
      speed: this.speed,
      permissionTimeoutMs: this.permissionTimeoutMs,
      newAskId: () => this.newAskId(rec),
      emit: (body) => this.emit(rec, body, this.now()),
    })
    rec.run.start()
  }

  private newAskId(rec: SprintRecord): string {
    const askId = `ask-${++this.askCounter}`
    this.asks.set(askId, rec.detail.id)
    return askId
  }

  private emit(rec: SprintRecord, body: SprintEventBody, atMs: number): void {
    const event = { ...body, seq: rec.events.length + 1, ts: new Date(atMs).toISOString(), sprintId: rec.detail.id } as SprintEvent
    rec.events.push(event)
    const d = rec.detail
    if (body.type === 'phase') d.attempts = Math.max(d.attempts, body.attempt)
    if (body.type === 'done') {
      d.state = body.state
      d.endedAt = event.ts
      if (body.state !== 'done') d.branch = undefined
      const passed = body.state === 'done'
      d.result = {
        stopReason: body.stopReason,
        diffStat: passed ? diffStatOf(rec.diff) : { files: 0, additions: 0, deletions: 0 },
        evaluation: body.state === 'cancelled' ? undefined : rec.scenario.evaluation,
      }
    }
    for (const sub of rec.subs) if (sub.open && !sub.closed) sub.cb(clone(event))
  }

  private closeSub(rec: SprintRecord, sub: Subscriber): void {
    if (sub.closed) return
    sub.closed = true
    rec.subs.delete(sub)
    sub.onStatus?.('closed')
  }

  private sprintsOf(projectId: string): SprintRecord[] {
    return [...this.sprints.values()]
      .filter((r) => r.detail.projectId === projectId)
      .sort((a, b) => b.detail.startedAt.localeCompare(a.detail.startedAt) || b.detail.id.localeCompare(a.detail.id))
  }

  private record(sprintId: string): SprintRecord {
    const rec = this.sprints.get(sprintId)
    if (!rec) throw new ApiError(404, 'sprint not found')
    return rec
  }

  private later(fn: () => void, ms: number): void {
    const t = setTimeout(() => {
      this.pendingTimers.delete(t)
      fn()
    }, ms)
    this.pendingTimers.add(t)
  }

  private wait(): Promise<void> {
    if (this.latency <= 0) return Promise.resolve()
    return new Promise((resolve) => this.later(resolve, this.latency))
  }
}

function summaryOf(d: SprintDetail): SprintSummary {
  const { id, projectId, goal, skill, state, attempts, branch, startedAt, endedAt } = d
  return { id, projectId, goal, skill, state, attempts, branch, startedAt, endedAt }
}

export function diffStatOf(files: DiffFile[]) {
  return files.reduce(
    (acc, f) => ({ files: acc.files + 1, additions: acc.additions + f.additions, deletions: acc.deletions + f.deletions }),
    { files: 0, additions: 0, deletions: 0 },
  )
}
