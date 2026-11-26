import type { ComponentType } from 'react'
import { Link } from 'react-router'
import type { CmuxWorkspace } from '../../api/types'
import { useNow } from '../../hooks/useNow'
import { cx, relativeTime } from '../../lib/format'
import { BellIcon, CheckCircleIcon, HourglassIcon, PauseCircleIcon, ZapIcon } from '../icons'

type IconC = ComponentType<{ size?: number; className?: string; style?: React.CSSProperties }>

/** cmux sends SF Symbol names; these are the ones its Claude Code integration uses. */
export function statusIcon(icon?: string): IconC | null {
  if (!icon) return null
  if (icon.startsWith('bolt')) return ZapIcon
  if (icon.startsWith('pause')) return PauseCircleIcon
  if (icon.startsWith('checkmark')) return CheckCircleIcon
  if (icon.startsWith('hourglass')) return HourglassIcon
  if (icon.startsWith('bell')) return BellIcon
  return null
}

const WORK_COLOR: Record<string, string> = {
  running: '#4C8DFF',
  waiting: '#8E8E93',
  idle: '#8E8E93',
  done: '#34C759',
  needs_trust: '#FF9F0A',
}

/** Status colour: what cmux sent, else one that fits the work state. */
export function statusColor(s: CmuxWorkspace['statuses'][number]): string | undefined {
  return s.color ?? (s.work ? WORK_COLOR[s.work] : undefined)
}

export function workspaceLink(w: CmuxWorkspace): string {
  return w.primarySessionId ? `/cmux/${w.primarySessionId}` : `/cmux/w/${w.id}`
}

/** One card per cmux workspace, in sidebar order: title, status lines, latest notification, unread, short cwd. */
export function WorkspaceList({
  workspaces,
  currentSessionId,
  currentWorkspaceId,
}: {
  workspaces: CmuxWorkspace[]
  currentSessionId?: string
  currentWorkspaceId?: string
}) {
  const now = useNow(30_000)
  const anyOpen = !!(currentSessionId || currentWorkspaceId)
  return (
    <ul className="space-y-1.5" data-testid="cmux-workspaces">
      {workspaces.map((w) => {
        const open = w.id === currentWorkspaceId || (!!currentSessionId && w.sessions.some((s) => s.id === currentSessionId))
        // Like the cmux sidebar: the open workspace is highlighted; with none open, cmux's selected one.
        const highlighted = open || (!anyOpen && w.selected)
        const n = w.latestNotification
        return (
          <li key={w.id}>
            <Link
              to={workspaceLink(w)}
              aria-current={open ? 'page' : undefined}
              data-testid="cmux-workspace"
              data-selected={highlighted || undefined}
              className={cx(
                'block rounded-xl border px-3.5 py-2.5 transition-colors',
                highlighted ? 'border-accent/50 bg-accent-soft' : 'border-transparent bg-surface hover:border-border',
              )}
            >
              <div className="flex min-w-0 items-center gap-2">
                <h3 className="min-w-0 flex-1 truncate text-[15px] font-semibold" data-testid="workspace-title" title={w.title}>
                  {w.title || w.cwd || '(제목 없음)'}
                </h3>
                {w.unread > 0 && (
                  <span
                    className="inline-flex h-5 min-w-5 shrink-0 items-center justify-center rounded-full bg-[#0A84FF] px-1.5 text-[11.5px] font-semibold text-white"
                    aria-label={`읽지 않은 알림 ${w.unread}개`}
                    data-testid="workspace-unread"
                  >
                    {w.unread}
                  </span>
                )}
              </div>
              {w.statuses.length > 0 && (
                <ul className="mt-1 space-y-0.5" data-testid="workspace-statuses">
                  {w.statuses.map((s) => {
                    const Icon = statusIcon(s.icon)
                    const color = statusColor(s)
                    return (
                      <li key={s.key} className="flex min-w-0 items-center gap-1.5 text-[13px] text-muted">
                        {Icon ? (
                          <Icon size={13} className="shrink-0" style={color ? { color } : undefined} />
                        ) : (
                          <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-faint" style={color ? { background: color } : undefined} />
                        )}
                        <span className="min-w-0 truncate">{s.text}</span>
                      </li>
                    )
                  })}
                </ul>
              )}
              {n && (
                <p className="mt-1 line-clamp-3 text-[13px] leading-snug text-faint wrap-anywhere" data-testid="workspace-notification">
                  {n.body || n.title}
                </p>
              )}
              <div className="mt-1 flex min-w-0 items-center gap-2 text-[11.5px] text-faint">
                <span className="min-w-0 truncate font-mono" title={w.cwd}>
                  {w.cwd}
                </span>
                {n?.at && <span className="ml-auto shrink-0 tabular-nums">{relativeTime(n.at, now)}</span>}
              </div>
            </Link>
          </li>
        )
      })}
    </ul>
  )
}
