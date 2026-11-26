import { useCallback, useEffect, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react'
import { useApi } from '../../../api/ApiContext'
import { ApiError, errorText, isStepUpRequired } from '../../../api/ConsoleApi'
import type { SessionKey } from '../../../api/types'
import { clockTime, cx } from '../../../lib/format'
import { isStepUpCancelled, useStepUp } from '../../../state/StepUpContext'
import { ExpandIcon, TerminalIcon, XIcon } from '../../icons'
import { detectPanel } from './panel'
import { screenStore, useScreenCard, type ScreenStore } from './screenStore'

/** While a panel is open and the card shows, the screen is read again this often. */
export const AUTO_REFRESH_MS = 2000
/** Auto refresh stops after this long without a key or a refresh from the user. */
export const AUTO_IDLE_MS = 5 * 60_000
/** Enter needs a second tap within this long. */
export const ENTER_CONFIRM_MS = 3000

const KEY_LABEL: Record<SessionKey, string> = {
  left: '←',
  right: '→',
  up: '↑',
  down: '↓',
  tab: 'Tab',
  escape: '패널 닫기 (Esc)',
  enter: 'Enter (선택)',
}
const ARIA: Partial<Record<SessionKey, string>> = { left: '왼쪽 (←)', right: '오른쪽 (→)', up: '위 (↑)', down: '아래 (↓)' }
const SHORTCUT: Record<string, SessionKey> = { ArrowLeft: 'left', ArrowRight: 'right', ArrowUp: 'up', ArrowDown: 'down', Escape: 'escape' }

/**
 * "터미널 화면": what an interactive command (/status, /model …) drew in the terminal, since it
 * writes nothing to the transcript. While the screen shows a panel or picker, a keypad sends
 * ←→↑↓, Tab, Esc and (after a second tap) Enter to that session's surface, the screen is read
 * again every 2 s, and a banner says the chat is paused (Claude Code holds updates while a panel
 * is open). Console memory only; not part of the transcript.
 */
export function TerminalScreenCard({ sessionId, store = screenStore }: { sessionId: string; store?: ScreenStore }) {
  const card = useScreenCard(sessionId, store)
  const api = useApi()
  const { guard } = useStepUp()
  const [busy, setBusy] = useState<SessionKey | 'refresh' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [full, setFull] = useState(false)
  const [manualPad, setManualPad] = useState<boolean | null>(null)
  const [enterArmed, setEnterArmed] = useState(false)
  const [askHide, setAskHide] = useState(false)
  const [autoStopped, setAutoStopped] = useState(false)
  const lastActive = useRef(Date.now())

  const panel = !!card && detectPanel(card.screen)
  const showPad = manualPad ?? panel
  const visible = !!card && !card.hidden

  // Enter's second tap must come within ENTER_CONFIRM_MS.
  useEffect(() => {
    if (!enterArmed) return
    const t = setTimeout(() => setEnterArmed(false), ENTER_CONFIRM_MS)
    return () => clearTimeout(t)
  }, [enterArmed])

  // Auto refresh: panel open, card shown, page visible, the user active within AUTO_IDLE_MS.
  // No step-up prompt from here: an expired step-up just stops it.
  const autoOn = visible && panel && !autoStopped
  useEffect(() => {
    if (!autoOn) return
    let stop = false
    let timer: ReturnType<typeof setTimeout>
    const tick = async () => {
      if (stop) return
      if (Date.now() - lastActive.current > AUTO_IDLE_MS) {
        setAutoStopped(true)
        return
      }
      if (typeof document === 'undefined' || document.visibilityState !== 'hidden') {
        try {
          const r = await api.readCmuxScreen(sessionId)
          if (!stop) store.update(sessionId, r.screen, r.screenAt)
        } catch (e) {
          if (isStepUpRequired(e) || (e instanceof ApiError && e.status === 403)) {
            if (!stop) setAutoStopped(true)
            return
          }
        }
      }
      if (!stop) timer = setTimeout(() => void tick(), AUTO_REFRESH_MS)
    }
    timer = setTimeout(() => void tick(), AUTO_REFRESH_MS)
    return () => {
      stop = true
      clearTimeout(timer)
    }
  }, [autoOn, api, sessionId, store])

  const touch = () => {
    lastActive.current = Date.now()
    setAutoStopped(false)
  }

  const run = useCallback(
    async (kind: SessionKey | 'refresh'): Promise<string | null> => {
      setBusy(kind)
      setError(null)
      try {
        const r = await guard(() => (kind === 'refresh' ? api.readCmuxScreen(sessionId) : api.sendCmuxKey(sessionId, kind)))
        store.update(sessionId, r.screen, r.screenAt)
        return r.screen
      } catch (e) {
        if (!isStepUpCancelled(e)) {
          const rate = e instanceof ApiError && e.code === 'rate_limited'
          setError(rate ? '키를 너무 빨리 보냈어요. 잠시 뒤 다시 눌러 주세요.' : errorText(e, kind === 'refresh' ? '화면을 읽지 못했습니다.' : '키를 보내지 못했습니다.'))
        }
        return null
      } finally {
        setBusy(null)
      }
    },
    [api, guard, sessionId, store],
  )

  if (!card || card.hidden) return null

  const press = (key: SessionKey) => {
    touch()
    if (key === 'enter' && !enterArmed) {
      setEnterArmed(true)
      return
    }
    setEnterArmed(false)
    void run(key)
  }

  const hide = () => {
    if (panel) setAskHide(true)
    else store.remove(sessionId)
  }

  const closeAndHide = async () => {
    const screen = await run('escape')
    if (screen === null) return // the error shows; the card stays
    setAskHide(false)
    if (detectPanel(screen)) store.setHidden(sessionId, true)
    else store.remove(sessionId)
  }

  // Desktop: arrows, Esc and Enter go to the panel while the card has focus (and the keypad shows).
  const onKeyDown = (e: ReactKeyboardEvent<HTMLElement>) => {
    if (!showPad || busy || full || askHide || e.metaKey || e.ctrlKey || e.altKey) return
    const key = SHORTCUT[e.key] ?? (e.key === 'Enter' && !(e.target instanceof HTMLButtonElement) ? 'enter' : undefined)
    if (!key) return
    e.preventDefault()
    press(key)
  }

  const padButton = (key: SessionKey, extra = '') => (
    <button
      key={key}
      type="button"
      onClick={() => press(key)}
      disabled={busy !== null}
      aria-label={key === 'enter' && enterArmed ? '한 번 더 눌러 확정' : ARIA[key]}
      data-testid={`key-${key}`}
      className={cx(
        'inline-flex min-h-11 min-w-11 items-center justify-center gap-1.5 rounded-lg border px-2 text-[14px] font-medium select-none active:translate-y-px disabled:opacity-50',
        key === 'enter' && enterArmed ? 'border-accent bg-accent text-accent-fg' : 'border-border-strong bg-bg text-fg',
        extra,
      )}
    >
      {busy === key && <Spinner />}
      {key === 'enter' && enterArmed ? '한 번 더 눌러 확정' : KEY_LABEL[key]}
    </button>
  )

  const button = 'inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-[13px] font-medium disabled:opacity-50'
  return (
    <section
      className="min-w-0 overflow-hidden rounded-xl border border-border-strong bg-surface outline-none focus-within:ring-2 focus-within:ring-accent/25 lg:mr-12"
      data-testid="screen-card"
      data-panel={panel ? 'open' : 'closed'}
      aria-label="터미널 화면"
      onKeyDown={onKeyDown}
    >
      <header className="flex items-center gap-2 border-b border-border py-1 pr-1 pl-3">
        <TerminalIcon size={15} className="shrink-0 text-muted" />
        <span className="shrink-0 text-[13px] font-semibold">터미널 화면</span>
        <span className="min-w-0 truncate font-mono text-[12px] text-muted">/{card.command}</span>
        <time className="ml-auto shrink-0 font-mono text-[11.5px] text-faint tabular-nums" dateTime={card.at} data-testid="screen-at">
          {clockTime(card.at)}
        </time>
        <button
          type="button"
          onClick={hide}
          aria-label="카드 숨기기"
          title="카드 숨기기"
          data-testid="screen-hide"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-lg text-muted"
        >
          <XIcon size={16} />
        </button>
      </header>
      {panel && (
        <div className="flex items-center gap-2 border-b border-warn/30 bg-warn/10 px-3 py-1.5 text-[12.5px]" role="status" data-testid="panel-banner">
          <span className="h-2 w-2 shrink-0 rounded-full bg-warn" aria-hidden />
          <span className="font-semibold text-fg">패널 열림 · 채팅 갱신 멈춤</span>
          <span className="min-w-0 truncate text-muted">
            {autoStopped ? '· 자동 새로고침 멈춤' : '· 2초마다 화면을 새로 읽어요'}
          </span>
        </div>
      )}
      <ScreenText text={card.screen} className="max-h-80 bg-bg px-3 py-2.5" />
      {showPad && (
        <div className="flex items-stretch gap-2 border-t border-border px-2 pt-2 pb-1" data-testid="keypad">
          <div className="grid shrink-0 grid-cols-3 gap-1.5">
            <span />
            {padButton('up')}
            <span />
            {padButton('left')}
            {padButton('down')}
            {padButton('right')}
          </div>
          <div className="flex min-w-0 flex-1 flex-col gap-1.5">
            {padButton('tab')}
            {padButton('escape')}
            {padButton('enter')}
          </div>
        </div>
      )}
      {askHide ? (
        <div className="flex flex-wrap items-center gap-1 border-t border-border px-3 py-1.5" role="alertdialog" aria-label="터미널 패널도 닫을까요?" data-testid="hide-ask">
          <span className="mr-auto text-[13px] font-medium">터미널 패널도 닫을까요?</span>
          <button type="button" onClick={() => void closeAndHide()} disabled={busy !== null} className={cx(button, 'text-accent')} data-testid="hide-close-panel">
            {busy === 'escape' && <Spinner />}닫기
          </button>
          <button
            type="button"
            onClick={() => {
              setAskHide(false)
              store.setHidden(sessionId, true)
            }}
            className={cx(button, 'text-muted')}
            data-testid="hide-only"
          >
            그냥 숨기기
          </button>
        </div>
      ) : (
        <p className="px-3 pt-2 text-[12px] text-muted">
          {showPad ? '←→로 탭을 바꾸고 ↑↓로 고른 뒤 Enter를 두 번 눌러 확정해요.' : '선택은 Mac에서 해 주세요. 여기서는 화면을 보고 Esc로 닫을 수 있어요.'}
        </p>
      )}
      {error && (
        <p className="px-3 pt-1 text-[12.5px] text-fail" role="alert" data-testid="screen-error">
          {error}
        </p>
      )}
      <div className="flex flex-wrap items-center gap-1 px-1.5 pt-0.5 pb-1">
        <button
          type="button"
          onClick={() => {
            touch()
            void run('refresh')
          }}
          disabled={busy !== null}
          className={cx(button, 'text-accent')}
          data-testid="screen-refresh"
        >
          {busy === 'refresh' && <Spinner />}새로고침
        </button>
        {!showPad && (
          <button type="button" onClick={() => press('escape')} disabled={busy !== null} className={cx(button, 'text-fg')} data-testid="screen-escape">
            {busy === 'escape' && <Spinner />}닫기 (Esc)
          </button>
        )}
        <button
          type="button"
          onClick={() => setManualPad(!showPad)}
          aria-pressed={showPad}
          className={cx(button, 'text-muted')}
          data-testid="keypad-toggle"
        >
          {showPad ? '키패드 숨기기' : '키패드'}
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

/** Above the composer while a panel is open: why the chat stopped, and a way back to the card. */
export function PanelNotice({ sessionId, store = screenStore }: { sessionId: string; store?: ScreenStore }) {
  const card = useScreenCard(sessionId, store)
  if (!card || !detectPanel(card.screen)) return null
  const show = () => {
    store.setHidden(sessionId, false)
    requestAnimationFrame(() => document.querySelector('[data-testid="screen-card"]')?.scrollIntoView?.({ block: 'nearest' }))
  }
  return (
    <div className="mb-1.5 flex items-center gap-2 rounded-lg border border-warn/30 bg-warn/10 pl-3 text-[12.5px]" role="status" data-testid="panel-notice">
      <span className="h-2 w-2 shrink-0 rounded-full bg-warn" aria-hidden />
      <span className="min-w-0 flex-1 truncate">
        <span className="font-semibold">패널 열림 · 채팅 갱신 멈춤</span>
        <span className="text-muted"> · 터미널 패널을 닫으면 다시 흘러요</span>
      </span>
      <button type="button" onClick={show} className="inline-flex min-h-11 shrink-0 items-center rounded-md px-3 font-medium text-accent" data-testid="panel-notice-show">
        {card.hidden ? '화면 보기' : '키패드로'}
      </button>
    </div>
  )
}
