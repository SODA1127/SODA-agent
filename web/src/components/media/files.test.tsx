import { fireEvent, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MediaFetchError } from '../../api/mediaTransfer'
import { MockApi } from '../../api/mock/MockApi'
import { MOCK_FILE_REFS, MOCK_MEDIA_REFS } from '../../api/mock/media'
import type { CmuxMediaBlob, FetchMediaOptions } from '../../api/types'
import { applyCmux, initialCmuxState } from '../../state/cmuxReducer'
import { renderWithApp } from '../../test/render'
import { FileChip, fileBadge, formatBytes } from './FileChip'
import { MediaBubble } from './MediaBubble'

const SID = 'sess-12345678'
const report = { ref: MOCK_FILE_REFS.report, name: 'flaky-sort.pdf', ext: 'pdf' }

let click: ReturnType<typeof vi.spyOn>
beforeEach(() => {
  let n = 0
  vi.stubGlobal('URL', Object.assign(URL, { createObjectURL: vi.fn(() => `blob:mock/${++n}`), revokeObjectURL: vi.fn() }))
  click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
})
afterEach(() => {
  click.mockRestore()
  vi.unstubAllGlobals()
})

const mock = (extra: ConstructorParameters<typeof MockApi>[0] = {}) => new MockApi({ latency: 0, autoStart: false, speed: 40, ...extra })

describe('FileChip', () => {
  it('step-up first, then progress, then a download with the size', async () => {
    const user = userEvent.setup()
    renderWithApp(<FileChip sessionId={SID} item={report} />, { api: mock() })
    expect(screen.getByTestId('file-meta')).toHaveTextContent('PDF · 눌러서 받기')
    await user.click(screen.getByRole('button', { name: 'flaky-sort.pdf 받기' }))
    await user.type(await screen.findByLabelText('인증 코드'), '123456')
    expect(await screen.findByTestId('file-progress')).toBeInTheDocument()
    await waitFor(() => expect(screen.getByTestId('bubble-file')).toHaveAttribute('data-state', 'saved'), { timeout: 5000 })
    expect(screen.getByTestId('file-meta')).toHaveTextContent('240 KB · 저장함')
    expect(click).toHaveBeenCalledTimes(1)
    const a = click.mock.instances[0] as unknown as HTMLAnchorElement
    expect(a.download).toBe('flaky-sort.pdf')
  })

  it('cancel stops it; closing the code modal sends nothing', async () => {
    const user = userEvent.setup()
    const api = mock({ stepUpActive: true, speed: 1 })
    renderWithApp(<FileChip sessionId={SID} item={report} />, { api })
    await user.click(screen.getByRole('button', { name: 'flaky-sort.pdf 받기' }))
    await user.click(await screen.findByTestId('file-cancel'))
    expect(screen.getByTestId('bubble-file')).toHaveAttribute('data-state', 'idle')
    expect(click).not.toHaveBeenCalled()
  })

  it.each([
    [MOCK_FILE_REFS.env, '.env', '보안상 받을 수 없는 파일이에요'],
    [MOCK_FILE_REFS.dump, 'prod-snapshot.sql.gz', '너무 커요 (100MB 초과)'],
    [MOCK_MEDIA_REFS.gone, 'flaky-timeline.png', '파일이 없어요'],
  ])('%s → %s shows "%s" with a retry', async (ref, name, text) => {
    const user = userEvent.setup()
    renderWithApp(<FileChip sessionId={SID} item={{ ref, name, ext: '' }} />, { api: mock({ stepUpActive: true }) })
    await user.click(screen.getByRole('button', { name: `${name} 받기` }))
    expect(await screen.findByTestId('file-error')).toHaveTextContent(text)
    expect(screen.getByTestId('file-retry')).toBeInTheDocument()
  })

  it('a runner that wants the step-up says 인증이 필요해요', async () => {
    const api = mock({ stepUpActive: true })
    Object.assign(api, { downloadCmuxFile: vi.fn().mockRejectedValue(new MediaFetchError('stepup_required')) })
    renderWithApp(<FileChip sessionId={SID} item={report} />, { api })
    fireEvent.click(screen.getByRole('button', { name: 'flaky-sort.pdf 받기' }))
    expect(await screen.findByTestId('file-error')).toHaveTextContent('인증이 필요해요')
  })

  it('iOS: after the download a tap opens the share sheet with the file', async () => {
    const share = vi.fn(async () => {})
    vi.stubGlobal('navigator', { ...navigator, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)', share, canShare: () => true, maxTouchPoints: 5 })
    const user = userEvent.setup()
    renderWithApp(<FileChip sessionId={SID} item={report} />, { api: mock({ stepUpActive: true }) })
    await user.click(screen.getByRole('button', { name: 'flaky-sort.pdf 받기' }))
    await user.click(await screen.findByTestId('file-save', undefined, { timeout: 5000 }))
    await waitFor(() => expect(share).toHaveBeenCalledTimes(1))
    const file = (share.mock.calls[0] as unknown as [{ files: File[] }])[0].files[0]
    expect(file.name).toBe('flaky-sort.pdf')
    expect(file.size).toBe(240 * 1024)
    expect(click).not.toHaveBeenCalled()
    expect(screen.getByTestId('bubble-file')).toHaveAttribute('data-state', 'saved')
  })

  it('a hardlinked file is a security refusal too', async () => {
    const { downloadErrorText, mediaErrorText } = await import('../../api/mediaTransfer')
    expect(downloadErrorText('hardlink')).toBe('보안상 받을 수 없는 파일이에요')
    expect(mediaErrorText('hardlink')).toBe('보안상 볼 수 없는 파일이에요')
  })

  it('badges and sizes', () => {
    expect(fileBadge('pdf').label).toBe('PDF')
    expect(fileBadge('gz').label).toBe('ZIP')
    expect(fileBadge('csv').label).toBe('CSV')
    expect(fileBadge('').label).toBe('FILE')
    expect(formatBytes(2048)).toBe('2.0 KB')
    expect(formatBytes(5 * 1024 * 1024)).toBe('5.0 MB')
  })
})

describe('viewer download of Claude media needs the step-up', () => {
  it('fetch_file through guard, then the original is saved', async () => {
    const user = userEvent.setup()
    const api = mock()
    const download = vi.spyOn(api, 'downloadCmuxFile')
    Object.assign(api, {
      fetchCmuxMedia: (_s: string, _r: string, _o?: FetchMediaOptions): Promise<CmuxMediaBlob> =>
        Promise.resolve({ blob: new Blob([new Uint8Array(4)], { type: 'image/png' }), mime: 'image/png', size: 4 }),
    })
    renderWithApp(<MediaBubble sessionId={SID} item={{ ref: MOCK_MEDIA_REFS.card, mime: 'image/png', source: 'file', role: 'assistant', name: 'card-dark.png' }} />, { api })
    await user.click(await screen.findByRole('button', { name: 'card-dark.png 크게 보기' }))
    await user.click(screen.getByTestId('media-share'))
    await user.type(await screen.findByLabelText('인증 코드'), '123456')
    await waitFor(() => expect(click).toHaveBeenCalledTimes(1), { timeout: 5000 })
    expect(download).toHaveBeenCalledWith(SID, MOCK_MEDIA_REFS.card)
    expect((click.mock.instances[0] as unknown as HTMLAnchorElement).download).toBe('card-dark.png')
  })
})

describe('cmuxReducer files', () => {
  it('adds file chips once per tool call', () => {
    const ev = (seq: number, e: Record<string, unknown>) => ({ seq, sub: 0, ...e }) as never
    const s = applyCmux(initialCmuxState(), {
      type: 'events',
      events: [
        ev(1, { kind: 'file', ref: 'p:1111111111111111', name: 'r.pdf', ext: 'pdf', toolId: 'w1' }),
        ev(2, { kind: 'file', ref: 'p:1111111111111111', name: 'r.pdf', ext: 'pdf', toolId: 'w1' }),
        ev(3, { kind: 'file', ref: 'p:1111111111111111', name: 'r.pdf', ext: 'pdf' }),
      ],
    })
    expect(s.items.map((i) => i.kind === 'file' && i.seq)).toEqual([1, 3])
  })
})

