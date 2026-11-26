import { useState } from 'react'
import { useApi } from '../../api/ApiContext'
import { downloadErrorText, errorReason, mediaErrorText } from '../../api/mediaTransfer'
import { cx } from '../../lib/format'
import { isStepUpCancelled, useStepUp } from '../../state/StepUpContext'
import { BrokenImageIcon, DownloadIcon, ImageIcon, PlayIcon, RetryIcon } from './mediaIcons'
import { MediaViewer } from './MediaViewer'
import { useSessionMedia, type SessionMedia } from './mediaStore'
import { saveBlob, saveName } from './save'
import { useMediaLoad, useNearViewport, type MediaLoad } from './useMediaLoad'

/** What a media bubble needs from a chat item. */
export interface MediaItemView {
  ref: string
  mime: string
  source: 'inline' | 'file'
  role: 'user' | 'assistant'
  name?: string
}

/**
 * Saving the original leaves the Mac like any download: step-up, then fetch_file. Showing it does not.
 */
function useOriginalDownload(sessionId: string, item: MediaItemView, mime: () => string) {
  const api = useApi()
  const { guard } = useStepUp()
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState<string>()
  const save = async () => {
    setSaving(true)
    setError(undefined)
    try {
      const got = await guard(() => api.downloadCmuxFile(sessionId, item.ref))
      await saveBlob(got.blob, saveName(item.name, item.ref, got.mime || mime()))
    } catch (e) {
      if (!isStepUpCancelled(e)) setError(downloadErrorText(errorReason(e)))
    } finally {
      setSaving(false)
    }
  }
  return { save, saving, error }
}

/** An image or video Claude showed or made: lazy thumbnail → full-screen viewer, or poster → inline video. */
export function MediaBubble({ sessionId, item }: { sessionId: string; item: MediaItemView }) {
  const store = useSessionMedia(sessionId)
  const user = item.role === 'user'
  const video = item.mime.startsWith('video/')
  const [box, near] = useNearViewport<HTMLDivElement>()
  return (
    <div
      ref={box}
      className={cx('flex flex-col', user ? 'items-end pl-10' : 'items-start pr-6 lg:pr-12')}
      data-testid="bubble-media"
      data-kind={video ? 'video' : 'image'}
    >
      {video ? (
        <VideoTile store={store} item={item} near={near} sessionId={sessionId} />
      ) : (
        <ImageTile store={store} item={item} near={near} sessionId={sessionId} />
      )}
      {item.name && (
        <div className="mt-1 max-w-full truncate px-1 text-[11px] text-faint" data-testid="media-caption" title={item.name}>
          {item.name}
        </div>
      )}
    </div>
  )
}

const percent = (l: MediaLoad) => (l.status === 'loading' && l.total > 0 ? Math.floor((l.received / l.total) * 100) : 0)

function Skeleton({ load, video = false }: { load: MediaLoad; video?: boolean }) {
  const pct = percent(load)
  return (
    <div
      data-testid="media-skeleton"
      role="status"
      aria-label="불러오는 중"
      className={cx(
        'relative flex items-center justify-center overflow-hidden rounded-2xl border border-border bg-surface-2 text-faint',
        video ? 'aspect-video w-[280px] max-w-full sm:w-[360px]' : 'h-[180px] w-[240px] max-w-full sm:h-[210px] sm:w-[280px]',
      )}
    >
      <div className="absolute inset-0 animate-pulse bg-gradient-to-br from-transparent via-border/40 to-transparent" />
      <ImageIcon size={28} className="relative" />
      {pct > 0 && <span className="absolute right-2 bottom-1.5 font-mono text-[11px] tabular-nums">{pct}%</span>}
    </div>
  )
}

function ErrorBox({ reason, onRetry, video = false }: { reason: string; onRetry: () => void; video?: boolean }) {
  return (
    <div
      data-testid="media-error"
      data-reason={reason}
      role="alert"
      className={cx(
        'flex max-w-full flex-col items-start rounded-2xl border border-border bg-surface px-3.5 pt-3 pb-1',
        video ? 'w-[280px] sm:w-[360px]' : 'w-[240px] sm:w-[280px]',
      )}
    >
      <span className="flex items-center gap-2 text-[14px] text-muted">
        <BrokenImageIcon size={18} className="shrink-0" />
        {mediaErrorText(reason)}
      </span>
      <button
        type="button"
        onClick={onRetry}
        data-testid="media-retry"
        className="-ml-2 inline-flex min-h-11 items-center gap-1.5 rounded-md px-2 text-[13px] font-medium text-accent"
      >
        <RetryIcon size={15} />
        다시 시도
      </button>
    </div>
  )
}

function ImageTile({ store, item, near, sessionId }: { store: SessionMedia; item: MediaItemView; near: boolean; sessionId: string }) {
  const { load, retry } = useMediaLoad(store, item.ref, undefined, near)
  const [open, setOpen] = useState(false)
  const original = useOriginalDownload(sessionId, item, () => (load.status === 'ready' ? load.media.mime : item.mime))
  if (load.status === 'error') return <ErrorBox reason={load.reason} onRetry={retry} />
  if (load.status !== 'ready') return <Skeleton load={load} />
  const alt = item.name ?? 'Claude가 본 이미지'
  return (
    <>
      <button
        type="button"
        onClick={() => setOpen(true)}
        aria-label={`${item.name ?? '이미지'} 크게 보기`}
        className="block max-w-full overflow-hidden rounded-2xl border border-border bg-surface-2"
      >
        <img
          data-testid="media-image"
          src={load.media.url}
          alt={alt}
          className="block max-h-[320px] w-auto max-w-full object-contain sm:max-h-[360px] lg:max-w-[440px]"
        />
      </button>
      {open && (
        <MediaViewer
          src={load.media.url}
          alt={alt}
          name={item.name}
          onClose={() => setOpen(false)}
          onSave={() => void original.save()}
          saving={original.saving}
          saveError={original.error}
        />
      )}
    </>
  )
}

function VideoTile({ store, item, near, sessionId }: { store: SessionMedia; item: MediaItemView; near: boolean; sessionId: string }) {
  const original = useOriginalDownload(sessionId, item, () => item.mime)
  const poster = useMediaLoad(store, item.ref, 'poster', near)
  const [wanted, setWanted] = useState(false)
  const clip = useMediaLoad(store, item.ref, undefined, wanted)
  const posterUrl = poster.load.status === 'ready' ? poster.load.media.url : undefined

  if (clip.load.status === 'ready') {
    return (
      <div className="flex max-w-full flex-col items-start">
        <video
          data-testid="media-video"
          src={clip.load.media.url}
          poster={posterUrl}
          playsInline
          controls
          autoPlay
          className="block aspect-video w-[280px] max-w-full rounded-2xl bg-black sm:w-[360px] lg:w-[440px]"
        />
        <button
          type="button"
          onClick={() => void original.save()}
          disabled={original.saving}
          data-testid="media-video-download"
          className="-ml-1 inline-flex min-h-11 items-center gap-1.5 rounded-md px-1.5 text-[12.5px] font-medium text-accent disabled:opacity-60"
        >
          <DownloadIcon size={15} />
          {original.saving ? '받는 중…' : '원본 받기'}
        </button>
        {original.error && (
          <span role="alert" className="px-1 text-[12.5px] text-fail">
            {original.error}
          </span>
        )}
      </div>
    )
  }
  if (clip.load.status === 'error') {
    return (
      <ErrorBox
        video
        reason={clip.load.reason}
        onRetry={() => {
          clip.retry()
          setWanted(true)
        }}
      />
    )
  }
  if (!wanted && poster.load.status !== 'ready' && poster.load.status !== 'error') return <Skeleton load={{ status: 'idle' }} video />

  const loading = clip.load.status === 'loading'
  const pct = percent(clip.load)
  return (
    <div
      data-testid="media-video-poster"
      className="relative aspect-video w-[280px] max-w-full overflow-hidden rounded-2xl border border-border bg-[#0e0f12] sm:w-[360px] lg:w-[440px]"
    >
      {posterUrl && <img src={posterUrl} alt="" className="absolute inset-0 h-full w-full object-cover" />}
      {loading ? (
        <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-black/45 text-white" role="status">
          <span className="font-mono text-[13px] tabular-nums" data-testid="media-progress-text">
            {pct}%
          </span>
          <div className="h-1.5 w-2/3 overflow-hidden rounded-full bg-white/25">
            <div data-testid="media-progress" className="h-full rounded-full bg-white transition-[width]" style={{ width: `${pct}%` }} />
          </div>
          <button
            type="button"
            onClick={() => {
              clip.cancel()
              setWanted(false)
            }}
            className="mt-1 min-h-11 rounded-md px-3 text-[13px] font-medium text-white/90 underline underline-offset-2"
          >
            취소
          </button>
        </div>
      ) : (
        <button
          type="button"
          onClick={() => setWanted(true)}
          aria-label={`${item.name ?? '영상'} 재생`}
          data-testid="media-play"
          className="absolute inset-0 flex items-center justify-center bg-black/20 hover:bg-black/30"
        >
          <span className="flex h-14 w-14 items-center justify-center rounded-full bg-black/60 text-white shadow-lg ring-1 ring-white/30">
            <PlayIcon size={26} className="translate-x-0.5" />
          </span>
        </button>
      )}
    </div>
  )
}
