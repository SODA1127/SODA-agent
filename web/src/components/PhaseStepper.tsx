import { PHASES, type Phase, type SprintState } from '../api/types'
import { cx, PHASE_LABEL } from '../lib/format'

export function PhaseStepper({
  phase,
  attempt,
  state,
}: {
  phase: Phase | null
  attempt: number
  state: SprintState
}) {
  const current = phase ? PHASES.indexOf(phase) : -1
  return (
    <div className="flex items-center gap-3" data-testid="phase-stepper">
      <ol className="flex min-w-0 flex-1 items-center gap-1" aria-label="진행 단계">
        {PHASES.map((p, i) => {
          const finished = state === 'done' || i < current
          const active = state === 'running' && i === current
          const broken = (state === 'failed' || state === 'cancelled') && i === current
          return (
            <li
              key={p}
              aria-current={active ? 'step' : undefined}
              className="flex min-w-0 flex-1 flex-col gap-1.5"
              data-status={active ? 'active' : finished ? 'finished' : broken ? 'stopped' : 'idle'}
            >
              <span
                className={cx(
                  'h-1 rounded-full',
                  finished && 'bg-ok',
                  active && 'bg-run',
                  broken && (state === 'failed' ? 'bg-fail' : 'bg-cancel'),
                  !finished && !active && !broken && 'bg-border',
                )}
              />
              <span
                className={cx(
                  'truncate text-xs',
                  active ? 'font-semibold text-fg' : finished ? 'text-muted' : 'text-faint',
                )}
              >
                {PHASE_LABEL[p]}
              </span>
            </li>
          )
        })}
      </ol>
      {attempt > 0 && (
        <span className="shrink-0 rounded-md border border-border px-2 py-0.5 font-mono text-xs text-muted">
          시도 {attempt}
        </span>
      )}
    </div>
  )
}
