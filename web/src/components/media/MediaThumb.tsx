import { useState } from 'react'
import { cx } from '../../lib/format'
import { FilmIcon, ImageIcon } from '../icons'
import { MediaViewer, type MediaKind } from './MediaViewer'

/**
 * A tappable thumbnail (image, or a video's first frame) that opens the full-screen viewer.
 * Without a `src` it is a chip with the file name (e.g. after a reload, when only the path is known).
 */
export function MediaThumb({
  src,
  kind,
  name,
  caption,
  className,
}: {
  src?: string
  kind: MediaKind
  name: string
  /** Extra text after the name on a chip, e.g. "프레임 4장". */
  caption?: string
  className?: string
}) {
  const [open, setOpen] = useState(false)
  if (!src) {
    const Icon = kind === 'video' ? FilmIcon : ImageIcon
    return (
      <span
        className={cx('inline-flex max-w-full min-h-8 items-center gap-1.5 rounded-full border border-current/25 px-2.5 text-[12.5px]', className)}
        data-testid="media-chip"
        title={name}
      >
        <Icon size={14} className="shrink-0" />
        <span className="min-w-0 truncate font-mono">{name}</span>
        {caption && <span className="shrink-0 opacity-75">· {caption}</span>}
      </span>
    )
  }
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`${name} 크게 보기`}
        data-testid="media-thumb"
        className={cx('relative block h-20 w-20 shrink-0 overflow-hidden rounded-xl border border-black/10 bg-black/10', className)}
      >
        {kind === 'image' ? (
          <img src={src} alt="" className="h-full w-full object-cover" />
        ) : (
          <>
            <video src={`${src}#t=0.1`} muted playsInline preload="metadata" className="h-full w-full object-cover" />
            <span className="absolute inset-0 flex items-center justify-center bg-black/20">
              <span className="inline-flex h-8 w-8 items-center justify-center rounded-full bg-black/55 text-white">
                <FilmIcon size={16} />
              </span>
            </span>
          </>
        )}
      </button>
      {open && <MediaViewer src={src} kind={kind} name={name} onClose={() => setOpen(false)} />}
    </>
  )
}
