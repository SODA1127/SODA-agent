import { useEffect, useRef, useState } from 'react'
import { useApi } from '../../api/ApiContext'
import { downloadErrorText, errorReason } from '../../api/mediaTransfer'
import { cx } from '../../lib/format'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import { CloseIcon, DownloadIcon, RetryIcon, ShareIcon } from './mediaIcons'
import { downloadBlob, prefersShareSheet, saveBlob } from './save'

/** What a file chip needs from a chat item. */
export interface FileItemView {
  ref: string
  name: string
  ext: string
}

type Phase =
  | { s: 'idle'; size?: number }
  | { s: 'loading'; received: number; total: number }
  | { s: 'ready'; blob: Blob; size: number }
  | { s: 'saved'; size: number; blob: Blob }
  | { s: 'error'; reason: string; size?: number }

const GROUPS: [RegExp, string, string][] = [
  [/^pdf$/, 'PDF', 'bg-[#c4302b]/12 text-[#c4302b] dark:text-[#f0675f]'],
  [/^(zip|gz|tgz|tar|bz2|xz|7z|rar|dmg|iso)$/, 'ZIP', 'bg-[#a35f00]/12 text-[#a35f00] dark:text-[#e0a14a]'],
  [/^(csv|tsv|xlsx?|numbers)$/, 'SHEET', 'bg-ok-soft text-ok'],
  [/^(md|txt|rtf|docx?|pages|log)$/, 'DOC', 'bg-accent-soft text-accent'],
  [/^(png|jpe?g|webp|gif|heic|svg|mp4|mov|webm|mp3|wav|m4a)$/, 'MEDIA', 'bg-accent-soft text-accent'],
]

/** Short label and colours for a file type. */
export function fileBadge(ext: string): { label: string; tone: string } {
  for (const [re, kind, tone] of GROUPS) if (re.test(ext)) return { label: kind === 'SHEET' || kind === 'DOC' || kind === 'MEDIA' ? ext.slice(0, 4).toUpperCase() : kind, tone }
  return { label: ext ? ext.slice(0, 4).toUpperCase() : 'FILE', tone: 'bg-surface-2 text-muted' }
}

export function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(n < 10 * 1024 ? 1 : 0)} KB`
  return `${(n / 1024 / 1024).toFixed(n < 10 * 1024 * 1024 ? 1 : 0)} MB`
}

/**
 * A file Claude referenced. Tap → step-up if needed → progress with 취소 → save
 * (desktop: a download; iOS/touch: "저장·공유" opens the share sheet with the file).
 */
export function FileChip({ sessionId, item }: { sessionId: string; item: FileItemView }) {
  const api = useApi()
  const { guard } = useStepUp()
  const [phase, setPhase] = useState<Phase>({ s: 'idle' })
  const abort = useRef<AbortController | null>(null)
  const share = prefersShareSheet()
  const badge = fileBadge(item.ext)

  useEffect(() => () => abort.current?.abort(), [])

  const start = async () => {
    const ctrl = new AbortController()
    abort.current = ctrl
    setPhase({ s: 'loading', received: 0, total: 0 })
    let last = 0
    try {
      const got = await guard(() =>
        api.downloadCmuxFile(sessionId, item.ref, {
          signal: ctrl.signal,
          onProgress: (received, total) => {
            const now = Date.now()
            if (received < total && now - last < 80) return
            last = now
            if (!ctrl.signal.aborted) setPhase({ s: 'loading', received, total })
          },
        }),
      )
      if (ctrl.signal.aborted) return
      if (share) setPhase({ s: 'ready', blob: got.blob, size: got.size }) // a fresh tap opens the share sheet
      else {
        downloadBlob(got.blob, item.name)
        setPhase({ s: 'saved', size: got.size, blob: got.blob })
      }
    } catch (e) {
      if (ctrl.signal.aborted || isStepUpCancelled(e)) return setPhase({ s: 'idle' })
      const reason = errorReason(e)
      setPhase(reason === 'cancelled' ? { s: 'idle' } : { s: 'error', reason })
    }
  }

  const save = async (blob: Blob, size: number) => {
    const r = await saveBlob(blob, item.name)
    if (r !== 'cancelled') setPhase({ s: 'saved', size, blob })
  }

  const cancel = () => {
    abort.current?.abort()
    setPhase({ s: 'idle' })
  }

  const size = phase.s === 'loading' ? (phase.total || undefined) : 'size' in phase ? phase.size : undefined
  const pct = phase.s === 'loading' && phase.total > 0 ? Math.floor((phase.received / phase.total) * 100) : 0
  const meta =
    phase.s === 'loading'
      ? phase.total
        ? `${formatBytes(phase.received)} / ${formatBytes(phase.total)}`
        : '준비하는 중…'
      : phase.s === 'ready'
        ? `${formatBytes(phase.size)} · 받음`
        : phase.s === 'saved'
          ? `${formatBytes(phase.size)} · 저장함`
          : [item.ext ? item.ext.toUpperCase() : '파일', size ? formatBytes(size) : '눌러서 받기'].join(' · ')

  const onMain = () => {
    if (phase.s === 'loading') return
    if (phase.s === 'ready' || phase.s === 'saved') return void save(phase.blob, phase.size)
    void start()
  }

  return (
    <div className="flex flex-col items-start pr-6 lg:pr-12" data-testid="bubble-file" data-state={phase.s}>
      <div className="w-[320px] max-w-full overflow-hidden rounded-2xl border border-border bg-surface">
        <button
          type="button"
          onClick={onMain}
          aria-label={`${item.name} ${phase.s === 'ready' ? '저장' : '받기'}`}
          aria-busy={phase.s === 'loading'}
          className="flex min-h-14 w-full items-center gap-3 px-3 py-2.5 text-left hover:bg-surface-2/60"
        >
          <span className={cx('flex h-10 w-10 shrink-0 items-center justify-center rounded-lg font-mono text-[10.5px] font-bold tracking-tight', badge.tone)} aria-hidden>
            {badge.label}
          </span>
          <span className="min-w-0 flex-1">
            <span className="block truncate text-[14px] font-medium text-fg" data-testid="file-name" title={item.name}>
              {item.name}
            </span>
            <span className="block truncate font-mono text-[11.5px] text-muted tabular-nums" data-testid="file-meta">
              {meta}
            </span>
          </span>
          <span className="shrink-0 text-muted" aria-hidden>
            {phase.s === 'loading' ? (
              <span className="block h-4 w-4 animate-spin rounded-full border-2 border-border-strong border-t-accent" />
            ) : phase.s === 'ready' ? (
              <ShareIcon size={19} className="text-accent" />
            ) : (
              <DownloadIcon size={19} />
            )}
          </span>
        </button>
        {phase.s === 'loading' && (
          <div className="flex items-center gap-2 border-t border-border px-3 py-1" role="status">
            <div className="h-1.5 min-w-0 flex-1 overflow-hidden rounded-full bg-surface-2">
              <div data-testid="file-progress" className="h-full rounded-full bg-accent transition-[width]" style={{ width: `${pct}%` }} />
            </div>
            <span className="w-9 text-right font-mono text-[11.5px] text-muted tabular-nums">{pct}%</span>
            <button
              type="button"
              onClick={cancel}
              data-testid="file-cancel"
              aria-label="받기 취소"
              className="-mr-1 inline-flex min-h-11 items-center gap-1 rounded-md px-2 text-[13px] font-medium text-muted hover:text-fg"
            >
              <CloseIcon size={15} />
              취소
            </button>
          </div>
        )}
        {phase.s === 'ready' && (
          <div className="flex items-center justify-between gap-2 border-t border-border px-3 py-1">
            <span className="text-[12.5px] text-muted">받았어요. 저장하려면 누르세요</span>
            <button
              type="button"
              onClick={() => void save(phase.blob, phase.size)}
              data-testid="file-save"
              className="inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[13px] font-medium text-accent"
            >
              <ShareIcon size={15} />
              저장·공유
            </button>
          </div>
        )}
        {phase.s === 'error' && (
          <div className="flex items-center justify-between gap-2 border-t border-border px-3 py-1" role="alert" data-testid="file-error" data-reason={phase.reason}>
            <span className="min-w-0 text-[13px] text-fail">{downloadErrorText(phase.reason)}</span>
            <button
              type="button"
              onClick={() => void start()}
              data-testid="file-retry"
              className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded-md px-2 text-[13px] font-medium text-accent"
            >
              <RetryIcon size={15} />
              다시 시도
            </button>
          </div>
        )}
      </div>
    </div>
  )
}
