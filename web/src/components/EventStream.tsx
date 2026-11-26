import { useEffect, useRef, type ReactNode } from 'react'
import { clockTime, cx, PHASE_LABEL } from '../lib/format'
import type { SensorView, SprintViewState, StreamItem } from '../state/sprintReducer'
import { HandoffMarker } from './HandoffMarker'
import { ShieldIcon } from './icons'
import { SensorList } from './SensorList'
import { ToolCallCard } from './ToolCallCard'
import { StatusBadge } from './ui'

type Block =
  | { key: string; kind: 'item'; item: StreamItem }
  | { key: string; kind: 'sensors'; sensors: SensorView[] }

/** Groups runs of sensor items into one block. */
function toBlocks(state: SprintViewState): Block[] {
  const blocks: Block[] = []
  for (const item of state.items) {
    if (item.kind === 'sensor') {
      const sensor = state.sensors[item.index]
      const last = blocks[blocks.length - 1]
      if (last?.kind === 'sensors') last.sensors.push(sensor)
      else blocks.push({ key: `s${item.seq}`, kind: 'sensors', sensors: [sensor] })
      continue
    }
    blocks.push({ key: `i${item.seq}`, kind: 'item', item })
  }
  return blocks
}

export function EventStream({ state, follow = true }: { state: SprintViewState; follow?: boolean }) {
  const endRef = useRef<HTMLDivElement>(null)
  const atEnd = useRef(true)

  useEffect(() => {
    const el = endRef.current
    if (!el || typeof IntersectionObserver === 'undefined') return
    const io = new IntersectionObserver(([entry]) => (atEnd.current = entry.isIntersecting), {
      rootMargin: '0px 0px 160px 0px',
    })
    io.observe(el)
    return () => io.disconnect()
  }, [])

  useEffect(() => {
    if (!follow || !atEnd.current || state.state !== 'running') return
    endRef.current?.scrollIntoView?.({ block: 'end' })
  }, [state.items.length, follow, state.state])

  if (state.items.length === 0) {
    return (
      <div className="flex items-center gap-2 py-6 text-sm text-muted" role="status">
        <span className="h-3 w-3 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
        이벤트를 기다리는 중
      </div>
    )
  }

  return (
    <div className="space-y-2.5" data-testid="event-stream" aria-live="polite" aria-relevant="additions">
      {toBlocks(state).map((b) =>
        b.kind === 'sensors' ? (
          <SensorList key={b.key} sensors={b.sensors} />
        ) : (
          <StreamItemView key={b.key} item={b.item} state={state} />
        ),
      )}
      <div ref={endRef} className="h-px" />
    </div>
  )
}

function Time({ ts }: { ts: string }) {
  return <time className="shrink-0 font-mono text-[11px] text-faint tabular-nums">{clockTime(ts)}</time>
}

function StreamItemView({ item, state }: { item: StreamItem; state: SprintViewState }): ReactNode {
  switch (item.kind) {
    case 'phase':
      return (
        <div className="flex items-center gap-2 pt-3 pb-0.5 text-xs text-muted" data-testid="phase-marker">
          <span className="font-mono text-faint">#{item.attempt}</span>
          <span className="font-semibold text-fg">{PHASE_LABEL[item.phase]}</span>
          <span className="font-mono text-faint">{item.phase}</span>
          <span className="h-px flex-1 bg-border" />
          <Time ts={item.ts} />
        </div>
      )
    case 'message':
      return (
        <div className="rounded-xl rounded-tl-sm border border-border bg-surface px-3.5 py-2.5" data-testid="message">
          <p className="text-[15px] leading-relaxed wrap-anywhere">{item.text}</p>
        </div>
      )
    case 'tool': {
      const call = state.tools[item.callId]
      return call ? <ToolCallCard call={call} /> : null
    }
    case 'permission': {
      const ask = state.asks[item.askId]
      if (!ask) return null
      const r = ask.resolved
      return (
        <div
          className={cx(
            'flex items-start gap-2.5 rounded-lg border px-3 py-2.5',
            r ? 'border-border bg-surface' : 'border-accent bg-accent-soft',
          )}
          data-testid="permission-item"
        >
          <ShieldIcon size={16} className={cx('mt-0.5 shrink-0', r ? 'text-muted' : 'text-accent')} />
          <div className="min-w-0 flex-1">
            <p className="text-sm">
              <span className="font-medium">권한 요청</span>{' '}
              <span className="font-mono text-[12.5px] text-muted">{ask.tool}</span>
            </p>
            <p className="font-mono text-[12.5px] wrap-anywhere">{ask.argsPreview}</p>
          </div>
          <span
            className={cx(
              'shrink-0 text-xs font-medium',
              !r && 'text-accent',
              r?.decision === 'allow' && 'text-ok',
              r?.decision === 'deny' && 'text-fail',
            )}
          >
            {!r ? '대기 중' : `${r.decision === 'allow' ? '승인' : '거부'} · ${BY_LABEL[r.by]}`}
          </span>
        </div>
      )
    }
    case 'handoff':
      return <HandoffMarker count={item.count} />
    case 'done':
      return (
        <div
          className="mt-2 flex flex-wrap items-center gap-2 rounded-lg border border-border bg-surface px-3 py-2.5"
          data-testid="done-marker"
        >
          <StatusBadge state={item.state} />
          <span className="min-w-0 flex-1 font-mono text-[12.5px] text-muted wrap-anywhere">{item.stopReason}</span>
          <Time ts={item.ts} />
        </div>
      )
    case 'sensor':
      return null
  }
}

const BY_LABEL = { user: '사용자', policy: '정책', timeout: '시간 초과' } as const
