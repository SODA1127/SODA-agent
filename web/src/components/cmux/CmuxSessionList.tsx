import { Link } from 'react-router'
import type { CmuxSession } from '../../api/types'
import { useNow } from '../../hooks/useNow'
import { cx, relativeTime } from '../../lib/format'
import { OfflineIcon } from '../icons'

export function cwdName(cwd: string): string {
  const parts = cwd.split('/').filter(Boolean)
  return parts[parts.length - 1] ?? (cwd || '(알 수 없음)')
}

/** Heading of a session: the cmux workspace title, else the cwd basename. */
export function sessionTitle(s: Pick<CmuxSession, 'title' | 'cwd'>): string {
  return s.title?.trim() || cwdName(s.cwd)
}

/**
 * Tells sessions with the same title apart (several sessions can share one workspace).
 * A unique title gets no suffix. Among repeats, the only live one keeps the plain title,
 * several live ones get a short id, and ended ones get "이전 세션" plus the short id.
 */
export function titleSuffixes(sessions: CmuxSession[]): Map<string, string> {
  const groups = new Map<string, CmuxSession[]>()
  for (const s of sessions) {
    const t = sessionTitle(s)
    groups.set(t, [...(groups.get(t) ?? []), s])
  }
  const out = new Map<string, string>()
  for (const group of groups.values()) {
    if (group.length < 2) continue
    const live = group.filter((s) => s.pidExists).length
    for (const s of group) {
      const short = s.id.slice(0, 6)
      if (!s.pidExists) out.set(s.id, `이전 세션 · ${short}`)
      else if (live > 1) out.set(s.id, short)
    }
  }
  return out
}

/** Live sessions first, then newest activity first. */
export function sortSessions(sessions: CmuxSession[]): CmuxSession[] {
  return [...sessions].sort((a, b) => Number(b.pidExists) - Number(a.pidExists) || b.updated.localeCompare(a.updated))
}

type Alive = 'trust' | 'starting' | 'working' | 'idle' | 'ended'

export function aliveOf(s: CmuxSession): Alive {
  if (!s.pidExists) return 'ended'
  if (s.status === 'needs_trust') return 'trust'
  if (s.status === 'starting') return 'starting'
  return s.status === 'running' ? 'working' : 'idle'
}

const ALIVE: Record<Alive, { label: string; cls: string; dot: string }> = {
  trust: { label: '신뢰 확인 필요', cls: 'bg-warn/10 text-warn', dot: 'bg-warn' },
  starting: { label: '시작 중', cls: 'bg-run-soft text-run', dot: 'bg-run animate-soda-pulse' },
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
  const suffixes = titleSuffixes(sessions)
  return (
    <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface" data-testid="cmux-list">
      {sortSessions(sessions).map((s) => {
        const selected = s.id === selectedId
        const suffix = suffixes.get(s.id)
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
                  <span className="min-w-0 truncate text-[15px] font-semibold" data-testid="cmux-title" title={sessionTitle(s)}>
                    {sessionTitle(s)}
                  </span>
                  <AliveBadge session={s} />
                </div>
                <p className="mt-0.5 flex min-w-0 items-baseline gap-1.5 text-[11.5px] leading-snug text-faint" title={s.cwd}>
                  {suffix && (
                    <span className="shrink-0 text-[12px] font-medium text-muted" data-testid="cmux-title-suffix">
                      {suffix} ·
                    </span>
                  )}
                  <span className="min-w-0 truncate font-mono">{s.cwd}</span>
                </p>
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
