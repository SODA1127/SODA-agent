import { useEffect, useLayoutEffect, useRef, useState, type ChangeEvent, type FormEvent, type KeyboardEvent } from 'react'
import { useApi } from '../../api/ApiContext'
import { errorText } from '../../api/ConsoleApi'
import { MAX_MESSAGE_BYTES, type AttachmentStored, type SlashEntry } from '../../api/types'
import { useIsDesktop } from '../../hooks/useMediaQuery'
import { cx } from '../../lib/format'
import {
  attachProblem,
  MAX_FILES,
  mimeOf,
  rememberPreview,
  uploadAttachment,
  UploadCancelled,
  withAttachmentBlock,
} from '../../state/attachments'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import { useSendCmux } from '../../state/useSendCmux'
import { EyeIcon, FilmIcon, PaperclipIcon, SendIcon, XIcon } from '../icons'
import { SlashBar, SlashMenu } from './slash/SlashMenu'
import { useSlashCommands } from './slash/useSlashCommands'
import { PanelNotice } from './slash/TerminalScreenCard'

/** Lines the textarea grows to before it scrolls. */
const MAX_ROWS_PX = 168
const enc = new TextEncoder()

interface Tile {
  id: string
  file: File
  /** Object URL for the preview; handed to the chat bubble after sending. */
  url: string
  kind: 'image' | 'video'
  state: 'ready' | 'uploading' | 'done' | 'failed'
  progress: number
  error?: string
  stored?: AttachmentStored
}

let tileSeq = 0

/**
 * Message box under a cmux chat. The text goes to the Mac runner, which hands it to the
 * session with `cmux agent message` (through the agent's hooks, not typed into the terminal).
 * Enter adds a line; Cmd/Ctrl+Enter or the button sends. The sent text shows at once as a
 * bubble in the chat with its delivery state (see useSendCmux).
 *
 * 📎 attaches up to 4 images or videos. They upload first (512 KiB chunks, progress, cancel);
 * the message then carries a "첨부:" block with their paths in the session folder.
 */
export function Composer({ sessionId, blocked, catalog }: { sessionId: string; blocked?: string; catalog?: SlashEntry[] }) {
  const api = useApi()
  const { guard } = useStepUp()
  const { send: sendMessage } = useSendCmux(sessionId)
  const isDesktop = useIsDesktop()
  const [text, setText] = useState('')
  const [tiles, setTiles] = useState<Tile[]>([])
  const [uploading, setUploading] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const area = useRef<HTMLTextAreaElement>(null)
  const picker = useRef<HTMLInputElement>(null)
  const abort = useRef<AbortController | null>(null)
  const owned = useRef(new Set<string>()) // object URLs still owned by the composer
  const bytes = enc.encode(text).byteLength
  const tooLong = bytes > MAX_MESSAGE_BYTES
  // `/name …` with a known name is typed into the terminal prompt instead (slash/useSlashCommands).
  // A command cannot carry attachments: the hook reports that as its problem.
  const slash = useSlashCommands({ sessionId, catalog, text, setText, inputRef: area, attachments: tiles.length })
  const canSend = !blocked && !uploading && (text.trim().length > 0 || tiles.length > 0) && !tooLong && !slash.command?.problem

  // Grow with the content up to MAX_ROWS_PX, then scroll inside.
  useLayoutEffect(() => {
    const el = area.current
    if (!el) return
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight, MAX_ROWS_PX)}px`
  }, [text])

  useEffect(() => {
    const urls = owned.current
    return () => {
      abort.current?.abort()
      for (const u of urls) URL.revokeObjectURL(u)
    }
  }, [])

  const patch = (id: string, p: Partial<Tile>) => setTiles((ts) => ts.map((t) => (t.id === id ? { ...t, ...p } : t)))

  const onPick = (e: ChangeEvent<HTMLInputElement>) => {
    const files = Array.from(e.target.files ?? [])
    e.target.value = '' // picking the same file again still fires change
    const room = MAX_FILES - tiles.length
    const problems: string[] = []
    const added: Tile[] = []
    for (const file of files) {
      const problem = attachProblem(file)
      if (problem) {
        problems.push(problem)
        continue
      }
      if (added.length >= room) {
        problems.push(`한 메시지에 ${MAX_FILES}개까지 첨부할 수 있습니다`)
        break
      }
      const url = URL.createObjectURL(file)
      owned.current.add(url)
      added.push({ id: `t${tileSeq++}`, file, url, kind: mimeOf(file).startsWith('video/') ? 'video' : 'image', state: 'ready', progress: 0 })
    }
    if (added.length) setTiles((ts) => [...ts, ...added])
    setNote(problems[0] ?? null)
  }

  const remove = (id: string) => {
    const t = tiles.find((x) => x.id === id)
    if (t) {
      URL.revokeObjectURL(t.url)
      owned.current.delete(t.url)
    }
    setTiles((ts) => ts.filter((x) => x.id !== id))
    setNote(null)
  }

  /** Uploads every tile not stored yet. Returns the stored list, or null when stopped. */
  const uploadAll = async (): Promise<AttachmentStored[] | null> => {
    const ctrl = new AbortController()
    abort.current = ctrl
    setUploading(true)
    setNote(null)
    const stored: AttachmentStored[] = []
    try {
      for (const t of tiles) {
        if (t.stored) {
          stored.push(t.stored)
          continue
        }
        patch(t.id, { state: 'uploading', progress: 0, error: undefined })
        try {
          const s = await uploadAttachment(api, guard, sessionId, t.file, {
            signal: ctrl.signal,
            onProgress: (progress) => patch(t.id, { progress }),
          })
          patch(t.id, { state: 'done', progress: 1, stored: s })
          t.stored = s
          stored.push(s)
        } catch (e) {
          if (e instanceof UploadCancelled || isStepUpCancelled(e)) {
            patch(t.id, { state: 'ready', progress: 0 })
            return null
          }
          const error = errorText(e, '올리지 못했습니다.')
          patch(t.id, { state: 'failed', error })
          setNote(`업로드 실패: ${error}`)
          return null
        }
      }
      return stored
    } finally {
      abort.current = null
      setUploading(false)
    }
  }

  const send = async () => {
    if (!canSend) return
    if (!slash.confirmPlain(text)) return
    if (slash.command) {
      const typed = text
      setText('')
      area.current?.focus()
      if ((await slash.run(typed)) === 'cancelled') setText((cur) => cur || typed)
      return
    }
    const sentTiles = tiles
    const stored = sentTiles.length ? await uploadAll() : []
    if (!stored) return
    const body = withAttachmentBlock(text, stored)
    if (enc.encode(body).byteLength > MAX_MESSAGE_BYTES) {
      setNote('메시지가 너무 깁니다 (16 KiB 이하).')
      return
    }
    // The chat bubble shows the local previews from now on (until the chat closes).
    for (const t of sentTiles) {
      const path = t.stored?.original ?? t.stored?.files[0]
      if (path) {
        rememberPreview(sessionId, path, t.url, t.kind)
        owned.current.delete(t.url)
      }
    }
    const typed = text
    setText('')
    setTiles([])
    area.current?.focus()
    // Step-up cancelled: nothing was sent, so the text comes back (unless something new was typed).
    if ((await sendMessage(body)) === 'cancelled') {
      setText((cur) => cur || typed)
      setTiles((cur) => (cur.length ? cur : sentTiles))
      for (const t of sentTiles) owned.current.add(t.url)
    }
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
        <PanelNotice sessionId={sessionId} />
        <SlashBar slash={slash} />
        {tiles.length > 0 && (
          <div className="mb-2 flex items-center gap-2" data-testid="attach-tiles">
            <ul className="flex min-w-0 flex-1 gap-2 overflow-x-auto pt-1 pb-1">
              {tiles.map((t) => (
                <AttachTile key={t.id} tile={t} onRemove={uploading ? undefined : () => remove(t.id)} />
              ))}
            </ul>
            {uploading && (
              <button
                type="button"
                onClick={() => abort.current?.abort()}
                data-testid="attach-cancel"
                className="inline-flex min-h-11 shrink-0 items-center rounded-lg border border-border-strong px-3 text-[13px] font-medium text-fg"
              >
                업로드 취소
              </button>
            )}
          </div>
        )}
        <div className="flex items-end gap-2">
          <input
            ref={picker}
            type="file"
            accept="image/*,video/*"
            multiple
            className="sr-only"
            tabIndex={-1}
            aria-hidden
            data-testid="attach-input"
            onChange={onPick}
          />
          <button
            type="button"
            onClick={() => picker.current?.click()}
            disabled={uploading || tiles.length >= MAX_FILES}
            aria-label="사진·영상 첨부"
            data-testid="attach-button"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl text-muted transition-colors hover:bg-surface-2 hover:text-fg disabled:opacity-40"
          >
            <PaperclipIcon size={21} />
          </button>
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
            className="block min-h-11 min-w-0 flex-1 resize-none rounded-xl border border-border-strong bg-bg px-3.5 py-2.5 text-[15px] leading-snug outline-none placeholder:text-faint focus:border-accent focus:ring-2 focus:ring-accent/25"
          />
          <button
            type="submit"
            disabled={!canSend}
            aria-label="보내기"
            data-testid="composer-send"
            className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-accent text-accent-fg transition-opacity disabled:opacity-40"
          >
            {uploading ? (
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-accent-fg/40 border-t-accent-fg" />
            ) : (
              <SendIcon size={20} />
            )}
          </button>
        </div>
        {/* Only when there is something to say: an empty row would sit as a gap above the keyboard. */}
        {(note || isDesktop || bytes > MAX_MESSAGE_BYTES * 0.8) && (
          <div className="flex min-h-5 items-center gap-2 px-1 pt-1 text-[12px]">
            {note ? (
              <span role="alert" className="min-w-0 truncate text-fail" data-testid="composer-note">
                {note}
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
        )}
      </form>
    </footer>
  )
}

function AttachTile({ tile, onRemove }: { tile: Tile; onRemove?: () => void }) {
  const pct = Math.round(tile.progress * 100)
  return (
    <li className="relative shrink-0" data-testid="attach-tile" data-state={tile.state}>
      <div
        className={cx(
          'relative h-16 w-16 overflow-hidden rounded-lg border bg-surface-2',
          tile.state === 'failed' ? 'border-fail' : 'border-border',
        )}
      >
        {tile.kind === 'image' ? (
          <img src={tile.url} alt={tile.file.name} className="h-full w-full object-cover" />
        ) : (
          <>
            {/* #t= makes iOS Safari paint the first frame as a poster. */}
            <video src={`${tile.url}#t=0.1`} muted playsInline preload="metadata" className="h-full w-full object-cover" aria-label={tile.file.name} />
            <FilmIcon size={16} className="absolute bottom-1 left-1 text-white drop-shadow" />
          </>
        )}
        {tile.state === 'uploading' && (
          <div className="absolute inset-0 flex flex-col justify-end bg-black/35" aria-hidden>
            <span className="mb-1 text-center font-mono text-[11px] font-medium text-white tabular-nums">{pct}%</span>
            <div className="h-1.5 w-full bg-white/30">
              <div className="h-full bg-white transition-[width] duration-200" style={{ width: `${pct}%` }} />
            </div>
          </div>
        )}
        {tile.state === 'uploading' && (
          <progress className="sr-only" value={pct} max={100} aria-label={`${tile.file.name} 올리는 중`} />
        )}
        {tile.state === 'failed' && (
          <span className="absolute inset-x-0 bottom-0 bg-fail px-1 text-center text-[10.5px] font-medium text-white">실패</span>
        )}
        {tile.state === 'done' && (
          <span className="absolute inset-x-0 bottom-0 bg-ok/85 px-1 text-center text-[10.5px] font-medium text-white">완료</span>
        )}
      </div>
      {onRemove && (
        // 44 px tap target around a small visible dot.
        <button
          type="button"
          onClick={onRemove}
          aria-label={`${tile.file.name} 빼기`}
          data-testid="attach-remove"
          className="absolute -top-3 -right-3 inline-flex h-11 w-11 items-center justify-center"
        >
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-border bg-surface text-fg shadow">
            <XIcon size={13} />
          </span>
        </button>
      )}
    </li>
  )
}
