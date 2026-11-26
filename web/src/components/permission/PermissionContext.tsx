import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useApi } from '../../api/ApiContext'
import { errorText } from '../../api/ConsoleApi'
import { useAllSprints, useDecidePermission } from '../../api/queries'
import type { CmuxAsk, Decision } from '../../api/types'
import { useHub, usePendingAsks } from '../../state/HubContext'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import type { PermissionAskView } from '../../state/sprintReducer'
import { useCmuxLive } from '../../state/useCmuxLive'

/** A pending ask from a sprint (mock backend) or from a console-created cmux session. */
export type QueueAsk = ({ kind: 'sprint' } & PermissionAskView) | ({ kind: 'cmux'; sprintId?: undefined } & CmuxAsk)

interface PermissionCtx {
  /** Pending asks across running sprints and cmux sessions, oldest first. */
  queue: QueueAsk[]
  decide: (askId: string, decision: Decision) => void
  busyAskId: string | null
  error: string | null
  sheetOpen: boolean
  setSheetOpen: (open: boolean) => void
}

const Ctx = createContext<PermissionCtx | null>(null)

export function usePermissions(): PermissionCtx {
  const v = useContext(Ctx)
  if (!v) throw new Error('usePermissions must be used inside <PermissionProvider>')
  return v
}

/**
 * Watches every running sprint and the app-wide cmux live socket so asks show up wherever
 * the user is, and owns the decide action plus the mobile sheet's open state.
 * cmux decisions are write actions: they go through the TOTP step-up.
 */
export function PermissionProvider({ children, pollMs = 10_000 }: { children: ReactNode; pollMs?: number }) {
  const api = useApi()
  const hub = useHub()
  const { guard } = useStepUp()
  const { sprints } = useAllSprints(pollMs)
  const runningIds = sprints.filter((s) => s.state === 'running').map((s) => s.id).join(',')
  useEffect(() => {
    if (runningIds) for (const id of runningIds.split(',')) hub.ensure(id)
  }, [hub, runningIds])

  const sprintAsks = usePendingAsks()
  const live = useCmuxLive()
  const queue = useMemo<QueueAsk[]>(
    () =>
      [
        ...sprintAsks.map((a) => ({ ...a, kind: 'sprint' as const })),
        ...live.asks.map((a) => ({ ...a, kind: 'cmux' as const })),
      ].sort((a, b) => a.ts.localeCompare(b.ts)),
    [sprintAsks, live.asks],
  )
  const { mutate } = useDecidePermission()
  const [busyAskId, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [sheetOpen, setSheetOpen] = useState(false)

  const decide = useCallback(
    (askId: string, decision: Decision) => {
      setBusy(askId)
      setError(null)
      const ask = queue.find((a) => a.askId === askId)
      if (ask?.kind === 'cmux') {
        guard(() => api.decideCmuxPermission(askId, decision)).catch((e: unknown) => {
          setBusy(null)
          if (!isStepUpCancelled(e)) setError(errorText(e))
        })
        return
      }
      mutate(
        { askId, decision },
        {
          onError: (e) => {
            setBusy(null)
            setError(e instanceof Error && e.message ? e.message : '요청을 보내지 못했습니다')
          },
        },
      )
    },
    [mutate, queue, guard, api],
  )

  // Clear "busy" once the resolved/closed event has removed the ask from the queue.
  useEffect(() => {
    if (busyAskId && !queue.some((a) => a.askId === busyAskId)) setBusy(null)
  }, [queue, busyAskId])

  useEffect(() => {
    if (queue.length === 0) setSheetOpen(false)
  }, [queue.length])

  const value = useMemo(
    () => ({ queue, decide, busyAskId, error, sheetOpen, setSheetOpen }),
    [queue, decide, busyAskId, error, sheetOpen],
  )
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}
