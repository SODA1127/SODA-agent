import { Link, useParams, useSearchParams } from 'react-router'
import { useProjects, useSprints } from '../api/queries'
import { ProjectCard } from '../components/ProjectCard'
import { SprintRow } from '../components/SprintRow'
import { PlusIcon } from '../components/icons'
import { EmptyState, ScreenHeader, Spinner } from '../components/ui'
import { useIsDesktop, useMediaQuery } from '../hooks/useMediaQuery'
import { usePendingAsks } from '../state/HubContext'
import { SessionView } from './SessionScreen'

const WIDE_QUERY = '(min-width: 1280px)'

/** `/` and `/projects/:projectId`. Mobile pushes screens; desktop shows columns. */
export function ProjectsScreen() {
  const { projectId } = useParams()
  const isDesktop = useIsDesktop()
  const isWide = useMediaQuery(WIDE_QUERY)
  const projects = useProjects()
  const selectedId = projectId ?? (isDesktop ? projects.data?.[0]?.id : undefined)

  if (!isDesktop) {
    return projectId ? <ProjectSprints projectId={projectId} /> : <ProjectList />
  }

  return (
    <div
      className="grid h-[calc(100dvh-var(--banner-h,0px))] grid-cols-[280px_minmax(0,1fr)] xl:grid-cols-[280px_320px_minmax(0,1fr)]"
      data-testid="projects-columns"
    >
      <div className="overflow-y-auto border-r border-border">
        <ProjectList selectedId={selectedId} />
      </div>
      <div className="overflow-y-auto border-r border-border">
        {selectedId ? <ProjectSprints projectId={selectedId} columns /> : <Spinner />}
      </div>
      {isWide && (
        <div className="min-w-0 overflow-y-auto">
          {selectedId ? <SprintDetailColumn projectId={selectedId} /> : null}
        </div>
      )}
    </div>
  )
}

function ProjectList({ selectedId }: { selectedId?: string }) {
  const projects = useProjects()
  return (
    <div>
      <ScreenHeader
        title="프로젝트"
        subtitle={projects.data ? `${projects.data.length}개` : undefined}
        className="lg:static lg:border-b-0"
      />
      <div className="space-y-2.5 px-4 py-4 lg:px-3 lg:pt-0">
        {projects.isLoading && <Spinner />}
        {projects.isError && <EmptyState title="프로젝트를 불러오지 못했습니다" />}
        {projects.data?.length === 0 && <EmptyState title="프로젝트가 없습니다">실행기 설정에 레포를 추가하세요.</EmptyState>}
        {projects.data?.map((p) => (
          <ProjectCard key={p.id} project={p} selected={p.id === selectedId} to={`/projects/${p.id}`} />
        ))}
      </div>
    </div>
  )
}

function ProjectSprints({ projectId, columns }: { projectId: string; columns?: boolean }) {
  const projects = useProjects()
  const project = projects.data?.find((p) => p.id === projectId)
  const sprints = useSprints(projectId)
  const isWide = useMediaQuery(WIDE_QUERY)
  const [params] = useSearchParams()
  const selectedSprint = params.get('sprint') ?? sprints.data?.[0]?.id
  const waiting = new Set(usePendingAsks().map((a) => a.sprintId))

  const newLink = (
    <Link
      to={`/new?project=${encodeURIComponent(projectId)}`}
      className="inline-flex h-11 items-center gap-1.5 rounded-lg px-3 text-sm font-medium text-accent hover:bg-accent-soft"
    >
      <PlusIcon size={18} />
      <span className={columns ? 'sr-only' : undefined}>새 스프린트</span>
    </Link>
  )

  return (
    <div>
      <ScreenHeader
        title={project?.name ?? projectId}
        subtitle={project ? <span className="font-mono text-[12.5px]">{project.repoPath}</span> : undefined}
        back={columns ? undefined : '/'}
        right={newLink}
        className="lg:static lg:border-b-0"
      />
      <div className="space-y-2.5 px-4 py-4 lg:px-3 lg:pt-0">
        {sprints.isLoading && <Spinner />}
        {sprints.data?.length === 0 && (
          <EmptyState title="아직 스프린트가 없습니다">
            <Link to={`/new?project=${encodeURIComponent(projectId)}`} className="text-accent underline underline-offset-2">
              첫 스프린트 시작
            </Link>
          </EmptyState>
        )}
        {sprints.data?.map((s) => (
          <SprintRow
            key={s.id}
            sprint={s}
            waiting={waiting.has(s.id)}
            selected={columns && isWide && s.id === selectedSprint}
            to={columns && isWide ? `/projects/${projectId}?sprint=${s.id}` : `/sprints/${s.id}`}
          />
        ))}
      </div>
    </div>
  )
}

function SprintDetailColumn({ projectId }: { projectId: string }) {
  const sprints = useSprints(projectId)
  const [params] = useSearchParams()
  const sprintId = params.get('sprint') ?? sprints.data?.[0]?.id
  if (sprints.isLoading) return <Spinner />
  if (!sprintId) {
    return (
      <div className="p-6">
        <EmptyState title="선택한 세션이 없습니다" />
      </div>
    )
  }
  return <SessionView key={sprintId} sprintId={sprintId} embedded />
}
