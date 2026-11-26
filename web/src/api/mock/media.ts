// Fake media for MockApi: a dark-mode screenshot, a short WebM clip with its poster, and a file that
// is gone. Frames go through the real MediaAssembler (same checks as the http path).
import { MEDIA_CHUNK_BYTES, MediaAssembler, MediaFetchError, sha256Hex } from '../mediaTransfer'
import type { CmuxMediaBlob, CmuxMediaFrame, FetchMediaOptions } from '../types'

const ROOT = '/Users/me/projects/briefing-web'

export const MOCK_MEDIA_REFS = {
  /** The user's pasted screenshot (inline). */
  pasted: '3:0',
  /** `shots/card-dark.png`, made with Playwright (file). */
  card: 'p:4be1d7c0a39f2e15',
  /** `shots/toggle-dark.webm` (file, video). */
  clip: 'p:91c2e0b7d4a6f388',
  /** A screenshot that was deleted since (file, not_found). */
  gone: 'p:0d3a5e9f7c1b2a64',
} as const

/** Files the users-api session referenced (download chips). */
export const MOCK_FILE_REFS = {
  report: 'p:7d2f0a9c1e4b6835',
  logs: 'p:b31e8c2f9a07d564',
  env: 'p:e5a90d3c7f1b2468',
  dump: 'p:2c8f4e1a6b9d0375',
} as const

export const MOCK_FILE_PATHS = {
  report: '/Users/me/projects/users-api/reports/flaky-sort.pdf',
  logs: '/private/tmp/users-api-logs.zip',
  env: '/Users/me/projects/users-api/.env',
  dump: '/Users/me/projects/users-api/dumps/prod-snapshot.sql.gz',
}

type FileEntry = { bytes: () => Uint8Array } | { error: string }

const filler = (head: string, n: number) => {
  const out = new Uint8Array(n)
  for (let i = 0; i < n; i++) out[i] = (i * 131 + 7) & 0xff
  out.set(Uint8Array.from(head, (c) => c.charCodeAt(0)))
  return out
}

const FILES: Record<string, FileEntry> = {
  [MOCK_FILE_REFS.report]: { bytes: () => filler('%PDF-1.4\n% mock report\n', 240 * 1024) },
  [MOCK_FILE_REFS.logs]: { bytes: () => filler('PK\x03\x04', 560 * 1024) },
  [MOCK_FILE_REFS.env]: { error: 'sensitive' },
  [MOCK_FILE_REFS.dump]: { error: 'too_large' },
}

export const MOCK_MEDIA_PATHS = {
  card: `${ROOT}/shots/card-dark.png`,
  clip: `${ROOT}/shots/toggle-dark.webm`,
  gone: '/private/tmp/flaky-timeline.png',
}

type Asset = 'CARD_DARK_PNG' | 'TOGGLE_DARK_WEBM' | 'TOGGLE_DARK_POSTER_JPG'
type Entry = { asset: Asset; mime: string; poster?: Asset } | { error: string }

const MEDIA: Record<string, Entry> = {
  [MOCK_MEDIA_REFS.pasted]: { asset: 'CARD_DARK_PNG', mime: 'image/png' },
  [MOCK_MEDIA_REFS.card]: { asset: 'CARD_DARK_PNG', mime: 'image/png' },
  [MOCK_MEDIA_REFS.clip]: { asset: 'TOGGLE_DARK_WEBM', mime: 'video/webm', poster: 'TOGGLE_DARK_POSTER_JPG' },
  [MOCK_MEDIA_REFS.gone]: { error: 'not_found' },
}

async function load(asset: Asset): Promise<Uint8Array> {
  const assets = await import('./mediaAssets')
  return Uint8Array.from(atob(assets[asset]), (c) => c.charCodeAt(0))
}

function toB64(bytes: Uint8Array): string {
  let s = ''
  for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(s)
}

export interface MockMediaContext {
  online: () => boolean
  /** ms to wait between chunks (scaled by playback speed). */
  chunkDelay: (mime: string) => number
  sleep: (ms: number) => Promise<void>
}

/** Plays a fetch the way the runner would: begin → small chunks → end, through MediaAssembler. */
export async function mockFetchMedia(ctx: MockMediaContext, ref: string, opts: FetchMediaOptions = {}): Promise<CmuxMediaBlob> {
  if (!ctx.online()) throw new MediaFetchError('runner_offline')
  const entry = MEDIA[ref]
  if (!entry) throw new MediaFetchError('unknown_ref')
  if ('error' in entry) throw new MediaFetchError(entry.error)
  const asset = opts.variant === 'poster' ? entry.poster : entry.asset
  if (!asset) throw new MediaFetchError('bad_request')
  const mime = opts.variant === 'poster' ? 'image/jpeg' : entry.mime
  return play(ctx, ref, mime, await load(asset), opts)
}

/** A download (the caller checked the step-up): the original bytes of a file or media ref. */
export async function mockDownload(ctx: MockMediaContext, ref: string, opts: FetchMediaOptions = {}): Promise<CmuxMediaBlob> {
  if (!ctx.online()) throw new MediaFetchError('runner_offline')
  const file = FILES[ref]
  if (file) {
    if ('error' in file) throw new MediaFetchError(file.error)
    return play(ctx, ref, 'application/octet-stream', file.bytes(), opts, 'file')
  }
  const entry = MEDIA[ref]
  if (!entry) throw new MediaFetchError('unknown_ref')
  if ('error' in entry) throw new MediaFetchError(entry.error)
  return play(ctx, ref, entry.mime, await load(entry.asset), opts)
}

async function play(ctx: MockMediaContext, ref: string, mime: string, bytes: Uint8Array, opts: FetchMediaOptions, pace = mime): Promise<CmuxMediaBlob> {
  const asm = new MediaAssembler(opts.onProgress)
  const frames: CmuxMediaFrame[] = [{ type: 'media_begin', reqId: 'mock', ref, mime, size: bytes.length }]
  // Small chunks so progress shows (the runner sends 512 KiB).
  const step = Math.min(MEDIA_CHUNK_BYTES, Math.max(1024, Math.ceil(bytes.length / 12)))
  for (let i = 0, off = 0; off < bytes.length; i++, off += step) {
    frames.push({ type: 'media_chunk', reqId: 'mock', index: i, data: toB64(bytes.subarray(off, off + step)) })
  }
  frames.push({ type: 'media_end', reqId: 'mock', sha256: await sha256Hex(bytes) })
  for (const f of frames) {
    if (opts.signal?.aborted) throw new MediaFetchError('cancelled')
    if (f.type === 'media_chunk') await ctx.sleep(ctx.chunkDelay(pace))
    const r = await asm.handle(f)
    if (r && typeof r === 'object') return r
  }
  throw new MediaFetchError('bad_frame')
}
