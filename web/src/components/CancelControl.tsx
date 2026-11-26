import { useEffect, useState } from 'react'
import { useCancelSprint } from '../api/queries'
import { Button } from './ui'

/** Cancel with a confirm step. The confirm resets after 6 s if left alone. */
export function CancelControl({ sprintId, compact }: { sprintId: string; compact?: boolean }) {
  const [confirming, setConfirming] = useState(false)
  const cancel = useCancelSprint()

  useEffect(() => {
    if (!confirming) return
    const t = setTimeout(() => setConfirming(false), 6000)
    return () => clearTimeout(t)
  }, [confirming])

  if (cancel.isSuccess) {
    return <p className="py-2.5 text-center text-sm text-muted">취소 요청을 보냈습니다</p>
  }

  if (!confirming) {
    return (
      <Button
        variant="secondary"
        className={compact ? 'text-fail!' : 'w-full text-fail!'}
        onClick={() => setConfirming(true)}
        data-testid="cancel-start"
      >
        스프린트 취소
      </Button>
    )
  }

  return (
    <div className="space-y-2" data-testid="cancel-confirm">
      {!compact && <p className="text-center text-sm text-muted">진행 중인 작업과 브랜치가 정리됩니다. 취소할까요?</p>}
      <div className="grid grid-cols-2 gap-2">
        <Button variant="secondary" onClick={() => setConfirming(false)} disabled={cancel.isPending}>
          계속 실행
        </Button>
        <Button variant="danger" onClick={() => cancel.mutate(sprintId)} disabled={cancel.isPending} data-testid="cancel-confirm-btn">
          {cancel.isPending ? '취소 중…' : '취소 확정'}
        </Button>
      </div>
      {cancel.isError && (
        <p role="alert" className="text-center text-sm text-fail">
          취소하지 못했습니다: {cancel.error instanceof Error ? cancel.error.message : '알 수 없는 오류'}
        </p>
      )}
    </div>
  )
}
