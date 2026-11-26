import { useEffect, useId, useState, type ReactNode } from 'react'
import { Link } from 'react-router'
import type { CmuxTask } from '../../api/types'
import { useIsDesktop } from '../../hooks/useMediaQuery'
import { cx } from '../../lib/format'
import { CheckIcon, ChevronDownIcon, ChevronRightIcon, XIcon } from '../icons'
import { subagentPath } from './subagent'

/** Finished tasks stay in the panel this long after they end. */
export const RECENT_MS = 30_000
/** A running task with no news for this long is gone (the runner drops it too). */
export const STALE_MS = 6 * 3600_000

const STATUS_LABEL: Record<CmuxTask['status'], string> = { running: '실행 중', completed: '완료', failed: '실패', stopped: '중단' }
const KIND_LABEL: Record<CmuxTask['kind'], string> = { agent: '에이전트', bash: '셸', workflow: '워크플로' }

/** Running tasks (oldest first) and tasks that finished in the last {@link RECENT_MS} (newest first). */
export function visibleTasks(items: CmuxTask[] | undefined, now: number): { running: CmuxTask[]; recent: CmuxTask[] } {
  const running: CmuxTask[] = []
  const recent: CmuxTask[] = []
  for (const t of items ?? []) {
    if (t.status === 'running') {
      const started = Date.parse(t.startedAt)
      if (Number.isNaN(started) || now - started <= STALE_MS) running.push(t)
    } else if (t.endedAt) {
      const ended = Date.parse(t.endedAt)
      if (!Number.isNaN(ended) && now - ended <= RECENT_MS) recent.push(t)
    }
  }
  recent.sort((a, b) => Date.parse(b.endedAt!) - Date.parse(a.endedAt!))
  return { running, recent }
}

/** `0:07`, `12:45`, `1:02:03`. */
export function elapsed(fromIso: string, toMs: number): string {
  const from = Date.parse(fromIso)
  const sec = Number.isNaN(from) ? 0 : Math.max(0, Math.floor((toMs - from) / 1000))
  const h = Math.floor(sec / 3600)
  const m = Math.floor((sec % 3600) / 60)
  const s = String(sec % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${s}` : `${m}:${s}`
}

function useNow(active: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!active) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [active])
  return now
}

const Spinner = ({ className }: { className?: string }) => (
  <span
    aria-hidden
    className={cx('inline-block h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-border-strong border-t-accent', className)}
  />
)

/**
 * Background subagents, shells and workflows of the session, under the chat and above the
 * composer (like the Claude Code terminal). Mobile: one line, tap to open the list.
 * Hidden when nothing runs and nothing finished in the last 30 s. A subagent row opens its chat.
 */
export function TasksPanel({ tasks, sessionId }: { tasks?: CmuxTask[]; sessionId?: string }) {
  const isDesktop = useIsDesktop()
  const [open, setOpen] = useState(false)
  const listId = useId()
  const now = useNow(!!tasks?.some((t) => t.status === 'running' || t.endedAt))
  const { running, recent } = visibleTasks(tasks, now)
  if (running.length + recent.length === 0) return null

  const expanded = isDesktop || open
  const title = running.length ? `백그라운드 작업 ${running.length}개 실행 중` : '백그라운드 작업 모두 끝남'
  const head = (
    <>
      {running.length ? <Spinner /> : <CheckIcon size={15} className="shrink-0 text-ok" />}
      <span className="shrink-0 text-[13px] font-medium text-fg">{title}</span>
      {!expanded && (
        <span className="min-w-0 flex-1 truncate text-[12.5px] text-muted" data-testid="tasks-peek">
          {(running[0] ?? recent[0]).description}
        </span>
      )}
    </>
  )

  return (
    <section aria-label="백그라운드 작업" data-testid="tasks-panel" data-open={expanded} className="border-t border-border bg-surface">
      <div className="mx-auto max-w-3xl px-4 lg:px-8">
        {isDesktop ? (
          <div className="flex min-h-10 items-center gap-2.5">{head}</div>
        ) : (
          <button
            type="button"
            aria-expanded={open}
            aria-controls={listId}
            onClick={() => setOpen((o) => !o)}
            data-testid="tasks-toggle"
            className="flex min-h-11 w-full items-center gap-2.5 text-left"
          >
            {head}
            <ChevronDownIcon size={16} className={cx('ml-auto shrink-0 text-muted transition-transform', open && 'rotate-180')} />
          </button>
        )}
        {expanded && (
          <ul id={listId} className="-mt-0.5 max-h-[40dvh] overflow-y-auto overscroll-contain pb-2" data-testid="tasks-list">
            {[...running, ...recent].map((t) => (
              <TaskRow key={t.id} task={t} now={now} sessionId={sessionId} />
            ))}
          </ul>
        )}
      </div>
    </section>
  )
}

function TaskRow({ task, now, sessionId }: { task: CmuxTask; now: number; sessionId?: string }) {
  const done = task.status !== 'running'
  const ended = task.endedAt ? Date.parse(task.endedAt) : now
  // Only a subagent has a transcript to open; shells and workflows do not.
  const to = sessionId && task.kind === 'agent' && task.agentId ? subagentPath(sessionId, task.agentId) : undefined
  const row = (children: ReactNode) =>
    to ? (
      <Link
        to={to}
        state={{ description: task.description, subagentType: task.subagentType }}
        data-testid="task-open"
        aria-label={`${task.description} 서브에이전트 대화 열기`}
        className="-mx-2 flex min-h-11 items-center gap-2.5 rounded-lg px-2 hover:bg-surface-2 lg:min-h-9"
      >
        {children}
        <ChevronRightIcon size={15} className="-mr-1 shrink-0 text-faint" />
      </Link>
    ) : (
      <div className="flex min-h-11 items-center gap-2.5 lg:min-h-9">
        {children}
        {/* the chevron column of tappable rows, so times line up */}
        {sessionId && <span aria-hidden className="-mr-1 w-[15px] shrink-0" />}
      </div>
    )
  return (
    <li className="py-0.5" data-testid="task-row" data-status={task.status} data-kind={task.kind}>
      {row(
        <>
      <span className="flex w-4 shrink-0 justify-center">
        {task.status === 'running' && <Spinner />}
        {task.status === 'completed' && <CheckIcon size={15} className="text-ok" />}
        {(task.status === 'failed' || task.status === 'stopped') && (
          <XIcon size={15} className={task.status === 'failed' ? 'text-fail' : 'text-muted'} />
        )}
        <span className="sr-only">{STATUS_LABEL[task.status]}</span>
      </span>
      <span className={cx('min-w-0 flex-1 truncate text-[13.5px]', done ? 'text-muted' : 'text-fg')} title={task.description}>
        {task.description}
      </span>
      <span className="max-w-[9rem] shrink-0 truncate rounded-md border border-border bg-surface-2 px-1.5 py-px text-[11px] text-muted">
        {task.subagentType || KIND_LABEL[task.kind]}
      </span>
      <time className="w-14 shrink-0 text-right font-mono text-[12px] text-faint tabular-nums" data-testid="task-elapsed">
        {elapsed(task.startedAt, done ? ended : now)}
      </time>
        </>,
      )}
    </li>
  )
}
