import { SplitIcon } from './icons'

export function HandoffMarker({ count }: { count: number }) {
  return (
    <div role="separator" className="flex items-center gap-3 py-1 text-xs text-muted" data-testid="handoff">
      <span className="h-px flex-1 bg-border-strong" />
      <span className="inline-flex items-center gap-1.5 rounded-full border border-border-strong bg-surface px-2.5 py-1 font-mono">
        <SplitIcon size={14} />
        컨텍스트 handoff #{count}
      </span>
      <span className="h-px flex-1 bg-border-strong" />
    </div>
  )
}
