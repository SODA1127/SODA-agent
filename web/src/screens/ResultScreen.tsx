import { useEffect, useState, type ReactNode } from 'react'
import { Link, useParams } from 'react-router'
import { useDiff, useProjects, useSprint } from '../api/queries'
import type { Evaluation } from '../api/types'
import { DiffViewer } from '../components/DiffViewer'
import { CheckIcon, CopyIcon } from '../components/icons'
import { EmptyState, ScreenHeader, Spinner, StatusBadge } from '../components/ui'
import { cx, duration, relativeTime } from '../lib/format'
import { DiffStatLine } from './SessionScreen'

/** `/sprints/:sprintId/result` */
export function ResultScreen() {
  const { sprintId = '' } = useParams()
  const sprint = useSprint(sprintId)
  const projects = useProjects()
  const detail = sprint.data
  const diff = useDiff(sprintId, detail?.state === 'done')
  const project = projects.data?.find((p) => p.id === detail?.projectId)

  if (sprint.isLoading) return <Spinner />
  if (!detail) {
    return (
      <div className="p-4">
        <EmptyState title="세션을 찾을 수 없습니다" />
      </div>
    )
  }

  const result = detail.result
  return (
    <div data-testid="result-screen">
      <ScreenHeader
        title="결과"
        subtitle={detail.goal}
        back={`/sprints/${detail.id}`}
        right={<StatusBadge state={detail.state} />}
        inner="px-2 lg:mx-auto lg:max-w-5xl lg:px-6"
      />
      <div className="mx-auto max-w-5xl space-y-5 px-4 py-5 lg:px-8">
        <div className="space-y-1">
          <h2 className="text-lg leading-snug font-semibold wrap-anywhere">{detail.goal}</h2>
          <p className="flex flex-wrap gap-x-2 text-[13px] text-muted">
            <span className="font-medium text-fg">{project?.name ?? detail.projectId}</span>
            <span aria-hidden="true">·</span>
            <span className="font-mono">{detail.id}</span>
            <span aria-hidden="true">·</span>
            <span>시도 {detail.attempts}</span>
            <span aria-hidden="true">·</span>
            <span>{duration(detail.startedAt, detail.endedAt)}</span>
            {detail.endedAt && (
              <>
                <span aria-hidden="true">·</span>
                <span>{relativeTime(detail.endedAt)} 종료</span>
              </>
            )}
          </p>
        </div>

        {detail.state === 'running' && (
          <EmptyState title="아직 실행 중입니다">
            <Link to={`/sprints/${detail.id}`} className="text-accent underline underline-offset-2">
              실시간 세션 보기
            </Link>
          </EmptyState>
        )}

        {result && (
          <div className="grid gap-3 lg:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
            {result.evaluation ? <EvaluationCard evaluation={result.evaluation} /> : <StopCard stopReason={result.stopReason} />}
            <div className="space-y-3 rounded-xl border border-border bg-surface p-4">
              <Row label="종료 사유">
                <span className="font-mono text-[13px] wrap-anywhere">{result.stopReason}</span>
              </Row>
              <Row label="변경">
                <DiffStatLine stat={result.diffStat} />
              </Row>
              <Row label="브랜치">
                {detail.branch ? (
                  <BranchCopy branch={detail.branch} />
                ) : (
                  <span className="text-sm text-muted">정리됨 (worktree·브랜치 삭제)</span>
                )}
              </Row>
            </div>
          </div>
        )}

        {detail.state === 'done' && (
          <section className="space-y-2">
            <h2 className="px-1 text-xs font-semibold tracking-wide text-faint uppercase">diff</h2>
            {diff.isLoading ? <Spinner /> : <DiffViewer files={diff.data ?? []} />}
          </section>
        )}
      </div>
    </div>
  )
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex min-w-0 flex-col gap-1">
      <span className="text-xs text-faint">{label}</span>
      {children}
    </div>
  )
}

function EvaluationCard({ evaluation }: { evaluation: Evaluation }) {
  const score = Math.round(evaluation.score * 100)
  return (
    <div className="rounded-xl border border-border bg-surface p-4" data-testid="evaluation">
      <div className="flex items-center gap-4">
        <div className="flex items-baseline gap-1">
          <span className={cx('font-mono text-4xl font-semibold tabular-nums', evaluation.passed ? 'text-ok' : 'text-fail')}>
            {score}
          </span>
          <span className="font-mono text-sm text-faint">/100</span>
        </div>
        <span
          className={cx(
            'rounded-md px-2 py-0.5 text-xs font-medium',
            evaluation.passed ? 'bg-ok-soft text-ok' : 'bg-fail-soft text-fail',
          )}
        >
          {evaluation.passed ? '평가 통과' : '평가 실패'}
        </span>
      </div>
      <div className="mt-4">
        <h3 className="mb-1.5 text-xs text-faint">이슈 {evaluation.issues.length}건</h3>
        {evaluation.issues.length === 0 ? (
          <p className="text-sm text-muted">없음</p>
        ) : (
          <ul className="space-y-1.5">
            {evaluation.issues.map((issue) => (
              <li key={issue} className="flex gap-2 text-sm wrap-anywhere">
                <span className="text-faint" aria-hidden="true">
                  –
                </span>
                {issue}
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}

function StopCard({ stopReason }: { stopReason: string }) {
  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <p className="text-sm font-medium">평가 없음</p>
      <p className="mt-1 text-sm text-muted">
        스프린트가 평가 전에 멈췄습니다 (<span className="font-mono">{stopReason}</span>).
      </p>
    </div>
  )
}

function BranchCopy({ branch }: { branch: string }) {
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return
    const t = setTimeout(() => setCopied(false), 1800)
    return () => clearTimeout(t)
  }, [copied])
  return (
    <div className="flex min-w-0 items-center gap-2">
      <code className="min-w-0 flex-1 truncate rounded-md bg-surface-2 px-2.5 py-2 font-mono text-[13px]">{branch}</code>
      <button
        type="button"
        onClick={async () => {
          try {
            await navigator.clipboard.writeText(branch)
            setCopied(true)
          } catch {
            setCopied(false)
          }
        }}
        aria-label={copied ? '복사됨' : '브랜치 이름 복사'}
        className="inline-flex h-11 shrink-0 items-center gap-1.5 rounded-lg border border-border-strong px-3 text-sm hover:bg-surface-2"
      >
        {copied ? <CheckIcon size={16} className="text-ok" /> : <CopyIcon size={16} />}
        {copied ? '복사됨' : '복사'}
      </button>
    </div>
  )
}
