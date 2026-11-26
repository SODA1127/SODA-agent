// Media fetch over a session stream socket: fetch_media → media_begin → media_chunk × N (each acked)
// → media_end{sha256}, or media_error. The bytes are put together here and checked against the sha.
import type { CmuxMediaBlob, CmuxMediaFrame, FetchMediaOptions } from './types'

/** Raw bytes per chunk (the runner's CHUNK_BYTES). */
export const MEDIA_CHUNK_BYTES = 512 * 1024
/** No frame for this long: give up, so a lost reply shows an error (the hub's own limit is 25 s). */
export const MEDIA_IDLE_MS = 30_000

export class MediaFetchError extends Error {
  readonly reason: string
  constructor(reason: string) {
    super(reason)
    this.reason = reason
  }
}

/** Short Korean text for a download (fetch_file) error. */
export function downloadErrorText(reason: string): string {
  switch (reason) {
    case 'too_large':
      return '너무 커요 (100MB 초과)'
    case 'sensitive':
    case 'hardlink':
      return '보안상 받을 수 없는 파일이에요'
    case 'stepup_required':
      return '인증이 필요해요'
    case 'quota_exceeded':
      return '한 시간 다운로드 한도(500MB)를 넘었어요'
    case 'not_regular':
      return '파일이 아니에요'
    default:
      return mediaErrorText(reason)
  }
}

/** Short Korean text for a fetch error. */
export function mediaErrorText(reason: string): string {
  switch (reason) {
    case 'not_found':
    case 'gone':
      return '파일이 없어요'
    case 'too_large':
      return '너무 커요'
    case 'sensitive':
    case 'hardlink':
      return '보안상 볼 수 없는 파일이에요'
    case 'stepup_required':
      return '인증이 필요해요'
    case 'unknown_ref':
    case 'outside_roots':
    case 'symlink':
    case 'not_regular':
      return '볼 수 없는 파일이에요'
    case 'bad_type':
      return '이미지나 영상이 아니에요'
    case 'remote_disabled':
      return 'Mac에서 원격 제어가 꺼져 있어요'
    case 'runner_offline':
    case 'disconnected':
      return 'Mac 실행기와 연결이 끊겼어요'
    case 'rate_limited':
    case 'busy':
      return '요청이 많아요. 잠시 뒤 다시 해 보세요'
    case 'timeout':
      return '응답이 없어요'
    case 'sha_mismatch':
    case 'bad_frame':
      return '받은 파일이 깨졌어요'
    case 'no_poster':
      return '미리보기가 없어요'
    default:
      return '불러오지 못했어요'
  }
}

/** The short reason of any error a fetch or download can throw. */
export function errorReason(e: unknown): string {
  if (e instanceof MediaFetchError) return e.reason
  const code = (e as { code?: unknown; status?: unknown } | null)?.code
  if (typeof code === 'string' && code) return code
  return 'failed'
}

export function newMediaReqId(): string {
  const b = crypto.getRandomValues(new Uint8Array(12))
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
}

function fromBase64(s: string): Uint8Array {
  const bin = atob(s)
  const out = new Uint8Array(bin.length)
  for (let i = 0; i < bin.length; i++) out[i] = bin.charCodeAt(i)
  return out
}

export async function sha256Hex(data: Uint8Array): Promise<string> {
  const d = await crypto.subtle.digest('SHA-256', data as Uint8Array<ArrayBuffer>)
  return Array.from(new Uint8Array(d), (x) => x.toString(16).padStart(2, '0')).join('')
}

/**
 * Puts the chunks of one transfer together. `handle` returns the chunk index to ack, `null`
 * for frames without an ack, or the finished blob (after the sha check) for `media_end`.
 * Throws MediaFetchError on media_error or on any frame that does not fit.
 */
export class MediaAssembler {
  private buf: Uint8Array | null = null
  private mime = ''
  private size = 0
  private received = 0
  private next = 0
  private readonly onProgress?: (received: number, total: number) => void

  constructor(onProgress?: (received: number, total: number) => void) {
    this.onProgress = onProgress
  }

  async handle(f: CmuxMediaFrame): Promise<number | null | CmuxMediaBlob> {
    switch (f.type) {
      case 'media_error':
        throw new MediaFetchError(f.reason)
      case 'media_begin':
        if (this.buf) throw new MediaFetchError('bad_frame')
        this.mime = f.mime
        this.size = f.size
        this.buf = new Uint8Array(f.size)
        this.onProgress?.(0, f.size)
        return null
      case 'media_chunk': {
        if (!this.buf || f.index !== this.next) throw new MediaFetchError('bad_frame')
        const bytes = fromBase64(f.data)
        if (this.received + bytes.length > this.size || bytes.length > MEDIA_CHUNK_BYTES) throw new MediaFetchError('bad_frame')
        this.buf.set(bytes, this.received)
        this.received += bytes.length
        this.next += 1
        this.onProgress?.(this.received, this.size)
        return f.index
      }
      case 'media_end': {
        if (!this.buf || this.received !== this.size) throw new MediaFetchError('bad_frame')
        if ((await sha256Hex(this.buf)) !== f.sha256) throw new MediaFetchError('sha_mismatch')
        const blob = new Blob([this.buf as Uint8Array<ArrayBuffer>], { type: this.mime })
        this.buf = null
        return { blob, mime: this.mime, size: this.size }
      }
    }
  }
}

/** The stream socket of one session, as the fetch sees it. */
export interface MediaChannel {
  send(text: string): void
  /** Frames for `reqId`, and a call when the socket closes. Returns an unregister function. */
  listen(reqId: string, onFrame: (f: CmuxMediaFrame) => void, onClose: () => void): () => void
}

/** One fetch over a channel: sends fetch_media, acks every chunk, resolves with the checked blob. */
export function fetchOverChannel(
  channel: MediaChannel,
  sessionId: string,
  ref: string,
  opts: FetchMediaOptions = {},
  idleMs = MEDIA_IDLE_MS,
  /** A download instead of a preview: fetch_file with the step-up ticket. */
  download?: { ticket: string },
): Promise<CmuxMediaBlob> {
  return new Promise<CmuxMediaBlob>((resolve, reject) => {
    const reqId = newMediaReqId()
    const asm = new MediaAssembler(opts.onProgress)
    let done = false
    let timer: ReturnType<typeof setTimeout> | undefined
    let queue = Promise.resolve()
    const finish = (err: MediaFetchError | null, value?: CmuxMediaBlob) => {
      if (done) return
      done = true
      clearTimeout(timer)
      unlisten()
      opts.signal?.removeEventListener('abort', onAbort)
      if (err) reject(err)
      else resolve(value!)
    }
    const arm = () => {
      clearTimeout(timer)
      timer = setTimeout(() => {
        safeSend({ type: 'media_cancel', reqId })
        finish(new MediaFetchError('timeout'))
      }, idleMs)
    }
    const safeSend = (msg: unknown): boolean => {
      try {
        channel.send(JSON.stringify(msg))
        return true
      } catch {
        return false // socket closing: onClose ends the fetch
      }
    }
    const onAbort = () => {
      safeSend({ type: 'media_cancel', reqId })
      finish(new MediaFetchError('cancelled'))
    }
    const unlisten = channel.listen(
      reqId,
      (f) => {
        arm()
        // Frames are handled one after another (the sha check is async).
        queue = queue.then(async () => {
          if (done) return
          try {
            const r = await asm.handle(f)
            if (typeof r === 'number') safeSend({ type: 'media_ack', reqId, index: r })
            else if (r) finish(null, r)
          } catch (e) {
            if (f.type !== 'media_error') safeSend({ type: 'media_cancel', reqId })
            finish(e instanceof MediaFetchError ? e : new MediaFetchError('bad_frame'))
          }
        })
      },
      () => finish(new MediaFetchError('disconnected')),
    )
    if (opts.signal?.aborted) return onAbort()
    opts.signal?.addEventListener('abort', onAbort)
    arm()
    const ask = download
      ? { type: 'fetch_file', reqId, sessionId, ref, ticket: download.ticket }
      : { type: 'fetch_media', reqId, sessionId, ref, ...(opts.variant ? { variant: opts.variant } : {}) }
    if (!safeSend(ask)) {
      finish(new MediaFetchError('disconnected'))
    }
  })
}
