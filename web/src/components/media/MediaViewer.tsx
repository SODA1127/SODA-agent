import { useCallback, useEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import { CloseIcon, DownloadIcon, ShareIcon } from './mediaIcons'
import { prefersShareSheet, saveBlob } from './save'

export type MediaKind = 'image' | 'video'

const MIN_SCALE = 1
const MAX_SCALE = 6
const DOUBLE_TAP_SCALE = 2.5

interface View {
  scale: number
  x: number
  y: number
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** Zoom by `factor` around (cx, cy), measured from the stage centre; the point under it stays put. */
export function zoomAt(v: View, factor: number, cx: number, cy: number): View {
  const scale = clamp(v.scale * factor, MIN_SCALE, MAX_SCALE)
  if (scale === MIN_SCALE) return { scale, x: 0, y: 0 }
  const k = scale / v.scale
  return { scale, x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k }
}

/**
 * Full-screen viewer for an image or a video held as an object URL (or any same-origin URL).
 * Shared by console→session attachments (MediaThumb) and session→console media (MediaBubble).
 *
 * Images: pinch, drag when zoomed, double tap / double click, wheel. Videos play inline.
 * "저장·공유": `onSave` when the caller gives one (Claude's media: a download after step-up),
 * otherwise the shown bytes go to the share sheet on touch devices (iOS: 사진에 저장) or a download.
 * Esc or ✕ closes.
 */
export function MediaViewer({
  src,
  kind = 'image',
  name,
  alt,
  onClose,
  onSave,
  saving,
  saveError,
}: {
  src: string
  kind?: MediaKind
  name?: string
  alt?: string
  onClose: () => void
  onSave?: () => void
  saving?: boolean
  saveError?: string
}) {
  const [view, setView] = useState<View>({ scale: 1, x: 0, y: 0 })
  const [ownError, setOwnError] = useState(false)
  const stage = useRef<HTMLDivElement>(null)
  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const pinch = useRef<{ dist: number; view: View; cx: number; cy: number } | null>(null)
  const lastTap = useRef(0)
  const closeBtn = useRef<HTMLButtonElement>(null)
  const share = prefersShareSheet()
  const label = name || alt || (kind === 'video' ? '영상' : '이미지')

  useEffect(() => {
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    closeBtn.current?.focus()
    return () => {
      document.body.style.overflow = prev
      window.removeEventListener('keydown', onKey)
    }
  }, [onClose])

  const save = async () => {
    if (onSave) return onSave()
    try {
      setOwnError(false)
      const blob = await (await fetch(src)).blob()
      await saveBlob(blob, name || 'media')
    } catch {
      setOwnError(true)
    }
  }

  const centre = useCallback((x: number, y: number) => {
    const r = stage.current?.getBoundingClientRect()
    return r ? { cx: x - (r.left + r.width / 2), cy: y - (r.top + r.height / 2) } : { cx: 0, cy: 0 }
  }, [])

  const toggleZoom = (x: number, y: number) => {
    const { cx, cy } = centre(x, y)
    setView((v) => (v.scale > 1 ? { scale: 1, x: 0, y: 0 } : zoomAt(v, DOUBLE_TAP_SCALE, cx, cy)))
  }

  const zoomHandlers =
    kind === 'image'
      ? {
          onPointerDown: (e: React.PointerEvent) => {
            ;(e.currentTarget as Element).setPointerCapture?.(e.pointerId)
            pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
            if (pointers.current.size === 2) {
              const [a, b] = [...pointers.current.values()]
              const { cx, cy } = centre((a.x + b.x) / 2, (a.y + b.y) / 2)
              pinch.current = { dist: Math.hypot(a.x - b.x, a.y - b.y) || 1, view, cx, cy }
            }
          },
          onPointerMove: (e: React.PointerEvent) => {
            const prev = pointers.current.get(e.pointerId)
            if (!prev) return
            const next = { x: e.clientX, y: e.clientY }
            pointers.current.set(e.pointerId, next)
            if (pointers.current.size === 2 && pinch.current) {
              const [a, b] = [...pointers.current.values()]
              const p = pinch.current
              setView(zoomAt(p.view, Math.hypot(a.x - b.x, a.y - b.y) / p.dist, p.cx, p.cy))
            } else if (pointers.current.size === 1) {
              setView((v) => (v.scale > 1 ? { ...v, x: v.x + next.x - prev.x, y: v.y + next.y - prev.y } : v))
            }
          },
          onPointerUp: (e: React.PointerEvent) => {
            pointers.current.delete(e.pointerId)
            if (pointers.current.size < 2) pinch.current = null
            if (e.pointerType !== 'mouse' && pointers.current.size === 0) {
              const now = Date.now()
              if (now - lastTap.current < 300) {
                toggleZoom(e.clientX, e.clientY)
                lastTap.current = 0
              } else lastTap.current = now
            }
          },
          onDoubleClick: (e: React.MouseEvent) => toggleZoom(e.clientX, e.clientY),
          onWheel: (e: React.WheelEvent) => {
            const { cx, cy } = centre(e.clientX, e.clientY)
            setView((v) => zoomAt(v, Math.exp(-e.deltaY / 300), cx, cy))
          },
        }
      : {}

  const error = saveError ?? (ownError ? '저장하지 못했어요' : undefined)
  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={`${label} 보기`}
      data-testid="media-viewer"
      className="fixed inset-0 z-[70] flex flex-col bg-black text-white"
    >
      <div className="pt-safe flex shrink-0 items-center gap-2 px-2 py-1">
        <button
          ref={closeBtn}
          type="button"
          onClick={onClose}
          aria-label="닫기"
          data-testid="media-close"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full hover:bg-white/10"
        >
          <CloseIcon size={22} />
        </button>
        <span className="min-w-0 flex-1 truncate text-center font-mono text-[12.5px] text-white/80">{name}</span>
        <button
          type="button"
          onClick={() => void save()}
          disabled={saving}
          aria-label={share ? '저장·공유' : '다운로드'}
          data-testid="media-share"
          className="inline-flex h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-full px-3 text-[13px] font-medium hover:bg-white/10 disabled:opacity-60"
        >
          {saving ? (
            <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
          ) : share ? (
            <ShareIcon size={20} />
          ) : (
            <DownloadIcon size={20} />
          )}
          <span className="hidden sm:inline">{share ? '저장·공유' : '다운로드'}</span>
        </button>
      </div>
      <div
        ref={stage}
        className="relative min-h-0 flex-1 touch-none overflow-hidden select-none"
        data-testid="media-viewer-stage"
        data-scale={view.scale.toFixed(2)}
        {...zoomHandlers}
      >
        {kind === 'image' ? (
          <img
            src={src}
            alt={alt ?? label}
            draggable={false}
            className="absolute inset-0 m-auto max-h-full max-w-full object-contain"
            style={{
              transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
              transition: pointers.current.size ? 'none' : 'transform 120ms ease-out',
            }}
          />
        ) : (
          <video src={src} controls playsInline autoPlay aria-label={label} className="absolute inset-0 m-auto max-h-full max-w-full" />
        )}
      </div>
      {error && (
        <div className="pb-safe shrink-0 px-4 py-2 text-center text-[13px] text-[#f59a94]" role="alert">
          {error}
        </div>
      )}
    </div>,
    document.body,
  )
}
