import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate } from 'react-router'
import { CONSOLE_SENDER, type CmuxSession, type CmuxWorkspace, type RemoteState } from '../../api/types'
import { clockTime, cx, relativeTime } from '../../lib/format'
import type { ChatItem, CmuxChatState } from '../../state/cmuxReducer'
import {
  knownIds,
  noteChat,
  pendingStore,
  reconcile,
  STALE_QUEUED_MS,
  STATUS_TEXT,
  usePendingMessages,
  type PendingMessage,
} from '../../state/pendingMessages'
import { useNow } from '../../hooks/useNow'
import { useCmuxStream } from '../../state/useCmuxStream'
import { useSendCmux } from '../../state/useSendCmux'
import { ArrowDownIcon, CheckIcon, HourglassIcon, OfflineIcon, XIcon } from '../icons'
import { usePermissions } from '../permission/PermissionContext'
import { FileChip } from '../media/FileChip'
import { MediaBubble } from '../media/MediaBubble'
import { previewOf, revokePreviews, splitAttachments } from '../../state/attachments'
import { MediaThumb } from '../media/MediaThumb'
import { MessageText } from '../MessageText'
import { ToolCallCard } from '../ToolCallCard'
import { EmptyState, ScreenHeader } from '../ui'
import { AliveBadge, RunnerOfflineBanner, sessionTitle } from './CmuxSessionList'
import { Composer } from './Composer'
import { SubagentFooter, SubagentStatusBadge, SubagentSubtitle, subagentPath, useSubagentInfo, type SubagentRef } from './subagent'
import { TasksPanel } from './TasksPanel'
import { TerminalScreenCard } from './slash/TerminalScreenCard'
import { TrustCard } from './TrustCard'

/** How long "되돌리기" stays after a sent bubble was dismissed. */
export const UNDO_MS = 4000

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
  subagent,
}: {
  /** A session id, or a subagent stream id (`<id>.agent.<agentId>`, with `subagent` set). */
  sessionId: string
  /** View-only chat of a subagent transcript: parent header link, no composer, no tasks panel. */
  subagent?: SubagentRef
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
  const { state, status, reconnecting, reconnectNow, loadOlder } = useCmuxStream(sessionId)
  const pendingAll = usePendingMessages(sessionId)
  // Bubbles the transcript already shows are hidden at once and dropped from the store after render.
  const pending = useMemo(() => reconcile(pendingAll, state, knownIds(sessionId)).open, [pendingAll, state, sessionId])
  useEffect(() => {
    noteChat(sessionId, state) // ids survive stream resets; bubbles already shown are dropped
    if (pendingAll.length) pendingStore.reconcile(sessionId, state)
  }, [pendingAll, state, sessionId])
  const sentCount = useRef(pending.length)
  // ✕ on a sent bubble: gone at once, with 4 s to undo.
  const [undo, setUndo] = useState<PendingMessage | null>(null)
  const undoTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => () => clearTimeout(undoTimer.current), [])
  const dismiss = useCallback(
    (p: PendingMessage) => {
      const gone = pendingStore.dismiss(sessionId, p.localId)
      if (!gone) return
      setUndo(gone)
      clearTimeout(undoTimer.current)
      undoTimer.current = setTimeout(() => setUndo(null), UNDO_MS)
    },
    [sessionId],
  )
  const undoDismiss = () => {
    if (undo) pendingStore.restore(sessionId, undo)
    clearTimeout(undoTimer.current)
    setUndo(null)
  }
  // Local thumbnails of files sent from here live as long as this chat.
  useEffect(() => () => revokePreviews(sessionId), [sessionId])
  const scroll = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  const following = useRef(true)
  const shown = useRef(0)
  // Older history is prepended: the first visible item keeps its place on screen.
  const anchor = useRef<{ key: string; top: number } | null>(null)
  const firstKey = useRef<string | undefined>(undefined)
  const lastKey = useRef<string | undefined>(undefined)
  const autoPages = useRef(0)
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

  /** Remembers the first item visible at the top of the list and its offset. */
  const captureAnchor = useCallback(() => {
    const box = scroll.current
    if (!box || !content.current) return
    const top = box.getBoundingClientRect().top
    for (const el of content.current.querySelectorAll<HTMLElement>('[data-key]')) {
      const r = el.getBoundingClientRect()
      if (r.bottom > top) {
        anchor.current = { key: el.dataset.key!, top: r.top - top }
        return
      }
    }
  }, [])

  const loadEarlier = useCallback(() => {
    captureAnchor()
    loadOlder()
  }, [captureAnchor, loadOlder])

  // New items: stay pinned when following, otherwise count the appended ones for the jump button.
  // Prepended (older) items keep the anchor item in place. A sent message always scrolls into view.
  useLayoutEffect(() => {
    const items = state.items
    const prevFirst = firstKey.current
    const prevLast = lastKey.current
    firstKey.current = items[0]?.key
    lastKey.current = items.at(-1)?.key
    const lastIdx = prevLast ? items.findIndex((i) => i.key === prevLast) : -1
    const added = lastIdx >= 0 ? items.length - 1 - lastIdx : items.length - shown.current
    shown.current = items.length
    const prepended = !!prevFirst && items.length > 0 && items[0].key !== prevFirst
    const sent = pending.length > sentCount.current
    sentCount.current = pending.length
    if (following.current || sent) toBottom()
    else {
      const a = anchor.current
      const box = scroll.current
      if (prepended && a && box) {
        const el = content.current?.querySelector<HTMLElement>(`[data-key="${a.key}"]`)
        if (el) box.scrollTop += el.getBoundingClientRect().top - box.getBoundingClientRect().top - a.top
      }
      if (added > 0) setUnseen((n) => n + added)
    }
  }, [state.items, state.tools, pending.length, toBottom])

  // The first screen should hold at least two screens of messages: the 200-line tail can map to a
  // few bubbles only (tool lines), so ask for up to two older pages while it is short.
  useEffect(() => {
    const box = scroll.current
    const inner = content.current
    if (!box || !inner || status !== 'open' || state.items.length === 0) return
    if (state.historyLoading || state.hasMore === false || state.historyError || autoPages.current >= 2) return
    if (inner.offsetHeight < 2 * box.clientHeight) {
      autoPages.current += 1
      loadEarlier()
    }
  }, [state.items.length, state.historyLoading, state.hasMore, state.historyError, status, loadEarlier])

  // Content can grow without new items (a failed tool card opens), and the list can shrink
  // (the keyboard opens): keep pinned to the bottom.
  useEffect(() => {
    const el = content.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const ro = new ResizeObserver(() => {
      if (following.current && scroll.current) scroll.current.scrollTop = scroll.current.scrollHeight
    })
    ro.observe(el)
    if (scroll.current) ro.observe(scroll.current)
    return () => ro.disconnect()
  }, [])

  const onScroll = () => {
    const el = scroll.current
    if (!el) return
    following.current = el.scrollHeight - el.scrollTop - el.clientHeight < FOLLOW_SLACK
    if (following.current) setUnseen(0)
    captureAnchor()
    // Near the top: fetch the previous page (once at a time; a failed one waits for a tap).
    if (el.scrollTop < 240 && !state.historyLoading && state.hasMore !== false && !state.historyError) loadOlder()
  }

  // data-kb-fit: with the keyboard up the chat is pinned to the visible area (composer on the keyboard).
  const name = workspace?.title || (session ? sessionTitle(session) : sessionId.slice(0, 8))
  return (
    <div data-kb-fit className="flex h-[calc(100dvh-var(--banner-h,0px))] min-h-0 flex-col bg-bg" data-testid="cmux-chat">
      {subagent ? (
        <SubagentHeader subagent={subagent} />
      ) : (
        <ScreenHeader
          title={name}
          titleLines={2}
          subtitle={session && <span className="font-mono text-[12px]">{session.cwd}</span>}
          back={back}
          right={session && <AliveBadge session={session} />}
          inner={back ? undefined : 'px-2 lg:mx-auto lg:max-w-3xl lg:px-8'}
        />
      )}
      {!subagent && workspace && workspace.sessions.length > 1 && <SessionSwitcher workspace={workspace} current={sessionId} />}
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
          className="h-full overflow-y-auto overscroll-contain [overflow-anchor:none]"
          data-testid="cmux-scroll"
        >
          <div ref={content} className="mx-auto max-w-3xl space-y-3 px-4 py-4 lg:px-8 lg:py-6">
            {!subagent && session?.status === 'needs_trust' ? (
              <TrustCard session={session} back={back ?? '/cmux'} />
            ) : (
              <ChatBody state={state} open={status === 'open'} pending={pending} sessionId={sessionId} onLoadEarlier={loadEarlier} onDismiss={dismiss} />
            )}
            <TerminalScreenCard sessionId={sessionId} />
          </div>
        </div>
        {undo && <UndoToast onUndo={undoDismiss} />}
        {unseen > 0 && !undo && (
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
      {subagent ? (
        <SubagentFooter />
      ) : (
        <>
          <TasksPanel tasks={state.tasks?.items} sessionId={sessionId} />
          <Composer
            sessionId={sessionId}
            catalog={state.catalog}
            blocked={composerBlock({ session, runnerOnline: state.runnerOnline ?? listRunnerOnline, remote })}
          />
        </>
      )}
    </div>
  )
}

/** Header of a subagent view: its description, a 서브에이전트 chip, its state, and back to the parent chat. */
function SubagentHeader({ subagent }: { subagent: SubagentRef }) {
  const info = useSubagentInfo(subagent)
  return (
    <ScreenHeader
      title={<span data-testid="subagent-title">{info.description ?? '서브에이전트'}</span>}
      titleLines={2}
      subtitle={<SubagentSubtitle info={info} agentId={subagent.agentId} />}
      back={`/cmux/${subagent.parentId}`}
      right={<SubagentStatusBadge status={info.status} />}
      inner="px-2 lg:mx-auto lg:max-w-3xl lg:px-8"
    />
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

function ChatBody({
  state,
  open,
  pending,
  sessionId,
  onLoadEarlier,
  onDismiss,
}: {
  state: CmuxChatState
  open: boolean
  pending: PendingMessage[]
  sessionId: string
  onLoadEarlier: () => void
  onDismiss: (p: PendingMessage) => void
}) {
  if (state.items.length === 0 && pending.length === 0) {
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
      {state.items.length > 0 && <HistoryTop state={state} onLoad={onLoadEarlier} />}
      {state.items.map((item) => (
        <div key={item.key} data-key={item.key}>
          <Item item={item} state={state} sessionId={sessionId} />
        </div>
      ))}
      {pending.map((p) => (
        <PendingBubble key={p.localId} p={p} sessionId={sessionId} onDismiss={onDismiss} />
      ))}
    </div>
  )
}

/** Top of the list: load older history, a spinner while it comes, or where the transcript starts. */
function HistoryTop({ state, onLoad }: { state: CmuxChatState; onLoad: () => void }) {
  if (state.historyLoading) {
    return (
      <div className="flex min-h-11 items-center justify-center gap-2 text-[13px] text-muted" role="status" data-testid="history-loading">
        <span className="h-3.5 w-3.5 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
        이전 대화를 불러오는 중
      </div>
    )
  }
  if (state.hasMore === false) {
    return (
      <div className="flex items-center gap-3 py-2 text-[12px] text-faint" data-testid="history-start">
        <span className="h-px flex-1 bg-border" />
        대화의 시작
        <span className="h-px flex-1 bg-border" />
      </div>
    )
  }
  return (
    <div className="flex justify-center">
      <button
        type="button"
        onClick={onLoad}
        data-testid="history-more"
        className="inline-flex min-h-11 items-center rounded-full px-4 text-[13px] font-medium text-accent hover:bg-accent-soft"
      >
        {state.historyError ? '불러오지 못했어요 · 다시 시도' : '이전 대화 불러오기'}
      </button>
    </div>
  )
}

function Item({ item, state, sessionId }: { item: ChatItem; state: CmuxChatState; sessionId: string }) {
  if (item.kind === 'media') return <MediaBubble sessionId={sessionId} item={item} />
  if (item.kind === 'file') return <FileChip sessionId={sessionId} item={item} />
  if (item.kind === 'tool') {
    const call = state.tools[item.callId]
    // An Agent call whose result named the subagent: its own chat opens from here (not inside a subagent view).
    const agentId = sessionId.includes('.agent.') ? undefined : state.agents?.[item.callId]
    return call ? (
      <div className="lg:mr-12">
        <ToolCallCard call={call} />
        {agentId && (
          <Link
            to={subagentPath(sessionId, agentId)}
            data-testid="open-subagent"
            className="mt-1 inline-flex min-h-11 items-center gap-1 rounded-md px-2 text-[13px] font-medium text-accent hover:bg-accent-soft lg:min-h-8"
          >
            서브에이전트 대화 보기 →
          </Link>
        )}
      </div>
    ) : null
  }
  const user = item.role === 'user'
  return (
    <div className={cx('flex flex-col', user ? 'items-end pl-10' : 'items-start pr-6 lg:pr-12')} data-testid={`bubble-${item.role}`}>
      <div
        className={cx(
          'max-w-full min-w-0 rounded-2xl px-3.5 py-2.5',
          user ? 'rounded-br-md bg-accent text-accent-fg' : 'rounded-bl-md border border-border bg-surface',
        )}
      >
        {user ? <UserText text={item.text} sessionId={sessionId} /> : <MessageText text={item.text} />}
      </div>
      {(item.ts || item.via === 'cmux') && (
        <div className="mt-1 flex items-center gap-1.5 px-1 text-[11px] text-faint">
          {item.via === 'cmux' && (
            <span data-testid="cmux-via" className="min-w-0 truncate">
              {sentBy(item.from)}
            </span>
          )}
          {item.via === 'cmux' && item.ts && <span aria-hidden>·</span>}
          {item.ts && <time className="font-mono tabular-nums">{clockTime(item.ts)}</time>}
        </div>
      )}
    </div>
  )
}

/**
 * A user message: Markdown text, then the files of its "첨부:" block. Files sent from this
 * screen show their local thumbnail (tap: full-screen viewer); others, or after a reload, a chip.
 */
function UserText({ text, sessionId }: { text: string; sessionId: string }) {
  const { text: body, chips } = splitAttachments(text)
  return (
    <>
      {body && <MessageText text={body} />}
      {chips.length > 0 && (
        <div className={cx('flex flex-wrap justify-end gap-1.5', body && 'mt-2')} data-testid="bubble-attachments">
          {chips.map((c) => {
            const preview = previewOf(sessionId, c.path)
            return (
              <MediaThumb
                key={c.path}
                src={preview?.url}
                kind={c.kind}
                name={c.name}
                caption={c.kind === 'video' && c.frames ? `프레임 ${c.frames}장` : undefined}
              />
            )
          })}
        </div>
      )}
    </>
  )
}

/** Caption for a message sent with `cmux agent message`. */
export const sentBy = (from?: string) => (!from || from === CONSOLE_SENDER ? '콘솔에서 보냄' : `${from}에서 보냄`)

/** A message sent from this console that the transcript does not show yet. */
function PendingBubble({ p, sessionId, onDismiss }: { p: PendingMessage; sessionId: string; onDismiss: (p: PendingMessage) => void }) {
  const { retry } = useSendCmux(sessionId)
  const failed = p.status === 'failed'
  // A queued bubble that waits long may be hidden locally (the message itself is not recalled).
  const now = useNow(30_000, p.status === 'queued')
  const staleQueued = p.status === 'queued' && now - p.createdAt >= STALE_QUEUED_MS
  return (
    <div className="flex flex-col items-end pl-10" data-testid="bubble-pending" data-status={p.status}>
      <div
        className={cx(
          'max-w-full rounded-2xl rounded-br-md px-3.5 py-2.5',
          failed ? 'border border-fail/40 bg-fail-soft text-fg' : 'bg-accent text-accent-fg',
          p.status === 'sending' && 'opacity-70',
        )}
      >
        <UserText text={p.text} sessionId={sessionId} />
      </div>
      <div className="mt-1 flex max-w-full items-center gap-1.5 px-1 text-[11px]" role="status" data-testid="pending-status">
        {p.status === 'sending' && (
          <span className="h-2.5 w-2.5 shrink-0 animate-spin rounded-full border-[1.5px] border-border-strong border-t-accent" />
        )}
        {p.status === 'queued' && <HourglassIcon size={12} className="shrink-0 text-muted" />}
        {p.status === 'delivered' && <CheckIcon size={12} className="shrink-0 text-ok" />}
        <span className={cx('shrink-0', failed ? 'font-medium text-fail' : 'text-muted')}>{STATUS_TEXT[p.status]}</span>
        {failed && p.error && <span className="min-w-0 truncate text-faint">· {p.error}</span>}
      </div>
      {failed && (
        <div className="-mr-2 flex items-center">
          <button
            type="button"
            onClick={() => void retry(p.localId)}
            data-testid="pending-retry"
            className="inline-flex min-h-11 items-center rounded-md px-3 text-[13px] font-medium text-accent underline underline-offset-2"
          >
            다시 보내기
          </button>
          <button
            type="button"
            onClick={() => onDismiss(p)}
            aria-label="실패한 메시지 지우기"
            data-testid="pending-dismiss"
            className="inline-flex h-11 w-11 items-center justify-center rounded-md text-muted hover:bg-surface-2 hover:text-fg"
          >
            <XIcon size={16} />
          </button>
        </div>
      )}
      {staleQueued && (
        <button
          type="button"
          onClick={() => onDismiss(p)}
          data-testid="pending-hide"
          title="이 기기의 목록에서만 숨깁니다. 메시지는 취소되지 않습니다."
          className="-mr-2 inline-flex min-h-11 items-center gap-1 rounded-md px-3 text-[12.5px] text-muted hover:text-fg"
        >
          <XIcon size={13} />
          목록에서 지우기 <span className="text-faint">(이 기기에서만)</span>
        </button>
      )}
    </div>
  )
}

/** "지웠습니다 · 되돌리기" for 4 s after a bubble was dismissed. */
function UndoToast({ onUndo }: { onUndo: () => void }) {
  return (
    <div
      role="status"
      data-testid="undo-toast"
      className="pointer-events-auto absolute bottom-3 left-1/2 z-10 inline-flex min-h-11 -translate-x-1/2 items-center gap-3 rounded-full bg-fg py-1 pr-1.5 pl-4 text-[13.5px] text-bg shadow-lg shadow-black/20"
    >
      <span className="whitespace-nowrap">메시지를 목록에서 지웠습니다</span>
      <button
        type="button"
        onClick={onUndo}
        data-testid="undo-dismiss"
        className="inline-flex min-h-11 items-center rounded-full px-3 font-semibold underline underline-offset-2"
      >
        되돌리기
      </button>
    </div>
  )
}
