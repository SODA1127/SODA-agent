import { Link } from 'react-router'
import type { Project, SprintSummary } from '../api/types'
import { cx, relativeTime } from '../lib/format'
import { ChevronRightIcon } from './icons'
import { StatusBadge, StatusDot } from './ui'

export function ProjectCard({ project, selected, to }: { project: Project; selected?: boolean; to: string }) {
  const last = project.lastSprint
  const running = last?.state === 'running'
  return (
    <Link
      to={to}
      aria-current={selected ? 'page' : undefined}
      data-testid="project-card"
      className={cx(
        'group block rounded-xl border bg-surface px-4 py-3.5 transition-colors',
        selected ? 'border-accent ring-1 ring-accent' : 'border-border hover:border-border-strong',
      )}
    >
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            {running && <StatusDot state="running" />}
            <h3 className="truncate font-semibold">{project.name}</h3>
          </div>
          <p className="mt-0.5 truncate font-mono text-[12.5px] text-faint">{project.repoPath}</p>
        </div>
        {last ? <StatusBadge state={last.state} /> : <span className="text-xs text-faint">스프린트 없음</span>}
        <ChevronRightIcon size={18} className="mt-0.5 shrink-0 text-faint lg:hidden" />
      </div>
      {last && <LastSprintLine sprint={last} />}
    </Link>
  )
}

function LastSprintLine({ sprint }: { sprint: SprintSummary }) {
  return (
    <div className="mt-3 border-t border-border pt-3">
      <p className="line-clamp-2 text-sm text-muted wrap-anywhere">{sprint.goal}</p>
      <div className="mt-1.5 flex min-w-0 items-center gap-2 text-[12.5px] text-faint">
        {sprint.branch ? (
          <span className="min-w-0 truncate font-mono">{sprint.branch}</span>
        ) : (
          <span className="font-mono">—</span>
        )}
        <span aria-hidden="true">·</span>
        <span className="shrink-0">{relativeTime(sprint.endedAt ?? sprint.startedAt)}</span>
      </div>
    </div>
  )
}
