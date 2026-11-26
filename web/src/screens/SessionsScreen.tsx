import { useAllSprints } from '../api/queries'
import { SprintRow } from '../components/SprintRow'
import { EmptyState, ScreenHeader, Section, Spinner } from '../components/ui'
import { usePendingAsks } from '../state/HubContext'

/** `/sessions` — every sprint across projects; running first. */
export function SessionsScreen() {
  const { sprints, projects, isLoading } = useAllSprints(10_000)
  const waiting = new Set(usePendingAsks().map((a) => a.sprintId))
  const name = (id: string) => projects.find((p) => p.id === id)?.name ?? id
  const running = sprints.filter((s) => s.state === 'running')
  const recent = sprints.filter((s) => s.state !== 'running')

  return (
    <div>
      <ScreenHeader
        title="세션"
        subtitle={running.length ? `${running.length}개 실행 중` : undefined}
        inner="px-2 lg:mx-auto lg:max-w-3xl lg:px-8"
      />
      <div className="mx-auto max-w-3xl space-y-6 px-4 py-4 lg:px-8 lg:py-6">
        {isLoading && <Spinner />}
        {!isLoading && sprints.length === 0 && <EmptyState title="세션이 없습니다" />}
        {running.length > 0 && (
          <Section title="실행 중">
            <div className="space-y-2.5">
              {running.map((s) => (
                <SprintRow key={s.id} sprint={s} projectName={name(s.projectId)} waiting={waiting.has(s.id)} to={`/sprints/${s.id}`} />
              ))}
            </div>
          </Section>
        )}
        {recent.length > 0 && (
          <Section title="최근">
            <div className="space-y-2.5">
              {recent.map((s) => (
                <SprintRow
                  key={s.id}
                  sprint={s}
                  projectName={name(s.projectId)}
                  to={s.state === 'done' ? `/sprints/${s.id}/result` : `/sprints/${s.id}`}
                />
              ))}
            </div>
          </Section>
        )}
      </div>
    </div>
  )
}
