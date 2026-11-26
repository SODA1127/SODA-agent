import { Link } from 'react-router'
import type { CmuxSession, RepoProject } from '../api/types'
import { useNow } from '../hooks/useNow'
import { cx, relativeTime } from '../lib/format'
import { AliveBadge, sessionTitle, sortSessions } from './cmux/CmuxSessionList'
import { BranchIcon, ChevronRightIcon, PlusIcon } from './icons'

/** Sessions that belong to a project: listed by the runner, or with a cwd inside it. */
export function projectSessions(project: RepoProject, sessions: CmuxSession[]): CmuxSession[] {
  const ids = new Set(project.sessions)
  return sortSessions(sessions.filter((s) => ids.has(s.id) || s.cwd === project.path || s.cwd.startsWith(project.path + '/')))
}

export function RepoMeta({ project, className }: { project: RepoProject; className?: string }) {
  const now = useNow(60_000)
  return (
    <div className={cx('flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 text-[12.5px] text-muted', className)}>
      {project.branch && (
        <span className="inline-flex min-w-0 items-center gap-1 font-mono">
          <BranchIcon size={13} className="shrink-0" />
          <span className="truncate">{project.branch}</span>
        </span>
      )}
      {project.dirty && (
        <span className="inline-flex items-center gap-1 text-warn" data-testid="dirty">
          <span aria-hidden="true" className="h-1.5 w-1.5 rounded-full bg-warn" />
          변경 있음
        </span>
      )}
      <span className="text-faint">{project.lastCommitAt ? `커밋 ${relativeTime(project.lastCommitAt, now)}` : '커밋 없음'}</span>
    </div>
  )
}

/** A git project on the Mac with its live cmux sessions and a "세션 시작" action. */
export function RepoProjectCard({
  project,
  sessions,
  selected,
  to,
}: {
  project: RepoProject
  sessions: CmuxSession[]
  selected?: boolean
  to: string
}) {
  const live = sessions.filter((s) => s.pidExists)
  return (
    <div
      data-testid="project-card"
      className={cx(
        'overflow-hidden rounded-xl border bg-surface transition-colors',
        selected ? 'border-accent ring-1 ring-accent' : 'border-border hover:border-border-strong',
      )}
    >
      <Link to={to} aria-current={selected ? 'page' : undefined} className="block px-4 py-3.5" data-testid="project-link">
        <div className="flex items-start gap-3">
          <div className="min-w-0 flex-1">
            <h3 className="truncate font-semibold">{project.name}</h3>
            <p className="mt-0.5 truncate font-mono text-[12px] text-faint" title={project.path}>
              {project.path}
            </p>
            <RepoMeta project={project} className="mt-1.5" />
          </div>
          {live.length > 0 && (
            <span className="inline-flex h-6 shrink-0 items-center rounded-md bg-ok-soft px-2 text-xs font-medium text-ok">
              세션 {live.length}
            </span>
          )}
          <ChevronRightIcon size={18} className="mt-0.5 shrink-0 text-faint lg:hidden" />
        </div>
      </Link>
      {live.length > 0 && (
        <ul className="border-t border-border" data-testid="project-sessions">
          {live.slice(0, 3).map((s) => (
            <li key={s.id}>
              <Link to={`/cmux/${s.id}`} className="flex min-h-11 items-center gap-2 px-4 text-[13.5px] hover:bg-surface-2">
                <span className="min-w-0 flex-1 truncate">{sessionTitle(s)}</span>
                <AliveBadge session={s} />
              </Link>
            </li>
          ))}
        </ul>
      )}
      <div className="flex justify-end border-t border-border px-1.5">
        <Link
          to={`/cmux/new?project=${encodeURIComponent(project.path)}`}
          data-testid="start-session"
          className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-sm font-medium text-accent hover:bg-accent-soft"
        >
          <PlusIcon size={16} />
          세션 시작
        </Link>
      </div>
    </div>
  )
}
