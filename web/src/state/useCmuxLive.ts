import { useEffect, useState } from 'react'
import { useApi } from '../api/ApiContext'
import type { CmuxAsk, CmuxLiveMessage, ConnectionStatus, RemoteState } from '../api/types'
import { cmuxBackoff } from './useCmuxStream'

export interface CmuxLiveState {
  /** Open permission asks of console-created cmux sessions, oldest first. */
  asks: CmuxAsk[]
  runnerOnline?: boolean
  remote?: RemoteState
  status: ConnectionStatus
}

/** Pure fold of live frames. `asks` replaces the list (sent after every connect). */
export function applyLive(state: CmuxLiveState, msg: CmuxLiveMessage): CmuxLiveState {
  switch (msg.type) {
    case 'runner':
      return { ...state, runnerOnline: msg.online, remote: msg.remote ?? state.remote }
    case 'asks':
      return { ...state, asks: [...msg.items].sort((a, b) => a.ts.localeCompare(b.ts)) }
    case 'ask':
      return state.asks.some((a) => a.askId === msg.ask.askId) ? state : { ...state, asks: [...state.asks, msg.ask] }
    case 'ask_closed':
      return { ...state, asks: state.asks.filter((a) => a.askId !== msg.askId) }
  }
}

/** One app-wide socket (WS /api/cmux/live), reconnecting with backoff. Open asks come back on every connect. */
export function useCmuxLive(): CmuxLiveState {
  const api = useApi()
  const [state, setState] = useState<CmuxLiveState>({ asks: [], status: 'connecting' })

  useEffect(() => {
    let disposed = false
    let unsub: (() => void) | undefined
    let timer: ReturnType<typeof setTimeout> | undefined
    let fails = 0
    const connect = () => {
      clearTimeout(timer)
      unsub?.()
      let ended = false
      unsub = api.subscribeCmuxLive(
        (m) => {
          if (!disposed && !ended) setState((s) => applyLive(s, m))
        },
        (status) => {
          if (disposed || ended) return
          setState((s) => ({ ...s, status }))
          if (status === 'open') fails = 0
          if (status === 'closed') {
            ended = true
            fails += 1
            timer = setTimeout(connect, cmuxBackoff(fails))
          }
        },
      )
    }
    connect()
    const onOnline = () => connect()
    window.addEventListener('online', onOnline)
    return () => {
      disposed = true
      clearTimeout(timer)
      unsub?.()
      window.removeEventListener('online', onOnline)
    }
  }, [api])

  return state
}
