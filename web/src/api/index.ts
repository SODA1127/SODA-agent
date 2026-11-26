import type { CmuxCallback, CmuxLiveCallback, ConsoleApi, EventCallback, StatusCallback } from './ConsoleApi'
import { HttpApi } from './HttpApi'
import { MockApi } from './mock/MockApi'
import type { AttachmentBegin, CreateCmuxSessionInput, CreateProjectInput, CreateSprintInput, Decision, FetchMediaOptions, SessionKey } from './types'

export type { ConsoleApi } from './ConsoleApi'
export { ApiError, errorText, isStepUpRequired } from './ConsoleApi'
export { MockApi } from './mock/MockApi'
export { HttpApi } from './HttpApi'

/** Sprint calls go to one backend, cmux calls to another. */
export class CompositeApi implements ConsoleApi {
  readonly sprints: ConsoleApi
  readonly cmux: ConsoleApi
  readonly kind: ConsoleApi['kind']
  readonly cmuxKind: ConsoleApi['cmuxKind']

  constructor(sprints: ConsoleApi, cmux: ConsoleApi) {
    this.sprints = sprints
    this.cmux = cmux
    this.kind = sprints.kind
    this.cmuxKind = cmux.cmuxKind
  }

  listProjects = () => this.sprints.listProjects()
  listSkills = () => this.sprints.listSkills()
  listSprints = (projectId: string) => this.sprints.listSprints(projectId)
  getSprint = (sprintId: string) => this.sprints.getSprint(sprintId)
  getDiff = (sprintId: string) => this.sprints.getDiff(sprintId)
  createSprint = (input: CreateSprintInput) => this.sprints.createSprint(input)
  cancelSprint = (sprintId: string) => this.sprints.cancelSprint(sprintId)
  decidePermission = (askId: string, decision: Decision) => this.sprints.decidePermission(askId, decision)
  subscribe = (sprintId: string, since: number, cb: EventCallback, onStatus?: StatusCallback) =>
    this.sprints.subscribe(sprintId, since, cb, onStatus)
  listCmuxSessions = () => this.cmux.listCmuxSessions()
  listCmuxWorkspaces = () => this.cmux.listCmuxWorkspaces()
  subscribeCmux = (sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback) =>
    this.cmux.subscribeCmux(sessionId, since, cb, onStatus)
  fetchCmuxMedia = (sessionId: string, ref: string, opts?: FetchMediaOptions) => this.cmux.fetchCmuxMedia(sessionId, ref, opts)
  downloadCmuxFile = (sessionId: string, ref: string, opts?: FetchMediaOptions) => this.cmux.downloadCmuxFile(sessionId, ref, opts)
  // Remote control goes where cmux goes (the Mac runner).
  listRepoProjects = () => this.cmux.listRepoProjects()
  createProject = (input: CreateProjectInput) => this.cmux.createProject(input)
  createCmuxSession = (input: CreateCmuxSessionInput) => this.cmux.createCmuxSession(input)
  sendCmuxMessage = (sessionId: string, text: string) => this.cmux.sendCmuxMessage(sessionId, text)
  sendCmuxSlash = (sessionId: string, text: string) => this.cmux.sendCmuxSlash(sessionId, text)
  readCmuxScreen = (sessionId: string) => this.cmux.readCmuxScreen(sessionId)
  sendCmuxKey = (sessionId: string, key: SessionKey) => this.cmux.sendCmuxKey(sessionId, key)
  requestCmuxCatalog = (sessionId: string) => this.cmux.requestCmuxCatalog(sessionId)
  requestCmuxHistory = (sessionId: string, beforeSeq: number, limit: number, clientReqId?: string) =>
    this.cmux.requestCmuxHistory(sessionId, beforeSeq, limit, clientReqId)
  beginAttachment = (sessionId: string, meta: AttachmentBegin) => this.cmux.beginAttachment(sessionId, meta)
  sendAttachmentChunk = (uploadId: string, index: number, data: string) => this.cmux.sendAttachmentChunk(uploadId, index, data)
  endAttachment = (uploadId: string) => this.cmux.endAttachment(uploadId)
  abortAttachment = (uploadId: string) => this.cmux.abortAttachment(uploadId)
  trustCmuxFolder = (sessionId: string) => this.cmux.trustCmuxFolder(sessionId)
  closeCmuxSession = (sessionId: string) => this.cmux.closeCmuxSession(sessionId)
  decideCmuxPermission = (askId: string, decision: Decision) => this.cmux.decideCmuxPermission(askId, decision)
  subscribeCmuxLive = (cb: CmuxLiveCallback, onStatus?: StatusCallback) => this.cmux.subscribeCmuxLive(cb, onStatus)
  getStepUp = () => this.cmux.getStepUp()
  verifyStepUp = (code: string) => this.cmux.verifyStepUp(code)
  lockStepUp = () => this.cmux.lockStepUp()
}

type Kind = 'mock' | 'http'
const kindOf = (v: string | null | undefined): Kind | undefined => (v === 'mock' || v === 'http' ? v : undefined)

/**
 * Sprint screens: `VITE_API` (default `mock`). cmux screens: `VITE_CMUX_API`
 * (deploy builds default to `http`, dev and e2e builds to `mock`).
 * URL overrides: `?mock=1` (everything mock), `?cmux=mock|http`, `?speed=4`, `?runner=offline` (mock runner),
 * `?trust=1` (a mock session waiting for folder trust), `?stepup=1` (mock step-up already done), `?ask=1` (mock cmux permission ask on load), `?remote=off` (mock remote.disabled),
 * `?sendfail=1` (the next mock cmux send fails), `?slashbusy=1` (the first mock slash command answers `prompt_busy`),
 * `?nocatalog=1` (mock chat streams send no `/` menu until the console asks for it),
 * `?eventfirst=1` (a sent message's transcript line arrives before the send result),
 * `?histslow=<ms>` (older pages answer late), `?histdrop=<n>` (the next n older-page requests get no answer),
 * `?long=1` (the mock 회의 메모 정리 session has a long transcript, for paging back; `?long=sparse`: few bubbles per 200 lines),
 * `?attachfail=1` (the next mock attachment upload fails half way).
 */
export function createApi(search = typeof window === 'undefined' ? '' : window.location.search): ConsoleApi {
  const params = new URLSearchParams(search)
  const forceMock = params.get('mock') === '1'
  const sprintKind: Kind = forceMock ? 'mock' : (kindOf(import.meta.env.VITE_API) ?? 'mock')
  const cmuxKind: Kind = forceMock ? 'mock' : (kindOf(params.get('cmux')) ?? kindOf(import.meta.env.VITE_CMUX_API) ?? 'mock')
  const speed = Number(params.get('speed') ?? '1')
  const needMock = sprintKind === 'mock' || cmuxKind === 'mock'
  const mock = needMock
    ? new MockApi({
        speed: Number.isFinite(speed) && speed > 0 ? speed : 1,
        cmuxRunnerOnline: params.get('runner') !== 'offline',
        stepUpActive: params.get('stepup') === '1',
        cmuxAsk: params.get('ask') === '1',
        remoteDisabled: params.get('remote') === 'off',
        cmuxTrust: params.get('trust') === '1',
        cmuxSendFailures: Number(params.get('sendfail') ?? '0') || 0,
        cmuxEventFirst: params.get('eventfirst') === '1',
        cmuxSlashBusy: Number(params.get('slashbusy') ?? '0') || 0,
        cmuxNoCatalog: params.get('nocatalog') === '1',
        cmuxLongHistory: params.get('long') === 'sparse' ? 'sparse' : params.get('long') === '1',
        cmuxHistoryDelayMs: Number(params.get('histslow') ?? '0') || 0,
        cmuxHistoryDrop: Number(params.get('histdrop') ?? '0') || 0,
        cmuxAttachFailures: Number(params.get('attachfail') ?? '0') || 0,
      })
    : undefined
  const http = sprintKind === 'http' || cmuxKind === 'http' ? new HttpApi() : undefined
  if (sprintKind === cmuxKind) return (mock ?? http)!
  return new CompositeApi(sprintKind === 'mock' ? mock! : http!, cmuxKind === 'mock' ? mock! : http!)
}

/** The MockApi behind the sprint screens, if any (scenario picker, disconnect simulation). */
export function mockSprints(api: ConsoleApi): MockApi | undefined {
  if (api instanceof MockApi) return api
  if (api instanceof CompositeApi && api.sprints instanceof MockApi) return api.sprints
  return undefined
}

/** The MockApi behind the cmux screens, if any. */
export function mockCmux(api: ConsoleApi): MockApi | undefined {
  if (api instanceof MockApi) return api
  if (api instanceof CompositeApi && api.cmux instanceof MockApi) return api.cmux
  return undefined
}

export function isMockApi(api: ConsoleApi): api is MockApi {
  return api instanceof MockApi
}
