import { Link, useParams, useSearchParams } from 'react-router'
import { useCmuxSessions, useProjects, useRepoProjects, useSprints } from '../api/queries'
import type { Project, RepoProject } from '../api/types'
import { CmuxSessionList, RunnerOfflineBanner } from '../components/cmux/CmuxSessionList'
import { PlusIcon } from '../components/icons'
import { RemoteNotice } from '../components/RemoteNotice'
import { projectSessions, RepoMeta, RepoProjectCard } from '../components/RepoProjectCard'
import { SprintRow } from '../components/SprintRow'
import { EmptyState, ScreenHeader, Section, Spinner } from '../components/ui'
import { useIsDesktop, useMediaQuery } from '../hooks/useMediaQuery'
import { usePendingAsks } from '../state/HubContext'
import { SessionView } from './SessionScreen'

const WIDE_QUERY = '(min-width: 1280px)'

/** The mocked sprint project that goes with a real git project (same name), if any. */
export function sprintProjectOf(name: string, sprintProjects: Project[] | undefined): Project | undefined {
  const n = name.toLowerCase()
  return sprintProjects?.find((p) => p.id.toLowerCase() === n || p.name.toLowerCase() === n)
}

/**
 * `/` and `/projects/:projectId`: the real git projects on the Mac (runner roots), each with its
 * live cmux sessions. Sprint history stays mocked and shows up under a project with the same name.
 * Mobile pushes screens; desktop shows columns.
 */
export function ProjectsScreen() {
  const { projectId } = useParams()
  const isDesktop = useIsDesktop()
  const isWide = useMediaQuery(WIDE_QUERY)
  const repos = useRepoProjects()
  const sprintProjects = useProjects()
  const selectedName = projectId ?? (isDesktop ? repos.data?.items[0]?.name : undefined)
  const sprintProject = selectedName ? sprintProjectOf(selectedName, sprintProjects.data) : undefined

  if (!isDesktop) {
    return projectId ? <ProjectDetail name={projectId} /> : <ProjectList />
  }

  return (
    <div
      className="grid h-[calc(100dvh-var(--banner-h,0px))] grid-cols-[300px_minmax(0,1fr)] xl:grid-cols-[300px_340px_minmax(0,1fr)]"
      data-testid="projects-columns"
    >
      <div className="overflow-y-auto border-r border-border">
        <ProjectList selectedName={selectedName} />
      </div>
      <div className="overflow-y-auto border-r border-border">
        {selectedName ? <ProjectDetail name={selectedName} columns /> : repos.isLoading ? <Spinner /> : null}
      </div>
      {isWide && (
        <div className="min-w-0 overflow-y-auto">
          {sprintProject ? (
            <SprintDetailColumn projectId={sprintProject.id} />
          ) : (
            <div className="flex h-full items-center justify-center p-8 text-center text-sm text-muted">
              이 프로젝트에는 스프린트 기록이 없습니다.
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function NewProjectLink({ compact }: { compact?: boolean }) {
  return (
    <Link
      to="/projects/new"
      data-testid="new-project-link"
      className="inline-flex h-11 items-center gap-1.5 rounded-lg px-3 text-sm font-medium text-accent hover:bg-accent-soft"
    >
      <PlusIcon size={18} />
      <span className={compact ? 'sr-only' : undefined}>새 프로젝트</span>
    </Link>
  )
}

function ProjectList({ selectedName }: { selectedName?: string }) {
  const repos = useRepoProjects()
  const sessions = useCmuxSessions()
  const all = sessions.data?.items ?? []
  const data = repos.data
  return (
    <div>
      <ScreenHeader
        title="프로젝트"
        subtitle={data ? `${data.items.length}개 · Mac` : undefined}
        right={<NewProjectLink />}
        className="lg:static lg:border-b-0"
      />
      <div className="space-y-2.5 px-4 py-4 lg:px-3 lg:pt-0">
        {repos.isLoading && <Spinner />}
        {repos.isError && <EmptyState title="프로젝트를 불러오지 못했습니다">잠시 뒤 다시 시도합니다.</EmptyState>}
        {data && !data.runnerOnline && <RunnerOfflineBanner lastSeen={sessions.data?.lastSeen} />}
        {data?.items.length === 0 && (
          <EmptyState title="프로젝트가 없습니다">
            {data.remote?.roots?.length ? `${data.remote.roots.join(', ')} 아래에 git 레포가 없습니다.` : 'Mac 실행기가 연결되면 목록을 받습니다.'}
          </EmptyState>
        )}
        {data?.items.map((p) => (
          <RepoProjectCard
            key={p.path}
            project={p}
            sessions={projectSessions(p, all)}
            selected={p.name === selectedName}
            to={`/projects/${encodeURIComponent(p.name)}`}
          />
        ))}
      </div>
    </div>
  )
}

function ProjectDetail({ name, columns }: { name: string; columns?: boolean }) {
  const repos = useRepoProjects()
  const sessions = useCmuxSessions()
  const sprintProjects = useProjects()
  const project = repos.data?.items.find((p) => p.name === name)
  const sprintProject = sprintProjectOf(name, sprintProjects.data)

  if (!project) {
    return (
      <div>
        <ScreenHeader title={name} back={columns ? undefined : '/'} className="lg:static lg:border-b-0" />
        <div className="px-4 py-4 lg:px-3">
          {repos.isLoading ? <Spinner /> : <EmptyState title="이 프로젝트를 찾지 못했습니다">Mac 실행기의 프로젝트 목록에 없습니다.</EmptyState>}
        </div>
      </div>
    )
  }

  const mine = projectSessions(project, sessions.data?.items ?? [])
  const start = `/cmux/new?project=${encodeURIComponent(project.path)}`
  return (
    <div data-testid="project-detail">
      <ScreenHeader
        title={project.name}
        subtitle={<span className="font-mono text-[12.5px]">{project.path}</span>}
        back={columns ? undefined : '/'}
        className="lg:static lg:border-b-0"
      />
      <div className="space-y-5 px-4 py-4 lg:px-3 lg:pt-0">
        <RepoMeta project={project} />
        <RemoteNotice runnerOnline={repos.data?.runnerOnline} remote={repos.data?.remote} />
        <Link
          to={start}
          data-testid="detail-start-session"
          className="flex min-h-12 w-full items-center justify-center gap-2 rounded-lg bg-accent px-4 text-[15px] font-medium text-accent-fg hover:opacity-90"
        >
          <PlusIcon size={18} />
          세션 시작
        </Link>
        <Section title={`cmux 세션 ${mine.length ? mine.length : ''}`}>
          {mine.length ? (
            <CmuxSessionList sessions={mine} />
          ) : (
            <EmptyState title="이 프로젝트의 세션이 없습니다">세션을 시작하면 여기에 나타납니다.</EmptyState>
          )}
        </Section>
        {sprintProject && <ProjectSprints project={project} sprintProjectId={sprintProject.id} columns={columns} />}
      </div>
    </div>
  )
}

function ProjectSprints({ project, sprintProjectId, columns }: { project: RepoProject; sprintProjectId: string; columns?: boolean }) {
  const sprints = useSprints(sprintProjectId)
  const isWide = useMediaQuery(WIDE_QUERY)
  const [params] = useSearchParams()
  const selectedSprint = params.get('sprint') ?? sprints.data?.[0]?.id
  const waiting = new Set(usePendingAsks().map((a) => a.sprintId))
  const base = `/projects/${encodeURIComponent(project.name)}`

  return (
    <Section
      title="스프린트 · 목업"
      right={
        <Link
          to={`/new?project=${encodeURIComponent(sprintProjectId)}`}
          className="inline-flex h-11 items-center gap-1 rounded-lg px-2 text-[13px] font-medium text-accent hover:bg-accent-soft"
        >
          <PlusIcon size={16} />새 스프린트
        </Link>
      }
    >
      <div className="space-y-2.5">
        {sprints.isLoading && <Spinner />}
        {sprints.data?.length === 0 && <EmptyState title="아직 스프린트가 없습니다" />}
        {sprints.data?.map((s) => (
          <SprintRow
            key={s.id}
            sprint={s}
            waiting={waiting.has(s.id)}
            selected={columns && isWide && s.id === selectedSprint}
            to={columns && isWide ? `${base}?sprint=${s.id}` : `/sprints/${s.id}`}
          />
        ))}
      </div>
    </Section>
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
