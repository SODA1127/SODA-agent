import { useEffect, useReducer, useRef, useState } from 'react'
import { useApi } from '../api/ApiContext'
import type { ConnectionStatus } from '../api/types'
import { applyCmux, initialCmuxState, type CmuxChatState } from './cmuxReducer'
import { startSeq } from './pendingMessages'

export const cmuxBackoff = (failures: number) => Math.min(1000 * 2 ** Math.max(failures - 1, 0), 15_000)

export interface CmuxStream {
  state: CmuxChatState
  status: ConnectionStatus
  /** The stream dropped after it had been open (or never opened): show the reconnect banner. */
  reconnecting: boolean
  reconnectNow: () => void
}

/** Follows one cmux session. Reconnects with `since=lastSeq` and backoff when the socket drops. */
export function useCmuxStream(sessionId: string): CmuxStream {
  const api = useApi()
  const [state, dispatch] = useReducer(applyCmux, undefined, initialCmuxState)
  const [status, setStatus] = useState<ConnectionStatus>('connecting')
  const [failures, setFailures] = useState(0)
  // A message sent earlier may still wait for its transcript line: start the stream before it
  // (not just the last 200 lines), so the line is there even after a reload.
  const [start] = useState(() => startSeq(sessionId))
  const lastSeq = useRef(start)
  const reconnect = useRef<() => void>(() => {})
  lastSeq.current = state.lastSeq > 0 ? state.lastSeq : start

  useEffect(() => {
    let disposed = false
    let unsub: (() => void) | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    let fails = 0
    const connect = () => {
      clearTimeout(timer)
      unsub?.()
      let ended = false
      unsub = api.subscribeCmux(
        sessionId,
        lastSeq.current,
        (m) => {
          if (!disposed && !ended) dispatch(m)
        },
        (s) => {
          if (disposed || ended) return
          setStatus(s)
          if (s === 'open') {
            fails = 0
            setFailures(0)
          }
          if (s === 'closed') {
            ended = true
            fails += 1
            setFailures(fails)
            timer = setTimeout(connect, cmuxBackoff(fails))
          }
        },
      )
    }
    reconnect.current = connect
    connect()
    const onOnline = () => connect()
    window.addEventListener('online', onOnline)
    return () => {
      disposed = true
      clearTimeout(timer)
      unsub?.()
      window.removeEventListener('online', onOnline)
    }
  }, [api, sessionId])

  return {
    state,
    status,
    reconnecting: status !== 'open' && failures > 0,
    reconnectNow: () => reconnect.current(),
  }
}
