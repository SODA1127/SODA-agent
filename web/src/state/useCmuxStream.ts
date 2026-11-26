import { useCallback, useEffect, useReducer, useRef, useState } from 'react'
import { useApi } from '../api/ApiContext'
import type { ConsoleApi } from '../api/ConsoleApi'
import type { ConnectionStatus } from '../api/types'
import { applyCmux, historyBefore, initialCmuxState, type CmuxChatState } from './cmuxReducer'
import { startSeq } from './pendingMessages'

export const cmuxBackoff = (failures: number) => Math.min(1000 * 2 ** Math.max(failures - 1, 0), 15_000)

export interface CmuxStream {
  state: CmuxChatState
  status: ConnectionStatus
  /** The stream dropped after it had been open (or never opened): show the reconnect banner. */
  reconnecting: boolean
  reconnectNow: () => void
  /** Asks for the page of lines before the oldest one loaded. False when nothing was asked. */
  loadOlder: () => boolean
}

export const HISTORY_PAGE_LINES = 200
/** A page that never fully arrives (the hub slept, the runner left) is given up after this. */
export const HISTORY_TIMEOUT_MS = 15_000
const CACHED_SESSIONS = 6

/**
 * Chats seen in this tab, per API: leaving a chat and coming back keeps the history loaded so far
 * (the stream then resumes from its last seq). A reload starts with the tail again.
 */
const cache = new WeakMap<ConsoleApi, Map<string, CmuxChatState>>()

function cached(api: ConsoleApi, sessionId: string): CmuxChatState | undefined {
  const s = cache.get(api)?.get(sessionId)
  return s && { ...s, historyLoading: false }
}

function remember(api: ConsoleApi, sessionId: string, state: CmuxChatState): void {
  let m = cache.get(api)
  if (!m) cache.set(api, (m = new Map()))
  m.delete(sessionId)
  m.set(sessionId, state)
  while (m.size > CACHED_SESSIONS) m.delete(m.keys().next().value!)
}

/** Follows one cmux session. Reconnects with `since=lastSeq` and backoff when the socket drops. */
export function useCmuxStream(sessionId: string): CmuxStream {
  const api = useApi()
  const [state, dispatch] = useReducer(applyCmux, undefined, () => cached(api, sessionId) ?? initialCmuxState())
  const [status, setStatus] = useState<ConnectionStatus>('connecting')
  const [failures, setFailures] = useState(0)
  // A message sent earlier may still wait for its transcript line: start the stream before it
  // (not just the last 200 lines), so the line is there even after a reload.
  const [start] = useState(() => startSeq(sessionId))
  const lastSeq = useRef(start)
  const reconnect = useRef<() => void>(() => {})
  lastSeq.current = state.lastSeq > 0 ? state.lastSeq : start
  const latest = useRef(state)
  latest.current = state
  const historyTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)

  useEffect(() => {
    if (state.items.length || state.lastSeq) remember(api, sessionId, state)
    if (!state.historyLoading) clearTimeout(historyTimer.current)
  }, [api, sessionId, state])

  useEffect(() => () => clearTimeout(historyTimer.current), [])

  const loadOlder = useCallback((): boolean => {
    const s = latest.current
    if (s.historyLoading || s.hasMore === false) return false
    const before = historyBefore(s)
    if (before <= 1) return false
    const clientReqId = `h${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`
    if (!api.requestCmuxHistory(sessionId, before, HISTORY_PAGE_LINES, clientReqId)) return false
    dispatch({ type: 'history_request', clientReqId })
    // No final frame in time (a lost reply): stop the spinner and offer a retry. Never spin forever.
    clearTimeout(historyTimer.current)
    historyTimer.current = setTimeout(() => dispatch({ type: 'history_failed', error: 'timeout', clientReqId }), HISTORY_TIMEOUT_MS)
    return true
  }, [api, sessionId])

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
            dispatch({ type: 'history_reset' }) // a page asked on an old socket will not come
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
    loadOlder,
  }
}
