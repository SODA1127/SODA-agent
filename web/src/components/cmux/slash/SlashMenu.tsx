import { useEffect, useRef } from 'react'
import type { SlashEntry } from '../../../api/types'
import { useIsDesktop } from '../../../hooks/useMediaQuery'
import { cx } from '../../../lib/format'
import { CheckIcon, TerminalIcon, XIcon } from '../../icons'
import { SOURCE_LABEL } from './filter'
import type { SlashController } from './useSlashCommands'

/** Row height (two lines). The list shows at most 8 rows, then scrolls. */
const ROW_PX = 52
const MAX_ROWS = 8

const CHIP: Record<SlashEntry['source'], string> = {
  builtin: 'bg-surface-2 text-muted',
  user: 'bg-accent-soft text-accent',
  project: 'bg-ok-soft text-ok',
  plugin: 'bg-run-soft text-run',
}

/**
 * The `/` popover above the composer. Rows keep the focus in the textarea (pointerdown is
 * cancelled), so a tap chooses without closing the iOS keyboard.
 */
export function SlashMenu({ slash }: { slash: SlashController }) {
  const list = useRef<HTMLUListElement>(null)
  const isDesktop = useIsDesktop()
  const { open, items, active } = slash

  useEffect(() => {
    if (!open) return
    const el = list.current?.querySelector<HTMLElement>(`[data-index="${active}"]`)
    if (el && typeof el.scrollIntoView === 'function') el.scrollIntoView({ block: 'nearest' })
  }, [open, active])

  if (!open) return null
  return (
    <div className="absolute inset-x-0 bottom-full z-30" data-testid="slash-menu">
      <div className="mx-auto max-w-3xl px-3 pb-2 lg:px-8">
        <div className="overflow-hidden rounded-xl border border-border-strong bg-surface shadow-lg shadow-black/15">
          {(isDesktop || slash.loading) && (
            <div className="flex items-center justify-between gap-2 border-b border-border px-3 py-1.5 text-[11.5px] text-faint">
              {slash.loading ? (
                <span className="flex items-center gap-1.5" role="status" data-testid="slash-loading">
                  <span className="h-2.5 w-2.5 animate-spin rounded-full border-[1.5px] border-border-strong border-t-accent" />
                  명령 목록 불러오는 중…
                </span>
              ) : (
                <span>명령과 스킬 {items.length}개</span>
              )}
              {isDesktop && <span>↑↓ 이동 · Enter/Tab 넣기 · Esc 닫기</span>}
            </div>
          )}
          <ul
            ref={list}
            id={slash.listId}
            role="listbox"
            aria-label="명령과 스킬"
            className="overflow-y-auto overscroll-contain py-1"
            style={{ maxHeight: `min(${ROW_PX * MAX_ROWS + 8}px, calc(var(--vvh, 100dvh) * 0.5))` }}
          >
            {items.map((e, i) => (
              <li
                key={e.name}
                id={slash.optionId(i)}
                data-index={i}
                role="option"
                aria-selected={i === active}
                data-testid="slash-option"
                onPointerDown={(ev) => ev.preventDefault()}
                onMouseDown={(ev) => ev.preventDefault()}
                onMouseMove={() => i !== active && slash.hover(i)}
                onClick={() => slash.choose(e)}
                className={cx(
                  'flex cursor-pointer items-center gap-3 px-3 py-1.5',
                  i === active ? 'bg-accent-soft/70' : 'active:bg-surface-2',
                )}
                style={{ minHeight: ROW_PX }}
              >
                <div className="min-w-0 flex-1">
                  <div className="flex min-w-0 items-baseline gap-2">
                    <span className="truncate font-mono text-[14px] font-medium text-fg">/{e.name}</span>
                    {e.hint && <span className="hidden truncate font-mono text-[12px] text-faint sm:inline">{e.hint}</span>}
                  </div>
                  {e.description && <div className="truncate text-[12.5px] leading-snug text-muted">{e.description}</div>}
                </div>
                <span className={cx('shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium', CHIP[e.source])} data-testid="slash-source">
                  {SOURCE_LABEL[e.source]}
                </span>
              </li>
            ))}
          </ul>
        </div>
      </div>
    </div>
  )
}

/** "명령으로 실행" while a known command is typed; afterwards the send state (busy → retry). */
export function SlashBar({ slash }: { slash: SlashController }) {
  const { command, status } = slash
  if (command) {
    return (
      <div className="flex min-h-6 items-center gap-1.5 px-1 pb-1.5 text-[12px]" data-testid="slash-hint" role="status">
        <TerminalIcon size={14} className={cx('shrink-0', command.problem ? 'text-fail' : 'text-accent')} />
        {command.problem ? (
          <span className="text-fail">{command.problem}</span>
        ) : (
          <>
            <span className="shrink-0 font-medium text-accent">명령으로 실행</span>
            <span className="min-w-0 truncate text-faint">
              · 터미널 입력창에 입력돼요{command.entry.interactive && !command.args ? ' · Mac에서 선택 창이 열릴 수 있어요' : ''}
            </span>
          </>
        )}
      </div>
    )
  }
  if (!status) return null
  if (status.kind === 'sending' || status.kind === 'sent') {
    return (
      <div className="flex min-h-6 items-center gap-1.5 px-1 pb-1.5 text-[12px] text-muted" data-testid="slash-status" data-status={status.kind} role="status">
        {status.kind === 'sending' ? (
          <span className="h-2.5 w-2.5 shrink-0 animate-spin rounded-full border-[1.5px] border-border-strong border-t-accent" />
        ) : (
          <CheckIcon size={13} className="shrink-0 text-ok" />
        )}
        <span className="shrink-0">{status.kind === 'sending' ? '명령 보내는 중' : '명령을 보냈어요'}</span>
        <span className="min-w-0 truncate font-mono text-faint">· {status.text}</span>
      </div>
    )
  }
  return (
    <div
      className="mb-1.5 flex items-center gap-2 rounded-lg border border-fail/30 bg-fail-soft pl-3 text-[13px] text-fail"
      data-testid="slash-status"
      data-status={status.kind}
      role="alert"
    >
      <span className="min-w-0 flex-1 py-2">{status.error}</span>
      <button
        type="button"
        onClick={() => void slash.retry()}
        data-testid="slash-retry"
        className="inline-flex min-h-11 shrink-0 items-center rounded-md px-2 font-medium underline underline-offset-2"
      >
        다시 보내기
      </button>
      <button
        type="button"
        onClick={slash.dismissStatus}
        aria-label="닫기"
        className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-md text-fail/80"
      >
        <XIcon size={16} />
      </button>
    </div>
  )
}
