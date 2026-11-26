import { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router'
import type { CmuxSession, CmuxWorkspace, RemoteState } from '../../api/types'
import { clockTime, cx, relativeTime } from '../../lib/format'
import type { ChatItem, CmuxChatState } from '../../state/cmuxReducer'
import { useCmuxStream } from '../../state/useCmuxStream'
import { ArrowDownIcon, OfflineIcon } from '../icons'
import { usePermissions } from '../permission/PermissionContext'
import { ToolCallCard } from '../ToolCallCard'
import { EmptyState, ScreenHeader } from '../ui'
import { AliveBadge, RunnerOfflineBanner, sessionTitle } from './CmuxSessionList'
import { Composer } from './Composer'
import { TrustCard } from './TrustCard'

/** Distance from the bottom (px) that still counts as "following". */
const FOLLOW_SLACK = 80

const UNAVAILABLE: Record<string, string> = {
  no_transcript: 'Mac에서 이 세션의 대화 기록 파일을 찾지 못했습니다.',
  unknown_session: 'Mac 실행기가 모르는 세션입니다. cmux에서 닫혔을 수 있습니다.',
}

/** Why the composer is off, or undefined when messages can be sent. */
export function composerBlock({
  session,
  runnerOnline,
  remote,
}: {
  session?: CmuxSession
  runnerOnline?: boolean
  remote?: RemoteState
}): string | undefined {
  if (runnerOnline === false) return 'Mac 실행기가 오프라인입니다'
  if (remote?.disabled) return 'Mac에서 원격 제어가 꺼져 있습니다'
  if (!session) return '세션 정보를 기다리는 중입니다'
  if (session.status === 'needs_trust') return '폴더를 신뢰해야 세션이 시작됩니다'
  if (session.status === 'starting') return '세션을 시작하는 중입니다'
  if (!session.pidExists) return '세션이 끝나 메시지를 보낼 수 없습니다'
  return undefined
}

export function CmuxChat({
  sessionId,
  session,
  back,
  lastSeen,
  remote,
  listRunnerOnline,
  workspace,
}: {
  sessionId: string
  session?: CmuxSession
  /** The cmux workspace this session runs in (title, other sessions). */
  workspace?: CmuxWorkspace
  /** Mobile: back link to the list. */
  back?: string
  lastSeen?: string | null
  remote?: RemoteState
  /** From the sessions list (the stream's own `runner` frame wins once it arrives). */
  listRunnerOnline?: boolean
}) {
  const { state, status, reconnecting, reconnectNow } = useCmuxStream(sessionId)
  const scroll = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const shown = useRef(0)
  const [unseen, setUnseen] = useState(0)
  // On mobile the permission pill floats just above the footer; keep the jump button clear of it.
  const pillShown = usePermissions().queue.length > 0

  const toBottom = useCallback((smooth = false) => {
    const el = scroll.current
    if (!el) return
    following.current = true
    setUnseen(0)
    if (smooth && typeof el.scrollTo === 'function') el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' })
    else el.scrollTop = el.scrollHeight
  }, [])

  // New items: stay pinned when following, otherwise count them for the jump button.
  useLayoutEffect(() => {
    const added = state.items.length - shown.current
    shown.current = state.items.length
    if (following.current) toBottom()
    else if (added > 0) setUnseen((n) => n + added)
  }, [state.items, state.tools, toBottom])

  // Content can grow without new items (a failed tool card opens): keep pinned.
  useEffect(() => {
    const el = content.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => {
      if (following.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
    })
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const onScroll = () => {
    const el = scroll.current
    if (!el) return
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_SLACK
    if (following.current) setUnseen(0)
  }

  const name = workspace?.title || (session ? sessionTitle(session) : sessionId.slice(0, 8))
  return (
    <div className="flex h-[calc(100dvh-var(--banner-h,0px))] min-h-0 flex-col" data-testid="cmux-chat">
      <ScreenHeader
        title={name}
        titleLines={2}
        subtitle={session && <span className="font-mono text-[12px]">{session.cwd}</span>}
        back={back}
        right={session && <AliveBadge session={session} />}
        inner={back ? undefined : 'px-2 lg:mx-auto lg:max-w-3xl lg:px-8'}
      />
      {workspace && workspace.sessions.length > 1 && <SessionSwitcher workspace={workspace} current={sessionId} />}
      {(reconnecting || state.runnerOnline === false) && (
        <div className="border-b border-border bg-bg">
          <div className="mx-auto max-w-3xl space-y-2 px-4 py-2.5 lg:px-8">
          {reconnecting && (
            <div
              role="status"
              data-testid="cmux-reconnecting"
              className="flex items-center gap-2.5 rounded-lg border border-fail/30 bg-fail-soft px-3 text-[13.5px] text-fail"
            >
              <OfflineIcon size={18} className="shrink-0" />
              <span className="min-w-0 flex-1 py-2.5">연결이 끊겼습니다. 다시 연결하는 중…</span>
              <button
                type="button"
                onClick={reconnectNow}
                className="-mr-1 min-h-11 shrink-0 rounded-md px-2 font-medium underline underline-offset-2"
              >
                지금 재시도
              </button>
            </div>
          )}
          {state.runnerOnline === false && <RunnerOfflineBanner lastSeen={lastSeen} />}
          </div>
        </div>
      )}
      <div className="relative min-h-0 flex-1">
        <div
          ref={scroll}
          onScroll={onScroll}
          className="h-full overflow-y-auto overscroll-contain"
          data-testid="cmux-scroll"
        >
          <div ref={content} className="mx-auto max-w-3xl space-y-3 px-4 py-4 lg:px-8 lg:py-6">
            {session?.status === 'needs_trust' ? (
              <TrustCard session={session} back={back ?? '/cmux'} />
            ) : (
              <ChatBody state={state} open={status === 'open'} />
            )}
          </div>
        </div>
        {unseen > 0 && (
          <button
            type="button"
            data-testid="new-messages"
            onClick={() => toBottom(true)}
            className={cx(
              'absolute left-1/2 inline-flex min-h-11 -translate-x-1/2 items-center gap-1.5 rounded-full bg-accent px-4 text-sm font-medium text-accent-fg shadow-lg shadow-black/15',
              pillShown ? 'bottom-16 lg:bottom-3' : 'bottom-3',
            )}
          >
            <ArrowDownIcon size={16} />새 메시지 {unseen}
          </button>
        )}
      </div>
      <Composer
        sessionId={sessionId}
        blocked={composerBlock({ session, runnerOnline: state.runnerOnline ?? listRunnerOnline, remote })}
      />
    </div>
  )
}

/** Several Claude sessions ran in this workspace: pick an older one. */
function SessionSwitcher({ workspace, current }: { workspace: CmuxWorkspace; current: string }) {
  const navigate = useNavigate()
  const now = Date.now()
  return (
    <div className="border-b border-border bg-bg" data-testid="session-switcher">
      <div className="mx-auto flex max-w-3xl items-center gap-2 px-4 lg:px-8">
        <label htmlFor="session-switch" className="shrink-0 text-[12.5px] text-muted">
          세션 {workspace.sessions.length}개
        </label>
        <select
          id="session-switch"
          value={current}
          onChange={(e) => navigate(`/cmux/${e.target.value}`)}
          className="min-h-11 min-w-0 flex-1 truncate bg-transparent text-[13px] text-fg outline-none"
        >
          {workspace.sessions.map((s, i) => (
            <option key={s.id} value={s.id}>
              {s.id.slice(0, 8)} · {s.pidExists ? (i === 0 ? '지금 세션' : '살아 있음') : '이전 세션'}
              {s.updated ? ` · ${relativeTime(s.updated, now)}` : ''}
            </option>
          ))}
        </select>
      </div>
    </div>
  )
}

function ChatBody({ state, open }: { state: CmuxChatState; open: boolean }) {
  if (state.items.length === 0) {
    if (state.unavailable === 'starting') {
      return (
        <div className="flex items-center gap-2 py-6 text-sm text-muted" role="status" data-testid="cmux-starting">
          <span className="h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
          세션을 시작하는 중입니다. Mac의 cmux에 새 워크스페이스가 열렸습니다.
        </div>
      )
    }
    if (state.unavailable) {
      return (
        <EmptyState title="대화를 볼 수 없습니다">{UNAVAILABLE[state.unavailable] ?? state.unavailable}</EmptyState>
      )
    }
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-muted" role="status">
        <span className="h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
        {open ? '메시지를 기다리는 중' : '대화를 불러오는 중'}
      </div>
    )
  }
  return (
    <div className="space-y-3" data-testid="cmux-messages" aria-live="polite" aria-relevant="additions">
      {state.items.map((item) => (
        <Item key={item.key} item={item} state={state} />
      ))}
    </div>
  )
}

function Item({ item, state }: { item: ChatItem; state: CmuxChatState }) {
  if (item.kind === 'tool') {
    const call = state.tools[item.callId]
    return call ? (
      <div className="lg:mr-12">
        <ToolCallCard call={call} />
      </div>
    ) : null
  }
  const user = item.role === 'user'
  return (
    <div className={cx('flex flex-col', user ? 'items-end pl-10' : 'items-start pr-6 lg:pr-12')} data-testid={`bubble-${item.role}`}>
      <div
        className={cx(
          'max-w-full rounded-2xl px-3.5 py-2.5',
          user ? 'rounded-br-md bg-accent text-accent-fg' : 'rounded-bl-md border border-border bg-surface',
        )}
      >
        <p className="text-[15px] leading-relaxed whitespace-pre-wrap wrap-anywhere">{item.text}</p>
      </div>
      {item.ts && <time className="mt-1 px-1 font-mono text-[11px] text-faint tabular-nums">{clockTime(item.ts)}</time>}
    </div>
  )
}
