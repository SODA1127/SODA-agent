import { Link } from 'react-router'
import type { CmuxSession } from '../../api/types'
import { useNow } from '../../hooks/useNow'
import { cx, relativeTime } from '../../lib/format'
import { OfflineIcon } from '../icons'

export function cwdName(cwd: string): string {
  const parts = cwd.split('/').filter(Boolean)
  return parts[parts.length - 1] ?? (cwd || '(알 수 없음)')
}

type Alive = 'working' | 'idle' | 'ended'

export function aliveOf(s: CmuxSession): Alive {
  if (!s.pidExists) return 'ended'
  return s.status === 'running' ? 'working' : 'idle'
}

const ALIVE: Record<Alive, { label: string; cls: string; dot: string }> = {
  working: { label: '작업 중', cls: 'bg-run-soft text-run', dot: 'bg-run animate-soda-pulse' },
  idle: { label: '살아 있음', cls: 'bg-ok-soft text-ok', dot: 'bg-ok' },
  ended: { label: '종료됨', cls: 'bg-cancel-soft text-cancel', dot: 'bg-cancel' },
}

export function AliveBadge({ session, className }: { session: CmuxSession; className?: string }) {
  const a = ALIVE[aliveOf(session)]
  return (
    <span
      data-testid="alive-badge"
      data-alive={aliveOf(session)}
      className={cx('inline-flex h-5 shrink-0 items-center gap-1.5 rounded-md px-1.5 text-[11.5px] font-medium', a.cls, className)}
    >
      <span aria-hidden="true" className={cx('h-1.5 w-1.5 rounded-full', a.dot)} />
      {a.label}
    </span>
  )
}

export function RunnerOfflineBanner({ lastSeen, className }: { lastSeen: string | null | undefined; className?: string }) {
  const now = useNow(30_000)
  return (
    <div
      role="status"
      data-testid="runner-offline"
      className={cx('flex items-start gap-2.5 rounded-lg border border-warn/35 bg-warn/10 px-3 py-2.5 text-[13.5px] text-warn', className)}
    >
      <OfflineIcon size={18} className="mt-px shrink-0" />
      <p className="min-w-0">
        <span className="font-medium">Mac 실행기가 오프라인입니다.</span>{' '}
        <span className="text-fg/75">
          {lastSeen ? `마지막 연결 ${relativeTime(lastSeen, now)}. ` : ''}목록과 대화는 마지막으로 받은 내용입니다.
        </span>
      </p>
    </div>
  )
}

export function CmuxSessionList({ sessions, selectedId }: { sessions: CmuxSession[]; selectedId?: string }) {
  const now = useNow(30_000)
  return (
    <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface" data-testid="cmux-list">
      {sessions.map((s) => {
        const selected = s.id === selectedId
        return (
          <li key={s.id}>
            <Link
              to={`/cmux/${s.id}`}
              aria-current={selected ? 'page' : undefined}
              data-testid="cmux-row"
              className={cx(
                'flex min-h-16 items-start gap-3 px-4 py-3 transition-colors',
                selected ? 'bg-accent-soft' : 'hover:bg-surface-2',
              )}
            >
              <div className="min-w-0 flex-1">
                <div className="flex min-w-0 items-center gap-2">
                  <span className="truncate text-[15px] font-semibold">{cwdName(s.cwd)}</span>
                  <AliveBadge session={s} />
                </div>
                <p className="mt-0.5 font-mono text-[11.5px] leading-snug text-faint wrap-anywhere">{s.cwd}</p>
              </div>
              <time dateTime={s.updated} className="shrink-0 pt-0.5 text-xs text-muted tabular-nums" title={s.updated}>
                {s.updated ? relativeTime(s.updated, now) : '—'}
              </time>
            </Link>
          </li>
        )
      })}
    </ul>
  )
}
