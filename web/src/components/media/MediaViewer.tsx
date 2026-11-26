import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { CloseIcon, DownloadIcon, ShareIcon } from './mediaIcons'
import { prefersShareSheet } from './save'

const MIN_SCALE = 1
const MAX_SCALE = 6
const DOUBLE_TAP_SCALE = 2.5

interface View {
  scale: number
  x: number
  y: number
}

const clamp = (v: number, lo: number, hi: number) => Math.min(hi, Math.max(lo, v))

/** Pinch, drag, double-tap and wheel zoom for one element. Pure math is in `zoomAt`. */
export function zoomAt(v: View, factor: number, cx: number, cy: number): View {
  const scale = clamp(v.scale * factor, MIN_SCALE, MAX_SCALE)
  if (scale === MIN_SCALE) return { scale, x: 0, y: 0 }
  const k = scale / v.scale
  // Keep the point under (cx, cy) (relative to the centre) where it is.
  return { scale, x: cx - (cx - v.x) * k, y: cy - (cy - v.y) * k }
}

/**
 * Full-screen image viewer: pinch-zoom, drag when zoomed, double tap, wheel; Esc or ✕ closes.
 * `onSave` is the download/share action (the caller decides what leaves the Mac and how).
 */
export function MediaViewer({
  src,
  alt,
  name,
  onClose,
  onSave,
  saving,
  saveError,
  footer,
}: {
  src: string
  alt: string
  name?: string
  onClose: () => void
  onSave?: () => void
  saving?: boolean
  saveError?: string
  footer?: ReactNode
}) {
  const [view, setView] = useState<View>({ scale: 1, x: 0, y: 0 })
  const stage = useRef<HTMLDivElement>(null)
  const pointers = useRef(new Map<number, { x: number; y: number }>())
  const pinch = useRef<{ dist: number; view: View; cx: number; cy: number } | null>(null)
  const lastTap = useRef(0)
  const closeBtn = useRef<HTMLButtonElement>(null)
  const share = prefersShareSheet()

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

  const centre = useCallback((x: number, y: number) => {
    const r = stage.current?.getBoundingClientRect()
    return r ? { cx: x - (r.left + r.width / 2), cy: y - (r.top + r.height / 2) } : { cx: 0, cy: 0 }
  }, [])

  const onPointerDown = (e: React.PointerEvent) => {
    ;(e.currentTarget as Element).setPointerCapture?.(e.pointerId)
    pointers.current.set(e.pointerId, { x: e.clientX, y: e.clientY })
    if (pointers.current.size === 2) {
      const [a, b] = [...pointers.current.values()]
      const { cx, cy } = centre((a.x + b.x) / 2, (a.y + b.y) / 2)
      pinch.current = { dist: Math.hypot(a.x - b.x, a.y - b.y) || 1, view, cx, cy }
    }
  }

  const onPointerMove = (e: React.PointerEvent) => {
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
  }

  const onPointerUp = (e: React.PointerEvent) => {
    pointers.current.delete(e.pointerId)
    if (pointers.current.size < 2) pinch.current = null
    if (e.pointerType !== 'mouse' && pointers.current.size === 0) {
      const now = Date.now()
      if (now - lastTap.current < 300) {
        toggleZoom(e.clientX, e.clientY)
        lastTap.current = 0
      } else lastTap.current = now
    }
  }

  const toggleZoom = (x: number, y: number) => {
    const { cx, cy } = centre(x, y)
    setView((v) => (v.scale > 1 ? { scale: 1, x: 0, y: 0 } : zoomAt(v, DOUBLE_TAP_SCALE, cx, cy)))
  }

  const onWheel = (e: React.WheelEvent) => {
    const { cx, cy } = centre(e.clientX, e.clientY)
    setView((v) => zoomAt(v, Math.exp(-e.deltaY / 300), cx, cy))
  }

  return createPortal(
    <div
      role="dialog"
      aria-modal="true"
      aria-label={name ? `${name} 보기` : '이미지 보기'}
      data-testid="media-viewer"
      className="fixed inset-0 z-50 flex flex-col bg-black text-white"
    >
      <div className="pt-safe flex shrink-0 items-center gap-2 px-2 py-1.5">
        <button
          ref={closeBtn}
          type="button"
          onClick={onClose}
          aria-label="닫기"
          data-testid="media-viewer-close"
          className="inline-flex h-11 w-11 shrink-0 items-center justify-center rounded-full hover:bg-white/10"
        >
          <CloseIcon size={22} />
        </button>
        <span className="min-w-0 flex-1 truncate text-center text-[13.5px] text-white/80">{name}</span>
        {onSave ? (
          <button
            type="button"
            onClick={onSave}
            disabled={saving}
            aria-label={share ? '공유 · 저장' : '다운로드'}
            data-testid="media-download"
            className="inline-flex h-11 min-w-11 shrink-0 items-center justify-center gap-1.5 rounded-full px-3 text-[13px] hover:bg-white/10 disabled:opacity-60"
          >
            {saving ? (
              <span className="h-4 w-4 animate-spin rounded-full border-2 border-white/30 border-t-white" />
            ) : share ? (
              <ShareIcon size={20} />
            ) : (
              <DownloadIcon size={20} />
            )}
            <span className="hidden sm:inline">{share ? '공유' : '다운로드'}</span>
          </button>
        ) : (
          <span className="w-11" />
        )}
      </div>
      <div
        ref={stage}
        className="relative min-h-0 flex-1 touch-none overflow-hidden select-none"
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onDoubleClick={(e) => toggleZoom(e.clientX, e.clientY)}
        onWheel={onWheel}
        data-testid="media-viewer-stage"
        data-scale={view.scale.toFixed(2)}
      >
        <img
          src={src}
          alt={alt}
          draggable={false}
          className="absolute inset-0 m-auto max-h-full max-w-full object-contain"
          style={{
            transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})`,
            transition: pointers.current.size ? 'none' : 'transform 120ms ease-out',
          }}
        />
      </div>
      {(saveError || footer) && (
        <div className="pb-safe shrink-0 px-4 py-2 text-center text-[13px]" role="status">
          {saveError && <span className="text-[#f59a94]">{saveError}</span>}
          {footer}
        </div>
      )}
    </div>,
    document.body,
  )
}
