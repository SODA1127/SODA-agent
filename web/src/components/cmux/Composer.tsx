import { useLayoutEffect, useRef, useState, type FormEvent, type KeyboardEvent } from 'react'
import { MAX_MESSAGE_BYTES, type SlashEntry } from '../../api/types'
import { useIsDesktop } from '../../hooks/useMediaQuery'
import { cx } from '../../lib/format'
import { useSendCmux } from '../../state/useSendCmux'
import { EyeIcon, SendIcon } from '../icons'
import { SlashBar, SlashMenu } from './slash/SlashMenu'
import { useSlashCommands } from './slash/useSlashCommands'

/** Lines the textarea grows to before it scrolls. */
const MAX_ROWS_PX = 168
const enc = new TextEncoder()

/**
 * Message box under a cmux chat. The text goes to the Mac runner, which hands it to the
 * session with `cmux agent message` (through the agent's hooks, not typed into the terminal).
 * Enter adds a line; Cmd/Ctrl+Enter or the button sends. The sent text shows at once as a
 * bubble in the chat with its delivery state (see useSendCmux).
 */
export function Composer({ sessionId, blocked, catalog }: { sessionId: string; blocked?: string; catalog?: SlashEntry[] }) {
  const { send: sendMessage } = useSendCmux(sessionId)
  const isDesktop = useIsDesktop()
  const [text, setText] = useState('')
  const area = useRef<HTMLTextAreaElement>(null)
  const bytes = enc.encode(text).byteLength
  const tooLong = bytes > MAX_MESSAGE_BYTES
  // `/name …` with a known name is typed into the terminal prompt instead (slash/useSlashCommands).
  const slash = useSlashCommands({ sessionId, catalog, text, setText, inputRef: area })
  const canSend = !blocked && text.trim().length > 0 && !tooLong && !slash.command?.problem

  // Grow with the content up to MAX_ROWS_PX, then scroll inside.
  useLayoutEffect(() => {
    const el = area.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_ROWS_PX)}px`
  }, [text])

  const send = async () => {
    if (!canSend) return
    const body = text
    if (!slash.confirmPlain(body)) return
    setText('')
    area.current?.focus()
    const out = slash.command ? await slash.run(body) : await sendMessage(body)
    // Step-up cancelled: nothing was sent, so the text comes back (unless something new was typed).
    if (out === 'cancelled') setText((cur) => cur || body)
  }

  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>) => {
    if (slash.onKeyDown(e)) return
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
    <footer className="pb-safe relative border-t border-border bg-surface/95 backdrop-blur" data-testid="composer">
      <SlashMenu slash={slash} />
      <form onSubmit={onSubmit} className="mx-auto max-w-3xl px-3 pt-2 pb-2 lg:px-8">
        <SlashBar slash={slash} />
        <div className="flex items-end gap-2">
          <label htmlFor={`composer-${sessionId}`} className="sr-only">
            메시지
          </label>
          <textarea
            id={`composer-${sessionId}`}
            ref={area}
            rows={1}
            value={text}
            onChange={(e) => setText(e.target.value)}
            onKeyDown={onKeyDown}
            placeholder="Claude에게 메시지"
            enterKeyHint="enter"
            aria-invalid={tooLong}
            {...slash.inputProps}
            className="block min-h-11 flex-1 resize-none rounded-xl border border-border-strong bg-bg px-3.5 py-2.5 text-[15px] leading-snug outline-none placeholder:text-faint focus:border-accent focus:ring-2 focus:ring-accent/25"
          />
          <button
            type="submit"
            disabled={!canSend}
            aria-label="보내기"
            data-testid="composer-send"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-accent text-accent-fg transition-opacity disabled:opacity-40"
          >
            <SendIcon size={20} />
          </button>
        </div>
        {/* Only when there is something to say: an empty row would sit as a gap above the keyboard. */}
        {(isDesktop || bytes > MAX_MESSAGE_BYTES * 0.8) && (
          <div className="flex min-h-5 items-center gap-2 px-1 pt-1 text-[12px]">
            {isDesktop && <span className="text-faint">⌘/Ctrl + Enter로 보내기 · Enter는 줄바꿈</span>}
            {bytes > MAX_MESSAGE_BYTES * 0.8 && (
              <span className={cx('ml-auto shrink-0 font-mono tabular-nums', tooLong ? 'text-fail' : 'text-faint')}>
                {(bytes / 1024).toFixed(1)} / 16 KiB
              </span>
            )}
          </div>
        )}
      </form>
    </footer>
  )
}
