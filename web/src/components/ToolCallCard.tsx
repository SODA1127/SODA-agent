import { useEffect, useId, useRef, useState } from 'react'
import { cx } from '../lib/format'
import type { ToolCallView } from '../state/sprintReducer'
import { CheckIcon, ChevronDownIcon, XIcon } from './icons'

const STATUS_LABEL = { in_progress: '실행 중', completed: '완료', failed: '실패' } as const

export function ToolCallCard({ call, defaultOpen }: { call: ToolCallView; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen ?? call.status === 'failed')
  const touched = useRef(false)
  const bodyId = useId()
  // Show failure output as soon as a call fails, unless the user already toggled it.
  useEffect(() => {
    if (call.status === 'failed' && !touched.current) setOpen(true)
  }, [call.status])
  const hasOutput = !!call.output
  return (
    <div
      data-testid="tool-call"
      data-status={call.status}
      className={cx(
        'overflow-hidden rounded-lg border bg-surface',
        call.status === 'failed' ? 'border-fail/40' : 'border-border',
      )}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={bodyId}
        onClick={() => {
          touched.current = true
          setOpen((v) => !v)
        }}
        className="flex min-h-11 w-full items-center gap-2.5 px-3 py-2 text-left hover:bg-surface-2"
      >
        <ToolStatusIcon status={call.status} />
        <span className="shrink-0 font-mono text-[13px] font-semibold">{call.tool}</span>
        <span
          className={cx(
            'min-w-0 flex-1 font-mono text-[12.5px] text-muted',
            open ? 'wrap-anywhere whitespace-pre-wrap' : 'truncate',
          )}
        >
          {call.argsPreview}
        </span>
        <span className="sr-only">{STATUS_LABEL[call.status]}</span>
        <ChevronDownIcon size={16} className={cx('shrink-0 text-faint transition-transform', open && 'rotate-180')} />
      </button>
      {open && (
        <div id={bodyId} className="border-t border-border bg-surface-2 px-3 py-2.5">
          {hasOutput ? (
            <pre className="max-h-72 overflow-y-auto font-mono text-[12.5px] leading-relaxed whitespace-pre-wrap text-fg wrap-anywhere">
              {call.output}
            </pre>
          ) : (
            <p className="font-mono text-[12.5px] text-faint">
              {call.status === 'in_progress' ? '실행 중…' : '(출력 없음)'}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

function ToolStatusIcon({ status }: { status: ToolCallView['status'] }) {
  if (status === 'in_progress') {
    return (
      <span
        aria-hidden="true"
        className="h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-border-strong border-t-run"
      />
    )
  }
  if (status === 'completed') return <CheckIcon size={16} className="shrink-0 text-ok" />
  return <XIcon size={16} className="shrink-0 text-fail" />
}
