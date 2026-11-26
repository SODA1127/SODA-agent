import type { ReactNode } from 'react'
import { Link, useParams } from 'react-router'
import { useProjects, useSprint } from '../api/queries'
import type { DiffStat, SprintContract, SprintDetail } from '../api/types'
import { CancelControl } from '../components/CancelControl'
import { EventStream } from '../components/EventStream'
import { ExpandIcon, ChevronRightIcon } from '../components/icons'
import { PermissionCard } from '../components/permission/PermissionSheet'
import { PhaseStepper } from '../components/PhaseStepper'
import { SensorList } from '../components/SensorList'
import { EmptyState, ScreenHeader, Spinner, StatusBadge } from '../components/ui'
import { useIsDesktop } from '../hooks/useMediaQuery'
import { useNow } from '../hooks/useNow'
import { cx, duration, PHASE_LABEL } from '../lib/format'
import { useSprintStream } from '../state/HubContext'
import { latestSensors, type RoundView, type SprintViewState } from '../state/sprintReducer'

/** `/sprints/:sprintId` — live session. */
export function SessionScreen() {
  const { sprintId = '' } = useParams()
  return <SessionView key={sprintId} sprintId={sprintId} />
}

export function SessionView({ sprintId, embedded }: { sprintId: string; embedded?: boolean }) {
  const isDesktop = useIsDesktop()
  const sprint = useSprint(sprintId)
  const { state } = useSprintStream(sprintId)
  const projects = useProjects()
  const project = projects.data?.find((p) => p.id === sprint.data?.projectId)

  if (sprint.isLoading) return <Spinner />
  if (sprint.isError || !sprint.data) {
    return (
      <div className="p-4">
        <EmptyState title="세션을 찾을 수 없습니다">
          <Link to="/sessions" className="text-accent underline underline-offset-2">
            세션 목록으로
          </Link>
        </EmptyState>
      </div>
    )
  }
  const detail = sprint.data
  // The stream is the freshest source for state; the query catches up on invalidate.
  const liveState = state.lastSeq > 0 ? state.state : detail.state
  const running = liveState === 'running'

  if (embedded) {
    return (
      <div className="px-6 pb-10" data-testid="session-embedded">
        <SessionHeading detail={detail} projectName={project?.name} state={liveState} embedded />
        <div className="sticky top-0 z-10 -mx-6 border-b border-border bg-bg/95 px-6 py-3 backdrop-blur">
          <PhaseStepper phase={state.phase} attempt={state.attempt} state={liveState} />
        </div>
        <div className="pt-3">
          <EventStream state={state} />
        </div>
      </div>
    )
  }

  if (isDesktop) {
    return (
      <div className="grid min-h-[calc(100dvh-var(--banner-h,0px))] grid-cols-[minmax(0,1fr)_320px]" data-testid="session-desktop">
        <div className="min-w-0 px-8 pb-16">
          <SessionHeading detail={detail} projectName={project?.name} state={liveState} />
          <div className="sticky top-[var(--banner-h,0px)] z-10 -mx-8 space-y-3 border-b border-border bg-bg/95 px-8 py-3 backdrop-blur">
            <PhaseStepper phase={state.phase} attempt={state.attempt} state={liveState} />
            <PermissionCard sprintId={sprintId} />
          </div>
          <div className="pt-3">
            <EventStream state={state} />
          </div>
        </div>
        <aside
          className="sticky top-[var(--banner-h,0px)] h-[calc(100dvh-var(--banner-h,0px))] space-y-5 overflow-y-auto border-l border-border bg-surface px-5 py-5"
          aria-label="세션 정보"
        >
          {running ? (
            <CancelControl sprintId={sprintId} />
          ) : (
            liveState === 'done' && <ResultLink sprintId={sprintId} />
          )}
          <SidePanel detail={detail} state={state} />
        </aside>
      </div>
    )
  }

  return (
    <div data-testid="session-mobile">
      <ScreenHeader
        title={detail.goal}
        subtitle={
          <>
            {project?.name ?? detail.projectId} · <span className="font-mono">{detail.id}</span>
          </>
        }
        back={`/projects/${detail.projectId}`}
        right={<StatusBadge state={liveState} />}
      />
      <div className="space-y-3 px-4 pt-3 pb-[calc(104px+env(safe-area-inset-bottom))]">
        <PhaseStepper phase={state.phase} attempt={state.attempt} state={liveState} />
        <details className="group rounded-lg border border-border bg-surface">
          <summary className="flex min-h-11 cursor-pointer list-none items-center gap-2 px-3 text-sm font-medium">
            <ChevronRightIcon size={16} className="text-faint transition-transform group-open:rotate-90" />
            계약 · 라운드
            <span className="ml-auto font-mono text-xs text-faint">{detail.skill}</span>
          </summary>
          <div className="space-y-4 border-t border-border px-3 py-3">
            {detail.contract && <ContractView contract={detail.contract} />}
            <Rounds rounds={state.rounds} />
          </div>
        </details>
        <EventStream state={state} />
      </div>
      <div className="pb-safe fixed inset-x-0 bottom-0 z-30 border-t border-border bg-surface/95 px-4 pt-3 backdrop-blur">
        <div className="pb-3">
          {running ? (
            <CancelControl sprintId={sprintId} />
          ) : liveState === 'done' ? (
            <ResultLink sprintId={sprintId} />
          ) : (
            <Link
              to={`/sprints/${sprintId}/result`}
              className="flex min-h-11 items-center justify-center rounded-lg border border-border-strong text-[15px] font-medium"
            >
              요약 보기
            </Link>
          )}
        </div>
      </div>
    </div>
  )
}

function ResultLink({ sprintId }: { sprintId: string }) {
  return (
    <Link
      to={`/sprints/${sprintId}/result`}
      className="flex min-h-11 w-full items-center justify-center gap-1.5 rounded-lg bg-accent px-4 text-[15px] font-medium text-accent-fg hover:opacity-90"
    >
      결과 보기
      <ChevronRightIcon size={18} />
    </Link>
  )
}

function SessionHeading({
  detail,
  projectName,
  state,
  embedded,
}: {
  detail: SprintDetail
  projectName?: string
  state: SprintDetail['state']
  embedded?: boolean
}) {
  const now = useNow(1000, state === 'running')
  return (
    <div className="pt-6 pb-4">
      <div className="flex items-start gap-3">
        <h1 className="min-w-0 flex-1 text-xl leading-snug font-semibold wrap-anywhere">{detail.goal}</h1>
        <StatusBadge state={state} className="mt-1" />
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[13px] text-muted">
        <Link to={`/projects/${detail.projectId}`} className="font-medium text-fg hover:underline">
          {projectName ?? detail.projectId}
        </Link>
        <span aria-hidden="true">·</span>
        <span className="font-mono">{detail.id}</span>
        <span aria-hidden="true">·</span>
        <span className="font-mono">{detail.skill}</span>
        <span aria-hidden="true">·</span>
        <span>{duration(detail.startedAt, detail.endedAt, now)}</span>
        {embedded && (
          <span className="ml-auto flex items-center gap-1">
            <Link
              to={`/sprints/${detail.id}`}
              className="inline-flex h-9 items-center gap-1.5 rounded-md px-2.5 text-[13px] font-medium text-accent hover:bg-accent-soft"
            >
              <ExpandIcon size={15} />
              전체 화면
            </Link>
            {state === 'done' && (
              <Link
                to={`/sprints/${detail.id}/result`}
                className="inline-flex h-9 items-center rounded-md px-2.5 text-[13px] font-medium text-accent hover:bg-accent-soft"
              >
                결과
              </Link>
            )}
          </span>
        )}
      </div>
    </div>
  )
}

function SidePanel({ detail, state }: { detail: SprintDetail; state: SprintViewState }) {
  const sensors = latestSensors(state)
  return (
    <>
      {detail.contract && (
        <PanelSection title="계약">
          <ContractView contract={detail.contract} />
        </PanelSection>
      )}
      <PanelSection title="라운드">
        <Rounds rounds={state.rounds} />
        {state.handoffs > 0 && <p className="mt-2 font-mono text-xs text-muted">handoff {state.handoffs}회</p>}
      </PanelSection>
      {sensors.length > 0 && <SensorList sensors={sensors} title="최근 센서" />}
      <PanelSection title="diff stat">
        {detail.result ? (
          <DiffStatLine stat={detail.result.diffStat} />
        ) : (
          <p className="text-sm text-faint">평가가 끝나면 표시됩니다</p>
        )}
        {detail.branch && <p className="mt-1.5 font-mono text-xs break-all text-muted">{detail.branch}</p>}
      </PanelSection>
    </>
  )
}

function PanelSection({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section>
      <h2 className="mb-2 text-xs font-semibold tracking-wide text-faint uppercase">{title}</h2>
      {children}
    </section>
  )
}

export function DiffStatLine({ stat }: { stat: DiffStat }) {
  return (
    <p className="font-mono text-[13px] tabular-nums" data-testid="diff-stat">
      {stat.files} files <span className="text-add-fg">+{stat.additions}</span>{' '}
      <span className="text-del-fg">−{stat.deletions}</span>
    </p>
  )
}

export function ContractView({ contract }: { contract: SprintContract }) {
  return (
    <div className="space-y-3 text-sm" data-testid="contract">
      <div>
        <h3 className="mb-1 text-xs text-faint">단계</h3>
        <ol className="list-decimal space-y-0.5 pl-5 marker:text-faint">
          {contract.steps.map((s) => (
            <li key={s} className="wrap-anywhere">
              {s}
            </li>
          ))}
        </ol>
      </div>
      <div>
        <h3 className="mb-1 text-xs text-faint">성공 기준</h3>
        <ul className="space-y-0.5">
          {contract.successCriteria.map((s) => (
            <li key={s} className="flex gap-2 wrap-anywhere">
              <span className="text-faint" aria-hidden="true">
                –
              </span>
              {s}
            </li>
          ))}
        </ul>
      </div>
      <div>
        <h3 className="mb-1 text-xs text-faint">검증 명령</h3>
        <div className="space-y-1">
          {contract.verifyCommands.map((c) => (
            <code key={c} className="block rounded-md bg-surface-2 px-2 py-1 font-mono text-[12.5px] wrap-anywhere">
              {c}
            </code>
          ))}
        </div>
      </div>
    </div>
  )
}

function Rounds({ rounds }: { rounds: RoundView[] }) {
  if (rounds.length === 0) return <p className="text-sm text-faint">아직 시작 전</p>
  return (
    <ol className="space-y-1.5" data-testid="rounds">
      {rounds.map((r) => {
        const failed = r.sensors.some((s) => !s.passed)
        const passed = r.sensors.length > 0 && !failed
        return (
          <li key={r.attempt} className="flex items-center gap-2 text-sm">
            <span
              className={cx(
                'h-2 w-2 shrink-0 rounded-full',
                failed ? 'bg-fail' : passed ? 'bg-ok' : 'bg-run',
              )}
            />
            <span className="font-medium">시도 {r.attempt}</span>
            <span className="min-w-0 flex-1 truncate text-xs text-muted">
              {r.phases.map((p) => PHASE_LABEL[p]).join(' → ')}
            </span>
            <span className="shrink-0 font-mono text-xs text-faint">{r.toolCalls} calls</span>
          </li>
        )
      })}
    </ol>
  )
}
