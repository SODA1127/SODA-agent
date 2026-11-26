import { useEffect, useRef } from 'react'
import { useMatch } from 'react-router'
import { useIsDesktop } from '../../hooks/useMediaQuery'
import { cx } from '../../lib/format'
import { ShieldIcon, XIcon } from '../icons'
import { usePermissions } from './PermissionContext'
import { PermissionPanel } from './PermissionPanel'

/** Mobile: bottom sheet with large buttons. Opens by itself on the asking sprint's page. */
export function PermissionSheet() {
  const { queue, decide, busyAskId, error, sheetOpen, setSheetOpen } = usePermissions()
  const head = queue[0]
  const onSessionPage = useMatch('/sprints/:sprintId')
  const sessionSprintId = onSessionPage?.params.sprintId
  const cmuxMatch = useMatch('/cmux/:sessionId')
  const cmuxSessionId = cmuxMatch && cmuxMatch.params.sessionId !== 'new' ? cmuxMatch.params.sessionId : undefined
  const autoOpened = useRef(new Set<string>())
  const panelRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    // Opens by itself on the asking sprint's page or the asking cmux session's chat.
    const ask = queue.find(
      (a) => (sessionSprintId && a.sprintId === sessionSprintId) || (cmuxSessionId && a.kind === 'cmux' && a.sessionId === cmuxSessionId),
    )
    if (ask && !autoOpened.current.has(ask.askId)) {
      autoOpened.current.add(ask.askId)
      setSheetOpen(true)
    }
  }, [queue, sessionSprintId, cmuxSessionId, setSheetOpen])

  useEffect(() => {
    if (!sheetOpen) return
    panelRef.current?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && setSheetOpen(false)
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [sheetOpen, setSheetOpen])

  if (!head) return null

  if (!sheetOpen) {
    return (
      <button
        type="button"
        onClick={() => setSheetOpen(true)}
        data-testid="permission-pill"
        className={cx(
          'fixed left-1/2 z-30 inline-flex min-h-11 -translate-x-1/2 items-center gap-2 rounded-full border border-accent bg-surface px-4 text-sm font-medium text-accent shadow-lg',
          sessionSprintId
            ? 'bottom-[calc(84px+env(safe-area-inset-bottom))]'
            : cmuxSessionId
              ? 'bottom-[calc(76px+env(safe-area-inset-bottom))]' // above the message composer
              : 'bottom-[calc(68px+env(safe-area-inset-bottom))]',
        )}
      >
        <ShieldIcon size={16} />
        권한 승인 대기 {queue.length}건
      </button>
    )
  }

  return (
    <div className="fixed inset-0 z-50 flex flex-col justify-end" role="dialog" aria-modal="true" aria-label="권한 승인">
      <button
        type="button"
        aria-label="닫기"
        className="absolute inset-0 bg-black/45"
        onClick={() => setSheetOpen(false)}
      />
      <div
        ref={panelRef}
        tabIndex={-1}
        className="animate-sheet-in pb-safe relative max-h-[88dvh] overflow-y-auto rounded-t-2xl border-t border-border bg-surface shadow-2xl outline-none"
      >
        <div className="mx-auto mt-2 h-1 w-10 rounded-full bg-border-strong" aria-hidden="true" />
        <div className="flex justify-end px-2">
          <button
            type="button"
            onClick={() => setSheetOpen(false)}
            className="inline-flex h-11 items-center gap-1 rounded-lg px-3 text-sm text-muted hover:bg-surface-2"
          >
            나중에
            <XIcon size={16} />
          </button>
        </div>
        <div className="px-5 pb-5">
          <PermissionPanel
            ask={head}
            position={1}
            total={queue.length}
            busy={busyAskId === head.askId}
            error={error}
            onDecide={(d) => decide(head.askId, d)}
            showSprintLink={head.kind === 'cmux' ? head.sessionId !== cmuxSessionId : sessionSprintId !== head.sprintId}
            large
          />
        </div>
      </div>
    </div>
  )
}

/** The ask to show first: this sprint's own ask, otherwise the oldest in the queue. */
function pickAsk<T extends { sprintId?: string }>(queue: T[], sprintId?: string): T | undefined {
  return (sprintId && queue.find((a) => a.sprintId === sprintId)) || queue[0]
}

/**
 * Desktop: card pinned above the stream on a session page (its own ask first,
 * otherwise the queue head with a link), or floating bottom-right elsewhere.
 */
export function PermissionCard({ sprintId, floating }: { sprintId?: string; floating?: boolean }) {
  const { queue, decide, busyAskId, error } = usePermissions()
  const head = pickAsk(queue, sprintId)
  const cmuxMatch = useMatch('/cmux/:sessionId')
  // On a cmux chat the composer sits at the bottom: float above it.
  const aboveComposer = !!cmuxMatch && cmuxMatch.params.sessionId !== 'new'
  if (!head) return null
  return (
    <div
      data-testid={floating ? 'permission-float' : 'permission-card'}
      className={cx(
        'rounded-xl border border-accent bg-surface p-4 shadow-lg',
        floating && 'animate-sheet-in fixed right-6 z-40 max-h-[calc(100dvh-48px)] w-[400px] overflow-y-auto',
        floating && (aboveComposer ? 'bottom-24' : 'bottom-6'),
      )}
    >
      <PermissionPanel
        ask={head}
        position={queue.indexOf(head) + 1}
        total={queue.length}
        busy={busyAskId === head.askId}
        error={error}
        onDecide={(d) => decide(head.askId, d)}
        showShortcuts
        showSprintLink={floating || head.kind === 'cmux' || head.sprintId !== sprintId}
      />
    </div>
  )
}

/** Global placement + `A`/`D` shortcuts on desktop. */
export function PermissionDock() {
  const isDesktop = useIsDesktop()
  const { queue, decide, busyAskId } = usePermissions()
  const match = useMatch('/sprints/:sprintId')
  const sessionSprintId = match?.params.sprintId
  // A session page pins the card above its stream itself.
  const pinnedHere = !!sessionSprintId
  const target = pickAsk(queue, sessionSprintId)

  useEffect(() => {
    if (!isDesktop || !target) return
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.repeat) return
      const el = e.target as HTMLElement | null
      if (el && (el.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName))) return
      if (busyAskId === target.askId) return
      const key = e.key.toLowerCase()
      if (key === 'a') decide(target.askId, 'allow')
      else if (key === 'd') decide(target.askId, 'deny')
      else return
      e.preventDefault()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [isDesktop, target, decide, busyAskId])

  if (!isDesktop) return <PermissionSheet />
  if (pinnedHere) return null
  return <PermissionCard floating />
}
