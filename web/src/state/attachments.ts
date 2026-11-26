import type { ConsoleApi } from '../api/ConsoleApi'
import {
  ATTACH_CHUNK_BYTES,
  ATTACH_IMAGE_MAX_BYTES,
  ATTACH_MAX_FILES,
  ATTACH_MIMES,
  ATTACH_VIDEO_MAX_BYTES,
  type AttachmentStored,
} from '../api/types'
import { Sha256, toBase64 } from '../lib/sha256'

/**
 * Console → session attachments: checks, the chunked upload, the "첨부:" block the message
 * carries, and local thumbnails for bubbles of this visit.
 */

const EXT_MIME: Record<string, string> = {
  png: 'image/png', jpg: 'image/jpeg', jpeg: 'image/jpeg', webp: 'image/webp', gif: 'image/gif',
  heic: 'image/heic', heif: 'image/heif', mp4: 'video/mp4', m4v: 'video/mp4', mov: 'video/quicktime',
}

/** The MIME type to announce: the browser's, else from the extension (iOS can leave it empty). */
export function mimeOf(file: { name: string; type: string }): string {
  const t = file.type.toLowerCase()
  if (t === 'image/jpg') return 'image/jpeg'
  if (t) return t
  return EXT_MIME[file.name.split('.').pop()?.toLowerCase() ?? ''] ?? ''
}

/** Why a file cannot be attached, or null. The runner checks the content again (magic bytes). */
export function attachProblem(file: { name: string; type: string; size: number }): string | null {
  const mime = mimeOf(file)
  if (!(ATTACH_MIMES as readonly string[]).includes(mime)) return '이미지(png·jpeg·webp·gif·heic)나 영상(mp4·mov)만 됩니다'
  const video = mime.startsWith('video/')
  if (file.size <= 0) return '빈 파일입니다'
  if (file.size > (video ? ATTACH_VIDEO_MAX_BYTES : ATTACH_IMAGE_MAX_BYTES)) return video ? '영상은 200 MB까지입니다' : '이미지는 20 MB까지입니다'
  return null
}

export const MAX_FILES = ATTACH_MAX_FILES

export class UploadCancelled extends Error {
  constructor() {
    super('upload cancelled')
  }
}

const hex = (n: number) => Array.from(crypto.getRandomValues(new Uint8Array(n)), (b) => b.toString(16).padStart(2, '0')).join('')

async function sha256File(file: Blob, signal?: AbortSignal): Promise<string> {
  const h = new Sha256()
  for (let off = 0; off < file.size; off += 4 * ATTACH_CHUNK_BYTES) {
    if (signal?.aborted) throw new UploadCancelled()
    h.update(new Uint8Array(await file.slice(off, off + 4 * ATTACH_CHUNK_BYTES).arrayBuffer()))
  }
  return h.hex()
}

type Guard = <T>(action: () => Promise<T>) => Promise<T>

/**
 * Uploads one file: hash, begin, 512 KiB chunks in order (each waits for the runner's ack), end.
 * `onProgress` gets 0…1. Aborting (signal) or a failure tells the runner to drop the partial file.
 */
export async function uploadAttachment(
  api: Pick<ConsoleApi, 'beginAttachment' | 'sendAttachmentChunk' | 'endAttachment' | 'abortAttachment'>,
  guard: Guard,
  sessionId: string,
  file: File,
  { onProgress, signal }: { onProgress?: (fraction: number) => void; signal?: AbortSignal } = {},
): Promise<AttachmentStored> {
  const sha256 = await sha256File(file, signal)
  if (signal?.aborted) throw new UploadCancelled()
  const uploadId = hex(16)
  await guard(() => api.beginAttachment(sessionId, { uploadId, name: file.name, mime: mimeOf(file), size: file.size, sha256 }))
  try {
    let index = 0
    for (let off = 0; off < file.size; off += ATTACH_CHUNK_BYTES, index++) {
      if (signal?.aborted) throw new UploadCancelled()
      const bytes = new Uint8Array(await file.slice(off, off + ATTACH_CHUNK_BYTES).arrayBuffer())
      const i = index
      await guard(() => api.sendAttachmentChunk(uploadId, i, toBase64(bytes)))
      onProgress?.(Math.min(off + ATTACH_CHUNK_BYTES, file.size) / file.size)
    }
    if (signal?.aborted) throw new UploadCancelled()
    return await guard(() => api.endAttachment(uploadId))
  } catch (e) {
    void api.abortAttachment(uploadId).catch(() => {})
    throw e
  }
}

// ---- the "첨부:" block ------------------------------------------------------------------

const BLOCK_HEAD = '첨부:'
const ORIGINAL = '(원본 영상) '
const LINE_RE = /^- (\(원본 영상\) )?(\.soda-attachments\/[A-Za-z0-9._-]{1,128})$/

/** The message text with the paths Claude should read (relative to the session cwd). */
export function withAttachmentBlock(text: string, stored: AttachmentStored[]): string {
  if (!stored.length) return text
  const lines: string[] = []
  for (const s of stored) {
    for (const f of s.files) lines.push(`- ${f}`)
    if (s.original) lines.push(`- ${ORIGINAL}${s.original}`)
  }
  const block = [BLOCK_HEAD, ...lines].join('\n')
  return text.trim() ? `${text.trimEnd()}\n\n${block}` : block
}

export interface AttachmentChip {
  /** Path relative to the session cwd. */
  path: string
  name: string
  kind: 'image' | 'video'
  /** A video's frame count (the frames themselves are not shown as chips). */
  frames?: number
}

const FRAME_RE = /^(.*)-f(\d+)\.jpg$/

/** Splits a trailing "첨부:" block off a message. Text without a well-formed block is unchanged. */
export function splitAttachments(text: string): { text: string; chips: AttachmentChip[] } {
  const at = text.startsWith(`${BLOCK_HEAD}\n`) ? 0 : text.lastIndexOf(`\n\n${BLOCK_HEAD}\n`)
  if (at < 0) return { text, chips: [] }
  const head = at === 0 ? 0 : at + 2
  const lines = text.slice(head + BLOCK_HEAD.length + 1).split('\n')
  const parsed = lines.map((l) => LINE_RE.exec(l))
  if (!parsed.length || parsed.some((m) => !m)) return { text, chips: [] }
  const chips: AttachmentChip[] = []
  const frames = new Map<string, number>()
  for (const m of parsed as RegExpExecArray[]) {
    const path = m[2]
    const name = path.slice(path.lastIndexOf('/') + 1)
    const frame = FRAME_RE.exec(name)
    if (m[1]) chips.push({ path, name, kind: 'video' })
    else if (frame) frames.set(frame[1], (frames.get(frame[1]) ?? 0) + 1)
    else chips.push({ path, name, kind: 'image' })
  }
  for (const c of chips) {
    if (c.kind === 'video') c.frames = frames.get(c.name.replace(/\.[^.]+$/, '')) ?? 0
  }
  return { text: text.slice(0, at).trimEnd(), chips }
}

// ---- local thumbnails --------------------------------------------------------------------

/** Object URLs of files sent in this visit, by session and stored path. Revoked on chat unmount. */
const previews = new Map<string, Map<string, { url: string; kind: 'image' | 'video' }>>()

export function rememberPreview(sessionId: string, path: string, url: string, kind: 'image' | 'video'): void {
  let m = previews.get(sessionId)
  if (!m) previews.set(sessionId, (m = new Map()))
  m.set(path, { url, kind })
}

export function previewOf(sessionId: string, path: string): { url: string; kind: 'image' | 'video' } | undefined {
  return previews.get(sessionId)?.get(path)
}

export function revokePreviews(sessionId: string): void {
  const m = previews.get(sessionId)
  if (!m) return
  for (const { url } of m.values()) URL.revokeObjectURL(url)
  previews.delete(sessionId)
}
