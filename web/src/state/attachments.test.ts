import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/ConsoleApi'
import { ATTACH_CHUNK_BYTES } from '../api/types'
import { Sha256, toBase64 } from '../lib/sha256'
import { attachProblem, mimeOf, splitAttachments, uploadAttachment, UploadCancelled, withAttachmentBlock } from './attachments'

const hex = (b: ArrayBuffer) => Array.from(new Uint8Array(b), (x) => x.toString(16).padStart(2, '0')).join('')

describe('Sha256', () => {
  it('matches SubtleCrypto for edge lengths and split updates', async () => {
    for (const n of [0, 1, 55, 56, 63, 64, 65, 127, 128, 1000, 70_001]) {
      const data = crypto.getRandomValues(new Uint8Array(Math.min(n, 65536)))
      const full = n > 65536 ? new Uint8Array(n).map((_, i) => data[i % data.length]) : data
      const want = hex(await crypto.subtle.digest('SHA-256', full))
      expect(new Sha256().update(full).hex(), `n=${n}`).toBe(want)
      const h = new Sha256()
      for (let i = 0; i < full.length; i += 37) h.update(full.subarray(i, i + 37))
      expect(h.hex(), `split n=${n}`).toBe(want)
    }
  })

  it('base64 of large byte arrays', () => {
    const b = new Uint8Array(100_000).map((_, i) => i % 251)
    expect(atob(toBase64(b)).length).toBe(100_000)
    expect(toBase64(new Uint8Array([0xff, 0, 1]))).toBe('/wAB')
  })
})

describe('attachment checks and the 첨부 block', () => {
  it('allows only images and mp4/mov, with caps; mime from the extension when empty', () => {
    expect(attachProblem({ name: 'a.png', type: 'image/png', size: 10 })).toBeNull()
    expect(attachProblem({ name: 'IMG_1.HEIC', type: '', size: 10 })).toBeNull()
    expect(mimeOf({ name: 'clip.mov', type: '' })).toBe('video/quicktime')
    expect(attachProblem({ name: 'a.svg', type: 'image/svg+xml', size: 10 })).toMatch(/만 됩니다/)
    expect(attachProblem({ name: 'a.sh', type: 'text/x-sh', size: 10 })).toMatch(/만 됩니다/)
    expect(attachProblem({ name: 'a.jpg', type: 'image/jpeg', size: 21 * 1024 * 1024 })).toMatch(/20 MB/)
    expect(attachProblem({ name: 'a.mp4', type: 'video/mp4', size: 150 * 1024 * 1024 })).toBeNull()
    expect(attachProblem({ name: 'a.mp4', type: 'video/mp4', size: 201 * 1024 * 1024 })).toMatch(/200 MB/)
  })

  it('builds the block Claude reads and splits it back into chips', () => {
    const text = withAttachmentBlock('이거 봐줘', [
      { kind: 'image', files: ['.soda-attachments/20261126-101010-aa11bb.png'] },
      { kind: 'video', files: ['.soda-attachments/20261126-101011-cc22dd-f1.jpg', '.soda-attachments/20261126-101011-cc22dd-f2.jpg'], original: '.soda-attachments/20261126-101011-cc22dd.mov' },
    ])
    expect(text).toBe(
      '이거 봐줘\n\n첨부:\n- .soda-attachments/20261126-101010-aa11bb.png\n- .soda-attachments/20261126-101011-cc22dd-f1.jpg\n- .soda-attachments/20261126-101011-cc22dd-f2.jpg\n- (원본 영상) .soda-attachments/20261126-101011-cc22dd.mov',
    )
    const { text: body, chips } = splitAttachments(text)
    expect(body).toBe('이거 봐줘')
    expect(chips).toEqual([
      { path: '.soda-attachments/20261126-101010-aa11bb.png', name: '20261126-101010-aa11bb.png', kind: 'image' },
      { path: '.soda-attachments/20261126-101011-cc22dd.mov', name: '20261126-101011-cc22dd.mov', kind: 'video', frames: 2 },
    ])
    expect(splitAttachments(withAttachmentBlock('', [{ kind: 'image', files: ['.soda-attachments/x.png'] }])).text).toBe('')
    // A look-alike block with other paths is left as text.
    const fake = '봐\n\n첨부:\n- /etc/passwd'
    expect(splitAttachments(fake)).toEqual({ text: fake, chips: [] })
  })
})

function fakeApi({ failAt = -1 } = {}) {
  const chunks: { index: number; data: string }[] = []
  const api = {
    beginAttachment: vi.fn(async () => {}),
    sendAttachmentChunk: vi.fn(async (_u: string, index: number, data: string) => {
      if (index === failAt) throw new ApiError(502, 'x', 'runner_error')
      chunks.push({ index, data })
    }),
    endAttachment: vi.fn(async () => ({ kind: 'image' as const, files: ['.soda-attachments/a.png'] })),
    abortAttachment: vi.fn(async () => {}),
  }
  return { api, chunks }
}
const guard = <T,>(a: () => Promise<T>) => a()

describe('uploadAttachment', () => {
  const bytes = new Uint8Array(ATTACH_CHUNK_BYTES * 2 + 123).map((_, i) => (i * 7) % 256)
  const file = new File([bytes], '내 사진.png', { type: 'image/png' })

  it('hashes, then sends ordered 512 KiB base64 chunks with progress, then ends', async () => {
    const { api, chunks } = fakeApi()
    const progress: number[] = []
    const out = await uploadAttachment(api, guard, 's1', file, { onProgress: (p) => progress.push(p) })
    expect(out.files).toEqual(['.soda-attachments/a.png'])
    const [, meta] = api.beginAttachment.mock.calls[0] as unknown as [string, { uploadId: string; size: number; sha256: string; mime: string }]
    expect(meta.uploadId).toMatch(/^[a-f0-9]{32}$/)
    expect(meta.size).toBe(bytes.length)
    expect(meta.mime).toBe('image/png')
    expect(meta.sha256).toBe(hex(await crypto.subtle.digest('SHA-256', bytes)))
    expect(chunks.map((c) => c.index)).toEqual([0, 1, 2])
    expect(chunks.map((c) => atob(c.data).length)).toEqual([ATTACH_CHUNK_BYTES, ATTACH_CHUNK_BYTES, 123])
    expect(progress.at(-1)).toBe(1)
    expect(api.abortAttachment).not.toHaveBeenCalled()
  })

  it('a failed chunk aborts the upload on the runner', async () => {
    const { api } = fakeApi({ failAt: 1 })
    await expect(uploadAttachment(api, guard, 's1', file)).rejects.toMatchObject({ code: 'runner_error' })
    expect(api.abortAttachment).toHaveBeenCalledTimes(1)
    expect(api.endAttachment).not.toHaveBeenCalled()
  })

  it('cancel (abort signal) stops between chunks and aborts', async () => {
    const { api } = fakeApi()
    const ctrl = new AbortController()
    const p = uploadAttachment(api, guard, 's1', file, { signal: ctrl.signal, onProgress: () => ctrl.abort() })
    await expect(p).rejects.toBeInstanceOf(UploadCancelled)
    expect(api.sendAttachmentChunk).toHaveBeenCalledTimes(1)
    expect(api.abortAttachment).toHaveBeenCalledTimes(1)
  })
})
