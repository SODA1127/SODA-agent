import type { CmuxCallback, ConsoleApi, EventCallback, StatusCallback } from './ConsoleApi'
import { HttpApi } from './HttpApi'
import { MockApi } from './mock/MockApi'
import type { CreateSprintInput, Decision } from './types'

export type { ConsoleApi } from './ConsoleApi'
export { ApiError } from './ConsoleApi'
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
  subscribeCmux = (sessionId: string, since: number, cb: CmuxCallback, onStatus?: StatusCallback) =>
    this.cmux.subscribeCmux(sessionId, since, cb, onStatus)
}

type Kind = 'mock' | 'http'
const kindOf = (v: string | null | undefined): Kind | undefined => (v === 'mock' || v === 'http' ? v : undefined)

/**
 * Sprint screens: `VITE_API` (default `mock`). cmux screens: `VITE_CMUX_API`
 * (deploy builds default to `http`, dev and e2e builds to `mock`).
 * URL overrides: `?mock=1` (everything mock), `?cmux=mock|http`, `?speed=4`, `?runner=offline` (mock runner).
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
