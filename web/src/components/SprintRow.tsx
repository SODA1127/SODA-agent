import { Link } from 'react-router'
import type { SprintSummary } from '../api/types'
import { cx, relativeTime } from '../lib/format'
import { ShieldIcon } from './icons'
import { StatusBadge } from './ui'

export function SprintRow({
  sprint,
  to,
  selected,
  projectName,
  waiting,
}: {
  sprint: SprintSummary
  to: string
  selected?: boolean
  projectName?: string
  waiting?: boolean
}) {
  return (
    <Link
      to={to}
      aria-current={selected ? 'page' : undefined}
      data-testid="sprint-row"
      className={cx(
        'block rounded-xl border px-4 py-3 transition-colors',
        selected ? 'border-accent bg-accent-soft' : 'border-border bg-surface hover:border-border-strong',
      )}
    >
      <div className="flex items-start gap-3">
        <p className="line-clamp-2 min-w-0 flex-1 text-[15px] leading-snug font-medium wrap-anywhere">{sprint.goal}</p>
        <StatusBadge state={sprint.state} />
      </div>
      <div className="mt-2 flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1 text-[12.5px] text-faint">
        {projectName && <span className="text-muted">{projectName}</span>}
        {projectName && <span aria-hidden="true">·</span>}
        <span className="font-mono">{sprint.id}</span>
        <span aria-hidden="true">·</span>
        <span className="font-mono">{sprint.skill}</span>
        {sprint.attempts > 1 && (
          <>
            <span aria-hidden="true">·</span>
            <span>시도 {sprint.attempts}</span>
          </>
        )}
        <span aria-hidden="true">·</span>
        <span>{relativeTime(sprint.endedAt ?? sprint.startedAt)}</span>
        {waiting && (
          <span className="ml-auto inline-flex items-center gap-1 font-medium text-accent">
            <ShieldIcon size={14} />
            승인 대기
          </span>
        )}
      </div>
    </Link>
  )
}
