import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, type KeyboardEvent, type RefObject } from 'react'
import { useApi } from '../../../api/ApiContext'
import { ApiError, errorText } from '../../../api/ConsoleApi'
import type { SlashEntry } from '../../../api/types'
import { isStepUpCancelled, useStepUp } from '../../../state/StepUpContext'
import { BUILTIN_SLASH } from './builtins'
import { screenStore } from './screenStore'
import { filterSlash, menuQuery, normalizeSlash, parseCommand, type SlashCommand } from './filter'

export type SlashStatus =
  | { kind: 'sending'; text: string }
  | { kind: 'sent'; text: string; confirmed?: boolean }
  | { kind: 'busy' | 'failed'; text: string; error: string }

export type SlashOutcome = 'sent' | 'failed' | 'cancelled'

const SENT_SHOWN_MS = 4000
/** A console without a catalog asks for one at most this often (the hub limits it too). */
const CATALOG_ASK_MS = 10_000
export const SESSION_BUSY = '입력창에 쓰던 글이나 열린 창이 있어요. Mac에서 정리한 뒤 다시 보내 주세요.'
export const NEEDS_TRUST = '먼저 이 폴더 신뢰를 승인해 주세요.'

/**
 * The composer's `/` menu and slash command sending.
 *
 * - Typing `/` at the start opens the menu (filtered as you type); ↑/↓ move, Enter/Tab insert
 *   `/name `, Esc closes it. Taps choose without moving focus (the iOS keyboard stays up).
 * - `command`: the text is `/name …` with a name from the session's catalog. The composer then
 *   sends it with `run` (typed into the terminal prompt) instead of `cmux agent message`.
 */
export function useSlashCommands({
  sessionId,
  catalog,
  text,
  setText,
  inputRef,
  attachments = 0,
}: {
  sessionId: string
  catalog: readonly SlashEntry[] | undefined
  text: string
  setText: (text: string) => void
  inputRef: RefObject<HTMLTextAreaElement | null>
  /** Files waiting in the composer: a command cannot carry them. */
  attachments?: number
}) {
  const api = useApi()
  const { guard } = useStepUp()
  const listId = useId()
  const query = menuQuery(text)
  // Until the session's catalog arrives (or if it never does), the built-ins are known here.
  const entries = catalog ?? BUILTIN_SLASH
  const loading = !catalog
  const items = useMemo(() => (query === null ? [] : filterSlash(entries, query)), [entries, query])

  // The Korean iOS keyboard can type `／`: the first one becomes `/`.
  useLayoutEffect(() => {
    const n = normalizeSlash(text)
    if (n !== text) setText(n)
  }, [text, setText])

  // `/` typed and no catalog yet: ask the hub/runner for it (the chat may have missed it).
  const asked = useRef(-Infinity)
  const wantsMenu = query !== null
  useEffect(() => {
    if (!wantsMenu || catalog) return
    const now = Date.now()
    if (now - asked.current < CATALOG_ASK_MS) return
    asked.current = now
    api.requestCmuxCatalog(sessionId)
  }, [wantsMenu, catalog, api, sessionId])
  const [dismissed, setDismissed] = useState<string | null>(null)
  const open = items.length > 0 && dismissed !== text
  const [sel, setSel] = useState({ q: '', i: 0 })
  const active = open && sel.q === query ? Math.min(sel.i, items.length - 1) : 0
  const command: SlashCommand | undefined = useMemo(() => {
    const c = parseCommand(text, entries)
    return c && !c.problem && attachments > 0 ? { ...c, problem: '명령에는 첨부를 붙일 수 없어요' } : c
  }, [text, entries, attachments])
  const [status, setStatus] = useState<SlashStatus | null>(null)

  useEffect(() => {
    if (status?.kind !== 'sent') return
    const t = setTimeout(() => setStatus((s) => (s === status ? null : s)), SENT_SHOWN_MS)
    return () => clearTimeout(t)
  }, [status])

  const choose = useCallback(
    (e: SlashEntry) => {
      setText(`/${e.name} `)
      setDismissed(null)
      inputRef.current?.focus()
    },
    [inputRef, setText],
  )

  /** Handles the menu keys. True when the key was used (the composer then ignores it). */
  const onKeyDown = (e: KeyboardEvent<HTMLTextAreaElement>): boolean => {
    if (!open || e.nativeEvent.isComposing) return false
    const move = (d: number) => setSel({ q: query ?? '', i: (active + d + items.length) % items.length })
    switch (e.key) {
      case 'ArrowDown':
        move(1)
        break
      case 'ArrowUp':
        move(-1)
        break
      case 'Enter':
        if (e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return false // Cmd/Ctrl+Enter still sends
        choose(items[active])
        break
      case 'Tab':
        if (e.shiftKey) return false
        choose(items[active])
        break
      case 'Escape':
        setDismissed(text)
        break
      default:
        return false
    }
    e.preventDefault()
    return true
  }

  const run = useCallback(
    async (raw: string): Promise<SlashOutcome> => {
      const body = raw.trimEnd()
      setStatus({ kind: 'sending', text: body })
      try {
        const r = await guard(() => api.sendCmuxSlash(sessionId, body))
        setStatus({ kind: 'sent', text: body, confirmed: r.confirmed })
        // A panel or picker: the runner sent its screen (it is not in the transcript).
        if (r.screen !== undefined) {
          screenStore.set(sessionId, { command: r.command ?? body.slice(1).split(' ')[0], screen: r.screen, at: r.screenAt ?? new Date().toISOString() })
        }
        return 'sent'
      } catch (e) {
        if (isStepUpCancelled(e)) {
          setStatus(null)
          return 'cancelled'
        }
        // cmux refused to type over a draft or into an open dialog. (A running session is fine:
        // Claude Code queues typed input.) `busy` elsewhere means "too many uploads".
        const code = e instanceof ApiError ? e.code : ''
        const busy = code === 'prompt_busy'
        const error = busy ? SESSION_BUSY : code === 'needs_trust' ? NEEDS_TRUST : errorText(e, '명령을 보내지 못했습니다.')
        setStatus({ kind: busy ? 'busy' : 'failed', text: body, error })
        return 'failed'
      }
    },
    [api, guard, sessionId],
  )

  /** A `/…` text that is not a known command goes out as a normal message only after a confirm. */
  const confirmPlain = (body: string): boolean => {
    if (!body.startsWith('/') || command) return true
    const word = body.split(/\s/, 1)[0].slice(0, 60)
    return window.confirm(`${word}은(는) 이 세션의 명령이 아니에요. 일반 메시지로 보낼까요?`)
  }

  const optionId = (i: number) => `${listId}-opt-${i}`
  return {
    open,
    loading,
    items,
    active,
    listId,
    optionId,
    choose,
    hover: (i: number) => setSel({ q: query ?? '', i }),
    onKeyDown,
    command,
    status,
    run,
    retry: () => (status && status.kind !== 'sending' ? run(status.text) : Promise.resolve<SlashOutcome>('cancelled')),
    dismissStatus: () => setStatus(null),
    confirmPlain,
    /** ARIA for the textarea (it stays a textbox). */
    inputProps: open
      ? { 'aria-autocomplete': 'list' as const, 'aria-controls': listId, 'aria-activedescendant': optionId(active) }
      : { 'aria-autocomplete': 'list' as const },
  }
}

export type SlashController = ReturnType<typeof useSlashCommands>
