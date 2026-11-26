import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { useApi } from '../../api/ApiContext'
import { errorText } from '../../api/ConsoleApi'
import { MAX_MESSAGE_BYTES } from '../../api/types'
import { useIsDesktop } from '../../hooks/useMediaQuery'
import { cx } from '../../lib/format'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import { EyeIcon, SendIcon } from '../icons'

/** Lines the textarea grows to before it scrolls. */
const MAX_ROWS_PX = 168
const enc = new TextEncoder()

/**
 * Message box under a cmux chat. The text goes to the Mac runner, which hands it to the
 * session with `cmux agent message` (through the agent's hooks, not typed into the terminal).
 * Enter adds a line; Cmd/Ctrl+Enter or the button sends.
 */
export function Composer({ sessionId, blocked }: { sessionId: string; blocked?: string }) {
  const api = useApi()
  const { guard } = useStepUp()
  const isDesktop = useIsDesktop()
  const [text, setText] = useState('')
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<{ kind: 'ok' | 'error'; text: string } | null>(null)
  const area = useRef<HTMLTextAreaElement>(null)
  const bytes = enc.encode(text).byteLength
  const tooLong = bytes > MAX_MESSAGE_BYTES
  const canSend = !blocked && !busy && text.trim().length > 0 && !tooLong

  // Grow with the content up to MAX_ROWS_PX, then scroll inside.
  useLayoutEffect(() => {
    const el = area.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_ROWS_PX)}px`
  }, [text])

  const send = async () => {
    if (!canSend) return
    setBusy(true)
    setNote(null)
    try {
      const { state } = await guard(() => api.sendCmuxMessage(sessionId, text))
      setText('')
      setNote({
        kind: 'ok',
        text: state === 'queued' ? '대기열에 넣었습니다. Claude가 지금 일을 마치면 읽습니다.' : '보냈습니다. Claude가 다음 단계에서 읽습니다.',
      })
    } catch (e) {
      if (!isStepUpCancelled(e)) setNote({ kind: 'error', text: errorText(e, '메시지를 보내지 못했습니다.') })
    } finally {
      setBusy(false)
      area.current?.focus()
    }
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !e.nativeEvent.isComposing) {
      e.preventDefault()
      void send()
    }
  }

  const onSubmit = (e: FormEvent) => {
    e.preventDefault()
    void send()
  }

  if (blocked) {
    return (
      <footer className="pb-safe border-t border-border bg-surface/95" data-testid="view-only">
        <p className="flex min-h-11 items-center justify-center gap-2 px-4 text-[13px] text-muted">
          <EyeIcon size={16} className="shrink-0" />
          <span className="font-medium text-fg">보기 전용</span>
          <span className="truncate">· {blocked}</span>
        </p>
      </footer>
    )
  }

  return (
    <footer className="pb-safe border-t border-border bg-surface/95 backdrop-blur" data-testid="composer">
      <form onSubmit={onSubmit} className="mx-auto max-w-3xl px-3 pt-2 pb-2 lg:px-8">
        <div className="flex items-end gap-2">
          <label htmlFor={`composer-${sessionId}`} className="sr-only">
            메시지
          </label>
          <textarea
            id={`composer-${sessionId}`}
            ref={area}
            rows={1}
            value={text}
            onChange={(e) => {
              setText(e.target.value)
              if (note?.kind === 'ok') setNote(null)
            }}
            onKeyDown={onKeyDown}
            placeholder="Claude에게 메시지"
            enterKeyHint="enter"
            aria-invalid={tooLong}
            className="block min-h-11 flex-1 resize-none rounded-xl border border-border-strong bg-bg px-3.5 py-2.5 text-[15px] leading-snug outline-none placeholder:text-faint focus:border-accent focus:ring-2 focus:ring-accent/25"
          />
          <button
            type="submit"
            disabled={!canSend}
            aria-label="보내기"
            data-testid="composer-send"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-accent text-accent-fg transition-opacity disabled:opacity-40"
          >
            {busy ? <span className="h-4 w-4 animate-spin rounded-full border-2 border-accent-fg/40 border-t-accent-fg" /> : <SendIcon size={20} />}
          </button>
        </div>
        <div className="flex min-h-5 items-center gap-2 px-1 pt-1 text-[12px]">
          {note ? (
            <span role={note.kind === 'error' ? 'alert' : 'status'} className={cx('min-w-0 truncate', note.kind === 'error' ? 'text-fail' : 'text-ok')}>
              {note.text}
            </span>
          ) : (
            isDesktop && <span className="text-faint">⌘/Ctrl + Enter로 보내기 · Enter는 줄바꿈</span>
          )}
          {bytes > MAX_MESSAGE_BYTES * 0.8 && (
            <span className={cx('ml-auto shrink-0 font-mono tabular-nums', tooLong ? 'text-fail' : 'text-faint')}>
              {(bytes / 1024).toFixed(1)} / 16 KiB
            </span>
          )}
        </div>
      </form>
    </footer>
  )
}
