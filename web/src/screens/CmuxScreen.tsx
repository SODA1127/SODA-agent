import { useParams } from 'react-router'
import { useCmuxSessions } from '../api/queries'
import { CmuxChat } from '../components/cmux/CmuxChat'
import { CmuxSessionList, RunnerOfflineBanner } from '../components/cmux/CmuxSessionList'
import { TerminalIcon } from '../components/icons'
import { EmptyState, ScreenHeader, Spinner } from '../components/ui'
import { useIsDesktop } from '../hooks/useMediaQuery'

/** `/cmux` (list) and `/cmux/:sessionId` (chat). Desktop: list | chat side by side. */
export function CmuxScreen() {
  const { sessionId } = useParams()
  const isDesktop = useIsDesktop()
  const sessions = useCmuxSessions()
  const items = sessions.data?.items ?? []
  const selected = sessionId ? items.find((s) => s.id === sessionId) : undefined

  if (isDesktop) {
    return (
      <div className="grid h-[calc(100dvh-var(--banner-h,0px))] grid-cols-[360px_minmax(0,1fr)]" data-testid="cmux-desktop">
        <div className="flex min-h-0 flex-col border-r border-border bg-surface">
          <ListHeader count={items.length} working={items.filter((s) => s.pidExists).length} />
          <div className="min-h-0 flex-1 overflow-y-auto px-3 pb-4">
            <ListBody sessions={sessions} selectedId={sessionId} />
          </div>
        </div>
        <div className="min-w-0">
          {sessionId ? (
            <CmuxChat key={sessionId} sessionId={sessionId} session={selected} lastSeen={sessions.data?.lastSeen} />
          ) : (
            <div className="flex h-full items-center justify-center p-8">
              <div className="max-w-sm text-center text-muted">
                <TerminalIcon size={28} className="mx-auto mb-3 text-faint" />
                <p className="font-medium text-fg">세션을 고르세요</p>
                <p className="mt-1 text-sm">Mac의 cmux에서 실행 중인 Claude Code 대화를 보기 전용으로 엽니다.</p>
              </div>
            </div>
          )}
        </div>
      </div>
    )
  }

  if (sessionId) {
    return (
      <CmuxChat key={sessionId} sessionId={sessionId} session={selected} back="/cmux" lastSeen={sessions.data?.lastSeen} />
    )
  }

  return (
    <div data-testid="cmux-mobile">
      <ScreenHeader
        title="cmux"
        subtitle={items.length ? `${items.length}개 세션 · ${items.filter((s) => s.pidExists).length}개 살아 있음` : undefined}
      />
      <div className="space-y-3 px-4 py-4">
        <ListBody sessions={sessions} />
      </div>
    </div>
  )
}

function ListHeader({ count, working }: { count: number; working: number }) {
  return (
    <div className="flex min-h-14 items-center px-5">
      <div className="min-w-0">
        <h1 className="text-[17px] font-semibold leading-tight">cmux 세션</h1>
        {count > 0 && (
          <p className="mt-0.5 text-[13px] text-muted">
            {count}개 · {working}개 살아 있음
          </p>
        )}
      </div>
    </div>
  )
}

function ListBody({ sessions, selectedId }: { sessions: ReturnType<typeof useCmuxSessions>; selectedId?: string }) {
  if (sessions.isLoading) return <Spinner />
  if (sessions.isError || !sessions.data) {
    return <EmptyState title="세션 목록을 불러오지 못했습니다">잠시 뒤 다시 시도합니다.</EmptyState>
  }
  const { items, runnerOnline, lastSeen } = sessions.data
  return (
    <div className="space-y-3">
      {!runnerOnline && <RunnerOfflineBanner lastSeen={lastSeen} />}
      {items.length === 0 ? (
        <EmptyState title="세션이 없습니다">
          {runnerOnline ? 'cmux에서 Claude Code를 실행하면 여기에 나타납니다.' : 'Mac 실행기가 연결되면 목록을 받습니다.'}
        </EmptyState>
      ) : (
        <CmuxSessionList sessions={items} selectedId={selectedId} />
      )}
    </div>
  )
}
