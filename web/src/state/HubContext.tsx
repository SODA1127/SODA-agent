import { createContext, useContext, useEffect, useMemo, useSyncExternalStore } from 'react'
import type { ConnectionStatus } from '../api/types'
import { initialSprintState, type PermissionAskView, type SprintViewState } from './sprintReducer'
import type { StreamHub } from './streamHub'

export const HubContext = createContext<StreamHub | null>(null)

export function useHub(): StreamHub {
  const hub = useContext(HubContext)
  if (!hub) throw new Error('useHub must be used inside <HubContext.Provider>')
  return hub
}

export function useHubVersion(): number {
  const hub = useHub()
  return useSyncExternalStore(hub.subscribe, hub.getVersion, hub.getVersion)
}

/** Live view state of one sprint, streamed from `since=0` and kept up to date. */
export function useSprintStream(sprintId: string | undefined): {
  state: SprintViewState
  status: ConnectionStatus | undefined
} {
  const hub = useHub()
  const version = useHubVersion()
  useEffect(() => {
    if (sprintId) hub.ensure(sprintId)
  }, [hub, sprintId])
  return useMemo(
    () => ({
      state: (sprintId && hub.get(sprintId)) || initialSprintState(sprintId ?? ''),
      status: sprintId ? hub.statusOf(sprintId) : undefined,
    }),
    [hub, sprintId, version],
  )
}

export function usePendingAsks(): PermissionAskView[] {
  const hub = useHub()
  const version = useHubVersion()
  return useMemo(() => hub.pendingAsks, [hub, version])
}

export function useDisconnected(): boolean {
  const hub = useHub()
  useHubVersion()
  return hub.disconnected
}
