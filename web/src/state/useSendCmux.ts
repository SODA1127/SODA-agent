import { useCallback } from 'react'
import { useApi } from '../api/ApiContext'
import { errorText } from '../api/ConsoleApi'
import { pendingStore, statusOf, type PendingStore } from './pendingMessages'
import { isStepUpCancelled, useStepUp } from './StepUpContext'

export type SendOutcome = 'sent' | 'failed' | 'cancelled'

/**
 * Sends composer text to a cmux session with an optimistic bubble: "보내는 중" at once, then
 * "전달 대기"/"전달됨" from the command result, or "전송 실패" with a retry. Writes need step-up.
 */
export function useSendCmux(sessionId: string, store: PendingStore = pendingStore) {
  const api = useApi()
  const { guard } = useStepUp()

  const deliver = useCallback(
    async (localId: string, text: string): Promise<SendOutcome> => {
      try {
        const r = await guard(() => api.sendCmuxMessage(sessionId, text))
        store.update(sessionId, localId, { status: statusOf(r.state), messageId: r.messageId, error: undefined })
        return 'sent'
      } catch (e) {
        if (isStepUpCancelled(e)) return 'cancelled'
        store.update(sessionId, localId, { status: 'failed', error: errorText(e, '메시지를 보내지 못했습니다.') })
        return 'failed'
      }
    },
    [api, guard, sessionId, store],
  )

  /** A new message. On a cancelled step-up the bubble goes away again (the caller keeps the text). */
  const send = useCallback(
    async (text: string): Promise<SendOutcome> => {
      const p = store.add(sessionId, text)
      const out = await deliver(p.localId, text)
      if (out === 'cancelled') store.remove(sessionId, [p.localId])
      return out
    },
    [deliver, sessionId, store],
  )

  /** Sends a failed bubble again. A cancelled step-up leaves it failed. */
  const retry = useCallback(
    async (localId: string): Promise<SendOutcome> => {
      const p = store.get(sessionId).find((x) => x.localId === localId)
      if (!p || p.status !== 'failed') return 'cancelled'
      const error = p.error
      store.update(sessionId, localId, { status: 'sending', error: undefined })
      const out = await deliver(localId, p.text)
      if (out === 'cancelled') store.update(sessionId, localId, { status: 'failed', error })
      return out
    },
    [deliver, sessionId, store],
  )

  return { send, retry }
}
