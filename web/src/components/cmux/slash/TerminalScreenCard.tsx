import { useEffect, useRef, useState } from 'react'
import { useApi } from '../../../api/ApiContext'
import { errorText } from '../../../api/ConsoleApi'
import { clockTime, cx } from '../../../lib/format'
import { isStepUpCancelled, useStepUp } from '../../../state/StepUpContext'
import { ExpandIcon, TerminalIcon, XIcon } from '../../icons'
import { screenStore, useScreenCard, type ScreenStore } from './screenStore'

/**
 * "터미널 화면": what an interactive command (/status, /model …) drew in the terminal, since it
 * writes nothing to the transcript. 새로고침 reads the screen again, 닫기 (Esc) presses Esc on that
 * session's surface, 화면 확대 opens it full screen. Picking in a picker stays at the Mac.
 */
export function TerminalScreenCard({ sessionId, store = screenStore }: { sessionId: string; store?: ScreenStore }) {
  const card = useScreenCard(sessionId, store)
  const api = useApi()
  const { guard } = useStepUp()
  const [busy, setBusy] = useState<'refresh' | 'escape' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [full, setFull] = useState(false)

  if (!card) return null

  const act = async (kind: 'refresh' | 'escape') => {
    setBusy(kind)
    setError(null)
    try {
      const r = await guard(() => (kind === 'refresh' ? api.readCmuxScreen(sessionId) : api.sendCmuxKey(sessionId, 'escape')))
      store.update(sessionId, r.screen, r.screenAt)
    } catch (e) {
      if (!isStepUpCancelled(e)) setError(errorText(e, kind === 'refresh' ? '화면을 읽지 못했습니다.' : 'Esc를 보내지 못했습니다.'))
    } finally {
      setBusy(null)
    }
  }

  const button = 'inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-[13px] font-medium disabled:opacity-50'
  return (
    <section className="min-w-0 overflow-hidden rounded-xl border border-border-strong bg-surface lg:mr-12" data-testid="screen-card" aria-label="터미널 화면">
      <header className="flex items-center gap-2 border-b border-border py-1 pr-1 pl-3">
        <TerminalIcon size={15} className="shrink-0 text-muted" />
        <span className="shrink-0 text-[13px] font-semibold">터미널 화면</span>
        <span className="min-w-0 truncate font-mono text-[12px] text-muted">/{card.command}</span>
        <time className="ml-auto shrink-0 font-mono text-[11.5px] text-faint tabular-nums" dateTime={card.at} data-testid="screen-at">
          {clockTime(card.at)}
        </time>
        <button
          type="button"
          onClick={() => store.remove(sessionId)}
          aria-label="카드 닫기"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted"
        >
          <XIcon size={16} />
        </button>
      </header>
      <ScreenText text={card.screen} className="max-h-80 bg-bg px-3 py-2.5" />
      <p className="border-t border-border px-3 pt-2 text-[12px] text-muted">선택은 Mac에서 해 주세요. 여기서는 화면을 보고 Esc로 닫을 수 있어요.</p>
      {error && (
        <p className="px-3 pt-1 text-[12.5px] text-fail" role="alert" data-testid="screen-error">
          {error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-1 px-1.5 pt-0.5 pb-1">
        <button type="button" onClick={() => void act('refresh')} disabled={busy !== null} className={cx(button, 'text-accent')} data-testid="screen-refresh">
          {busy === 'refresh' && <Spinner />}새로고침
        </button>
        <button type="button" onClick={() => void act('escape')} disabled={busy !== null} className={cx(button, 'text-fg')} data-testid="screen-escape">
          {busy === 'escape' && <Spinner />}닫기 (Esc)
        </button>
        <button type="button" onClick={() => setFull(true)} className={cx(button, 'ml-auto text-muted')} data-testid="screen-expand">
          <ExpandIcon size={15} />
          화면 확대
        </button>
      </div>
      {full && <ScreenViewer title={`/${card.command}`} text={card.screen} at={card.at} onClose={() => setFull(false)} />}
    </section>
  )
}

const Spinner = () => <span className="h-3 w-3 animate-spin rounded-full border-[1.5px] border-border-strong border-t-accent" />

/** Monospace screen text: lines never wrap, the box scrolls sideways inside itself. */
function ScreenText({ text, className }: { text: string; className?: string }) {
  return (
    <pre
      className={cx('overflow-auto overscroll-contain font-mono text-[12px] leading-[1.45] whitespace-pre text-fg', className)}
      data-testid="screen-text"
      tabIndex={0}
    >
      {text || ' '}
    </pre>
  )
}

/** Full-screen view of the screen text (Esc or ✕ closes it; it does not touch the Mac). */
function ScreenViewer({ title, text, at, onClose }: { title: string; text: string; at: string; onClose: () => void }) {
  const close = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    close.current?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-[70] flex flex-col bg-bg" role="dialog" aria-modal="true" aria-label={`터미널 화면 ${title}`} data-testid="screen-viewer">
      <div className="pt-safe flex items-center gap-2 border-b border-border px-2">
        <TerminalIcon size={16} className="ml-2 shrink-0 text-muted" />
        <p className="min-w-0 flex-1 truncate font-mono text-[13px]">
          {title} <span className="text-faint">· {clockTime(at)}</span>
        </p>
        <button ref={close} type="button" onClick={onClose} aria-label="닫기" className="inline-flex h-11 w-11 items-center justify-center rounded-lg">
          <XIcon size={20} />
        </button>
      </div>
      <ScreenText text={text} className="pb-safe min-h-0 flex-1 px-4 py-3 text-[13px]" />
    </div>
  )
}
