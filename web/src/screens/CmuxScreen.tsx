import { Link, useParams } from 'react-router'
import { useCmuxSessions, useCmuxWorkspaces, useRepoProjects } from '../api/queries'
import type { CmuxWorkspace } from '../api/types'
import { CmuxChat } from '../components/cmux/CmuxChat'
import { CmuxSessionList, RunnerOfflineBanner } from '../components/cmux/CmuxSessionList'
import { AGENT_ID_RE, subagentStreamId } from '../components/cmux/subagent'
import { WorkspaceList } from '../components/cmux/WorkspaceList'
import { PlusIcon, TerminalIcon } from '../components/icons'
import { EmptyState, ScreenHeader, Spinner } from '../components/ui'
import { useIsDesktop } from '../hooks/useMediaQuery'

/**
 * `/cmux` (list), `/cmux/:sessionId` (chat), `/cmux/:sessionId/agent/:agentId` (a subagent of it,
 * view-only) and `/cmux/w/:workspaceId` (a workspace without Claude).
 * The list mirrors the cmux app sidebar: one card per workspace, in sidebar order. A runner that
 * does not send workspaces yet (older install) falls back to the plain session list.
 * Desktop: list | chat side by side.
 */
export function CmuxScreen() {
  const { sessionId, workspaceId, agentId: rawAgent } = useParams()
  const agentId = rawAgent && AGENT_ID_RE.test(rawAgent) ? rawAgent : undefined
  const isDesktop = useIsDesktop()
  const sessions = useCmuxSessions()
  const workspaces = useCmuxWorkspaces()
  const items = sessions.data?.items ?? []
  const wsItems = workspaces.data?.items ?? []
  const selected = sessionId ? items.find((s) => s.id === sessionId) : undefined
  const workspace = sessionId
    ? wsItems.find((w) => w.sessions.some((s) => s.id === sessionId))
    : workspaceId
      ? wsItems.find((w) => w.id === workspaceId)
      : undefined
  const mirror = wsItems.length > 0

  const chat = sessionId && agentId ? (
    <CmuxChat
      key={subagentStreamId(sessionId, agentId)}
      sessionId={subagentStreamId(sessionId, agentId)}
      subagent={{ parentId: sessionId, agentId }}
      session={selected}
      lastSeen={sessions.data?.lastSeen}
      listRunnerOnline={sessions.data?.runnerOnline}
    />
  ) : sessionId ? (
    <CmuxChat
      key={sessionId}
      sessionId={sessionId}
      session={selected}
      workspace={workspace}
      back={isDesktop ? undefined : '/cmux'}
      lastSeen={sessions.data?.lastSeen}
      remote={sessions.data?.remote}
      listRunnerOnline={sessions.data?.runnerOnline}
    />
  ) : workspaceId ? (
    <NoSessionView workspace={workspace} loading={workspaces.isLoading} back={isDesktop ? undefined : '/cmux'} />
  ) : null

  const subtitle = mirror
    ? `${wsItems.length}개 워크스페이스 · ${wsItems.filter((w) => w.sessions.some((s) => s.pidExists)).length}개에서 Claude 실행 중`
    : items.length
      ? `${items.length}개 세션 · ${items.filter((s) => s.pidExists).length}개 살아 있음`
      : undefined

  const list = (
    <ListBody
      sessions={sessions}
      workspaces={wsItems}
      workspacesLoading={workspaces.isLoading}
      currentSessionId={sessionId}
      currentWorkspaceId={workspaceId}
    />
  )

  if (isDesktop) {
    return (
      <div className="grid h-[calc(100dvh-var(--banner-h,0px))] grid-cols-[360px_minmax(0,1fr)]" data-testid="cmux-desktop">
        <div className="flex min-h-0 flex-col border-r border-border bg-surface-2/60">
          <ListHeader subtitle={subtitle} />
          <div className="min-h-0 flex-1 overflow-y-auto px-2.5 pb-4">{list}</div>
        </div>
        <div className="min-w-0">
          {chat ?? (
            <div className="flex h-full items-center justify-center p-8">
              <div className="max-w-sm text-center text-muted">
                <TerminalIcon size={28} className="mx-auto mb-3 text-faint" />
                <p className="font-medium text-fg">워크스페이스를 고르세요</p>
                <p className="mt-1 text-sm">Mac의 cmux에서 실행 중인 Claude Code 대화를 열고 메시지를 보냅니다.</p>
              </div>
            </div>
          )}
        </div>
      </div>
    )
  }

  if (chat) return chat

  return (
    <div data-testid="cmux-mobile">
      <ScreenHeader title="cmux" subtitle={subtitle} right={<NewSessionLink />} />
      <div className="px-2.5 py-3">{list}</div>
    </div>
  )
}

export function NewSessionLink({ project, compact }: { project?: string; compact?: boolean }) {
  return (
    <Link
      to={project ? `/cmux/new?project=${encodeURIComponent(project)}` : '/cmux/new'}
      data-testid="new-session-link"
      className="inline-flex h-11 items-center gap-1.5 rounded-lg px-3 text-sm font-medium text-accent hover:bg-accent-soft"
    >
      <PlusIcon size={18} />
      <span className={compact ? 'sr-only' : undefined}>새 세션</span>
    </Link>
  )
}

function ListHeader({ subtitle }: { subtitle?: string }) {
  return (
    <div className="flex min-h-14 items-center gap-2 pr-2 pl-5">
      <div className="min-w-0 flex-1">
        <h1 className="text-[17px] font-semibold leading-tight">cmux</h1>
        {subtitle && <p className="mt-0.5 truncate text-[13px] text-muted">{subtitle}</p>}
      </div>
      <NewSessionLink />
    </div>
  )
}

function ListBody({
  sessions,
  workspaces,
  workspacesLoading,
  currentSessionId,
  currentWorkspaceId,
}: {
  sessions: ReturnType<typeof useCmuxSessions>
  workspaces: CmuxWorkspace[]
  workspacesLoading: boolean
  currentSessionId?: string
  currentWorkspaceId?: string
}) {
  if (sessions.isLoading || (workspacesLoading && !sessions.data)) return <Spinner />
  if (sessions.isError || !sessions.data) {
    return <EmptyState title="목록을 불러오지 못했습니다">잠시 뒤 다시 시도합니다.</EmptyState>
  }
  const { items, runnerOnline, lastSeen } = sessions.data
  return (
    <div className="space-y-3">
      {!runnerOnline && <RunnerOfflineBanner lastSeen={lastSeen} />}
      {workspaces.length > 0 ? (
        <WorkspaceList workspaces={workspaces} currentSessionId={currentSessionId} currentWorkspaceId={currentWorkspaceId} />
      ) : items.length === 0 ? (
        <EmptyState title="세션이 없습니다">
          {runnerOnline ? 'cmux에서 Claude Code를 실행하면 여기에 나타납니다.' : 'Mac 실행기가 연결되면 목록을 받습니다.'}
        </EmptyState>
      ) : (
        <CmuxSessionList sessions={items} selectedId={currentSessionId} />
      )}
    </div>
  )
}

/** A workspace with no Claude Code session (a plain shell). Offers a new session in its folder when allowed. */
function NoSessionView({ workspace, loading, back }: { workspace?: CmuxWorkspace; loading: boolean; back?: string }) {
  const repos = useRepoProjects()
  if (!workspace) {
    return (
      <div>
        <ScreenHeader title="워크스페이스" back={back} />
        <div className="p-4">{loading ? <Spinner /> : <EmptyState title="이 워크스페이스를 찾지 못했습니다" />}</div>
      </div>
    )
  }
  // create_session opens a new workspace in a project folder; offer it when this folder is one.
  const project = repos.data?.items.find((p) => sameFolder(p.path, workspace.cwd))
  return (
    <div data-testid="no-session">
      <ScreenHeader
        title={workspace.title}
        titleLines={2}
        subtitle={<span className="font-mono text-[12px]">{workspace.cwd}</span>}
        back={back}
        inner={back ? undefined : 'px-2 lg:mx-auto lg:max-w-3xl lg:px-8'}
      />
      <div className="mx-auto max-w-3xl space-y-3 px-4 py-6 lg:px-8">
        <EmptyState title="Claude 세션 없음">
          이 워크스페이스에는 실행 중인 Claude Code 세션이 없습니다.{' '}
          {project ? '이 폴더에서 새 세션을 시작할 수 있습니다 (새 워크스페이스가 열립니다).' : 'Mac의 cmux에서 Claude Code를 실행하면 여기서 열 수 있습니다.'}
        </EmptyState>
        {project && (
          <Link
            to={`/cmux/new?project=${encodeURIComponent(project.path)}`}
            data-testid="no-session-start"
            className="flex min-h-12 w-full items-center justify-center gap-2 rounded-lg bg-accent px-4 text-[15px] font-medium text-accent-fg hover:opacity-90"
          >
            <PlusIcon size={18} />
            세션 시작
          </Link>
        )}
      </div>
    </div>
  )
}

/** Project paths are absolute; workspace cwds may be `~`-short. Compare by the tail after the home folder. */
function sameFolder(projectPath: string, cwd: string): boolean {
  if (projectPath === cwd) return true
  if (!cwd.startsWith('~/')) return false
  return projectPath.endsWith(cwd.slice(1)) && /^\/(Users|home)\/[^/]+$/.test(projectPath.slice(0, projectPath.length - cwd.length + 1))
}
