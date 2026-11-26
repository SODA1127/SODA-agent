import { useQueryClient } from '@tanstack/react-query'
import { useState } from 'react'
import { useNavigate } from 'react-router'
import { useApi } from '../../api/ApiContext'
import { errorText } from '../../api/ConsoleApi'
import { qk } from '../../api/queries'
import type { CmuxSession } from '../../api/types'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import { ShieldIcon } from '../icons'
import { Button } from '../ui'

/**
 * A console-created session is stuck on Claude Code's "Do you trust this folder?" prompt.
 * Trust: the Mac runner checks the prompt on screen (this folder, this terminal) and answers
 * "Yes, I trust this folder". Close: closes that workspace only. Both are step-up writes.
 */
export function TrustCard({ session, back }: { session: CmuxSession; back: string }) {
  const api = useApi()
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { guard } = useStepUp()
  const [busy, setBusy] = useState<'trust' | 'close' | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = async (kind: 'trust' | 'close') => {
    setBusy(kind)
    setError(null)
    try {
      await guard(() => (kind === 'trust' ? api.trustCmuxFolder(session.id) : api.closeCmuxSession(session.id)))
      await qc.invalidateQueries({ queryKey: qk.cmuxSessions })
      if (kind === 'close') navigate(back)
    } catch (e) {
      if (!isStepUpCancelled(e)) setError(errorText(e))
    } finally {
      setBusy(null)
    }
  }

  return (
    <div className="space-y-3 rounded-xl border border-warn/40 bg-surface p-4" data-testid="trust-card" role="region" aria-label="폴더 신뢰 확인">
      <div className="flex items-start gap-2.5">
        <ShieldIcon size={20} className="mt-0.5 shrink-0 text-warn" />
        <div className="min-w-0">
          <h2 className="text-[15px] font-semibold">이 폴더를 신뢰할까요?</h2>
          <p className="mt-1 text-[13.5px] text-muted">
            Claude Code가 이 폴더를 처음 엽니다. 신뢰하면 Claude Code가 이 폴더의 파일을 읽고, 고치고, 실행할 수 있습니다. 첫 프롬프트는 신뢰한 뒤
            바로 실행됩니다.
          </p>
        </div>
      </div>
      <p className="rounded-lg border border-border bg-surface-2 px-3 py-2 font-mono text-[13px] wrap-anywhere" data-testid="trust-path">
        {session.cwd}
      </p>
      <p className="text-[12.5px] text-faint">
        Mac 실행기가 화면에서 이 폴더의 확인 창인지 다시 확인한 뒤에만 &ldquo;Yes, I trust this folder&rdquo;를 고릅니다. 신뢰하기 전에는 메시지를
        보낼 수 없습니다.
      </p>
      {error && (
        <p role="alert" className="text-sm text-fail">
          {error}
        </p>
      )}
      <div className="grid grid-cols-2 gap-2.5">
        <Button variant="secondary" className="text-fail" disabled={!!busy} onClick={() => void run('close')} data-testid="trust-close">
          {busy === 'close' ? '닫는 중…' : '세션 닫기'}
        </Button>
        <Button variant="primary" disabled={!!busy} onClick={() => void run('trust')} data-testid="trust-accept">
          {busy === 'trust' ? '확인 중…' : '이 폴더 신뢰'}
        </Button>
      </div>
    </div>
  )
}
