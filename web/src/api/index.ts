import type { ConsoleApi } from './ConsoleApi'
import { HttpApi } from './HttpApi'
import { MockApi } from './mock/MockApi'

export type { ConsoleApi } from './ConsoleApi'
export { ApiError } from './ConsoleApi'
export { MockApi } from './mock/MockApi'
export { HttpApi } from './HttpApi'

/**
 * `VITE_API=mock` (default) or `?mock=1` selects MockApi. `?speed=4` plays mock scenarios faster.
 */
export function createApi(search = typeof window === 'undefined' ? '' : window.location.search): ConsoleApi {
  const params = new URLSearchParams(search)
  const useMock = (import.meta.env.VITE_API ?? 'mock') === 'mock' || params.get('mock') === '1'
  if (!useMock) return new HttpApi()
  const speed = Number(params.get('speed') ?? '1')
  return new MockApi({ speed: Number.isFinite(speed) && speed > 0 ? speed : 1 })
}

export function isMockApi(api: ConsoleApi): api is MockApi {
  return api instanceof MockApi
}
