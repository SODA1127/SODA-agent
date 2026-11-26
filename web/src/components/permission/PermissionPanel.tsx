import { Link } from 'react-router'
import { useProjects, useSprint } from '../../api/queries'
import { PERMISSION_TIMEOUT_MS, type Decision } from '../../api/types'
import { useNow } from '../../hooks/useNow'
import { countdown, cx } from '../../lib/format'
import { ShieldIcon, TerminalIcon } from '../icons'
import { Button } from '../ui'
import type { QueueAsk } from './PermissionContext'

export function remainingSeconds(ask: { ts: string }, now: number): number {
  return Math.max(0, (Date.parse(ask.ts) + PERMISSION_TIMEOUT_MS - now) / 1000)
}

export function Countdown({ ask }: { ask: { ts: string } }) {
  const now = useNow(1000)
  const left = remainingSeconds(ask, now)
  const pct = (left / (PERMISSION_TIMEOUT_MS / 1000)) * 100
  const low = left <= 20
  return (
    <div className="flex items-center gap-2.5" data-testid="countdown">
      <div className="h-1 flex-1 overflow-hidden rounded-full bg-border">
        <div
          className={cx('h-full rounded-full transition-[width] duration-1000 ease-linear', low ? 'bg-warn' : 'bg-accent')}
          style={{ width: `${pct}%` }}
        />
      </div>
      <span
        className={cx('font-mono text-[13px] tabular-nums', low ? 'text-warn' : 'text-muted')}
        aria-label={`남은 시간 ${Math.ceil(left)}초`}
      >
        {left > 0 ? countdown(left) : '시간 초과'}
      </span>
    </div>
  )
}

/** Body shared by the mobile sheet and the desktop card. */
export function PermissionPanel({
  ask,
  position,
  total,
  busy,
  error,
  onDecide,
  showShortcuts,
  showSprintLink,
  large,
}: {
  ask: QueueAsk
  position: number
  total: number
  busy: boolean
  error?: string | null
  onDecide: (decision: Decision) => void
  showShortcuts?: boolean
  showSprintLink?: boolean
  large?: boolean
}) {
  const sprint = useSprint(ask.kind === 'sprint' ? ask.sprintId : undefined)
  const projects = useProjects()
  const project = projects.data?.find((p) => p.id === sprint.data?.projectId)
  const now = useNow(1000)
  const expired = remainingSeconds(ask, now) <= 0

  return (
    <div className="space-y-3" data-testid="permission-panel">
      <div className="flex items-center gap-2">
        <ShieldIcon size={18} className="shrink-0 text-accent" />
        <h2 className="flex-1 text-[15px] font-semibold">권한 승인 요청</h2>
        {ask.kind === 'cmux' && (
          <span className="inline-flex h-6 items-center gap-1 rounded-md bg-surface-2 px-2 font-mono text-[11.5px] text-muted">
            <TerminalIcon size={13} />
            cmux
          </span>
        )}
        {total > 1 && (
          <span className="rounded-md bg-surface-2 px-2 py-0.5 font-mono text-xs text-muted" data-testid="queue-position">
            {position} / {total}
          </span>
        )}
      </div>

      {ask.kind === 'cmux' && <CmuxAskSource ask={ask} link={!!showSprintLink} />}

      {ask.kind === 'sprint' && sprint.data && (
        <p className="text-[13px] text-muted">
          {project && <span className="font-medium text-fg">{project.name}</span>}
          {project && ' · '}
          {showSprintLink ? (
            <Link to={`/sprints/${ask.sprintId}`} className="underline decoration-border-strong underline-offset-2 hover:text-fg">
              {sprint.data.goal}
            </Link>
          ) : (
            <span className="wrap-anywhere">{sprint.data.goal}</span>
          )}
        </p>
      )}

      <div className="rounded-lg border border-border bg-surface-2 px-3 py-2.5">
        <p className="font-mono text-xs text-faint">{ask.tool}</p>
        {ask.kind === 'cmux' ? (
          // The full input, not a preview: the user approves exactly what will run.
          <pre
            data-testid="ask-input"
            className="mt-1 max-h-[40dvh] overflow-auto font-mono text-[13px] leading-relaxed whitespace-pre-wrap wrap-anywhere"
          >
            {ask.input}
          </pre>
        ) : (
          <p className="mt-0.5 font-mono text-[13.5px] wrap-anywhere">{ask.argsPreview}</p>
        )}
      </div>
      <p className="text-sm text-muted">{ask.reason}</p>

      <Countdown ask={ask} />

      {error && (
        <p role="alert" className="text-sm text-fail">
          {error}
        </p>
      )}

      <div className="grid grid-cols-2 gap-2.5">
        <Button
          variant="secondary"
          className={cx(large && 'min-h-14 text-base')}
          disabled={busy || expired}
          onClick={() => onDecide('deny')}
        >
          거부
          {showShortcuts && <Kbd>D</Kbd>}
        </Button>
        <Button
          variant="primary"
          className={cx(large && 'min-h-14 text-base')}
          disabled={busy || expired}
          onClick={() => onDecide('allow')}
        >
          승인
          {showShortcuts && <Kbd inverted>A</Kbd>}
        </Button>
      </div>
    </div>
  )
}

function CmuxAskSource({ ask, link }: { ask: Extract<QueueAsk, { kind: 'cmux' }>; link: boolean }) {
  const title = ask.title || ask.cwd.split('/').filter(Boolean).pop() || ask.sessionId.slice(0, 8)
  return (
    <div className="min-w-0 text-[13px]" data-testid="ask-source">
      <p className="line-clamp-2 font-medium wrap-anywhere">
        {link ? (
          <Link to={`/cmux/${ask.sessionId}`} className="underline decoration-border-strong underline-offset-2 hover:decoration-fg">
            {title}
          </Link>
        ) : (
          title
        )}
      </p>
      <p className="mt-0.5 truncate font-mono text-[12px] text-faint" title={ask.cwd}>
        {ask.cwd}
      </p>
    </div>
  )
}

function Kbd({ children, inverted }: { children: string; inverted?: boolean }) {
  return (
    <kbd
      className={cx(
        'rounded border px-1.5 font-mono text-[11px] leading-5',
        inverted ? 'border-accent-fg/40 text-accent-fg/85' : 'border-border-strong text-faint',
      )}
    >
      {children}
    </kbd>
  )
}
