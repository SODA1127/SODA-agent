import { useEffect, useRef, useState } from 'react'
import { CopyIcon, XIcon } from '../icons'

export type MediaKind = 'image' | 'video'

/**
 * Full-screen viewer for an image or a video held as an object URL (or any same-origin URL).
 * Pinch-zoom is the browser's own (touch-action), video plays inline. "저장" uses the Web Share
 * API with the file when the device has it (iOS: save to Photos), else a download link.
 * Shared by console→session attachments and session→console media.
 */
export function MediaViewer({ src, kind, name, onClose }: { src: string; kind: MediaKind; name: string; onClose: () => void }) {
  const close = useRef<HTMLButtonElement>(null)
  const [shareError, setShareError] = useState(false)

  useEffect(() => {
    close.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  const share = async () => {
    try {
      const blob = await (await fetch(src)).blob()
      const file = new File([blob], name, { type: blob.type })
      if (navigator.canShare?.({ files: [file] })) {
        await navigator.share({ files: [file], title: name })
        return
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === 'AbortError') return // the user closed the sheet
      setShareError(true)
    }
    const a = document.createElement('a')
    a.href = src
    a.download = name
    a.click()
  }

  return (
    <div className="fixed inset-0 z-[70] flex flex-col bg-black text-white" role="dialog" aria-modal="true" aria-label={name} data-testid="media-viewer">
      <div className="pt-safe flex items-center gap-2 px-2">
        <p className="min-w-0 flex-1 truncate px-2 font-mono text-[12.5px] opacity-85">{name}</p>
        <button
          type="button"
          onClick={() => void share()}
          data-testid="media-share"
          className="inline-flex min-h-11 items-center gap-1.5 rounded-lg px-3 text-[13px] font-medium hover:bg-white/10"
        >
          <CopyIcon size={16} />
          {shareError ? '다시 저장' : '저장·공유'}
        </button>
        <button
          ref={close}
          type="button"
          onClick={onClose}
          aria-label="닫기"
          data-testid="media-close"
          className="inline-flex h-11 w-11 items-center justify-center rounded-lg hover:bg-white/10"
        >
          <XIcon size={20} />
        </button>
      </div>
      <div className="pb-safe flex min-h-0 flex-1 items-center justify-center overflow-auto p-2" style={{ touchAction: 'pan-x pan-y pinch-zoom' }} onClick={(e) => e.target === e.currentTarget && onClose()}>
        {kind === 'image' ? (
          <img src={src} alt={name} className="max-h-full max-w-full object-contain" />
        ) : (
          <video src={src} controls playsInline autoPlay className="max-h-full max-w-full" aria-label={name} />
        )}
      </div>
    </div>
  )
}
