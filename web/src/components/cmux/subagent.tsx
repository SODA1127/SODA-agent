import { useLocation } from 'react-router'
import type { CmuxTask } from '../../api/types'
import { cx } from '../../lib/format'
import { useCmuxStream } from '../../state/useCmuxStream'
import { CheckIcon, EyeIcon, XIcon } from '../icons'

/**
 * A subagent's transcript opens as a view-only sub-session of its parent: the stream id is
 * `<sessionId>.agent.<agentId>` (worker/cmux/protocol.ts STREAM_ID_RE), the page `/cmux/<id>/agent/<agentId>`.
 */
export const subagentStreamId = (sessionId: string, agentId: string) => `${sessionId}.agent.${agentId}`
export const subagentPath = (sessionId: string, agentId: string) => `/cmux/${sessionId}/agent/${agentId}`
export const AGENT_ID_RE = /^[0-9a-f]{8,40}$/

export interface SubagentRef {
  parentId: string
  agentId: string
}

export interface SubagentInfo {
  description?: string
  subagentType?: string
  /** From the parent's tasks snapshot; undefined when the agent is not in it (finished long ago, foreground). */
  status?: CmuxTask['status']
}

/**
 * What the sub-session header shows. The running state comes from the parent's tasks snapshot, so the
 * parent stream is followed too (the hub usually serves it from memory). The description also comes from
 * the link that opened the page (router state), for agents the snapshot no longer lists.
 */
export function useSubagentInfo({ parentId, agentId }: SubagentRef): SubagentInfo {
  const { state } = useCmuxStream(parentId)
  const location = useLocation()
  const opened = (location.state ?? {}) as { description?: unknown; subagentType?: unknown }
  const task = state.tasks?.items.find((t) => t.agentId === agentId)
  return {
    description: task?.description ?? (typeof opened.description === 'string' ? opened.description : undefined),
    subagentType: task?.subagentType ?? (typeof opened.subagentType === 'string' ? opened.subagentType : undefined),
    status: task?.status,
  }
}

const STATUS: Record<CmuxTask['status'], { label: string; cls: string }> = {
  running: { label: '실행 중', cls: 'bg-run-soft text-run' },
  completed: { label: '완료', cls: 'bg-ok-soft text-ok' },
  failed: { label: '실패', cls: 'bg-fail-soft text-fail' },
  stopped: { label: '중단', cls: 'bg-cancel-soft text-cancel' },
}

export function SubagentStatusBadge({ status }: { status?: CmuxTask['status'] }) {
  if (!status) return null
  const s = STATUS[status]
  return (
    <span
      data-testid="subagent-status"
      data-status={status}
      className={cx('inline-flex h-5 shrink-0 items-center gap-1 rounded-md px-1.5 text-[11.5px] font-medium', s.cls)}
    >
      {status === 'running' && (
        <span aria-hidden className="h-2.5 w-2.5 animate-spin rounded-full border-[1.5px] border-current border-t-transparent" />
      )}
      {status === 'completed' && <CheckIcon size={12} />}
      {(status === 'failed' || status === 'stopped') && <XIcon size={12} />}
      {s.label}
    </span>
  )
}

export function SubagentSubtitle({ info, agentId }: { info: SubagentInfo; agentId: string }) {
  return (
    <span className="flex min-w-0 items-center gap-1.5">
      <span
        data-testid="subagent-chip"
        className="shrink-0 rounded-md border border-accent/30 bg-accent-soft px-1.5 py-px text-[11px] font-medium text-accent"
      >
        서브에이전트
      </span>
      <span className="min-w-0 truncate font-mono text-[12px]">{info.subagentType ? `${info.subagentType} · ${agentId.slice(0, 8)}` : agentId.slice(0, 8)}</span>
    </span>
  )
}

/** Footer of a sub-session: nothing can be sent to a subagent. */
export function SubagentFooter() {
  return (
    <footer className="pb-safe border-t border-border bg-surface/95" data-testid="view-only-subagent">
      <p className="flex min-h-11 items-center justify-center gap-2 px-4 text-[13px] text-muted">
        <EyeIcon size={16} className="shrink-0" />
        <span className="truncate">
          <span className="font-medium text-fg">보기 전용</span> · 서브에이전트
        </span>
      </p>
    </footer>
  )
}
