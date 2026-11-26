import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../../api/mock/MockApi'
import { renderWithApp } from '../../test/render'
import type { ConsoleApi } from '../../api/ConsoleApi'
import { MediaFetchError } from '../../api/mediaTransfer'
import type { CmuxMediaBlob, FetchMediaOptions } from '../../api/types'
import { applyCmux, initialCmuxState } from '../../state/cmuxReducer'
import { MediaBubble } from './MediaBubble'
import { BlobLru, SessionMedia } from './mediaStore'
import { MediaViewer, zoomAt } from './MediaViewer'
import { saveBlob } from './save'

const SID = 'sess-12345678'
const blobOf = (n: number, mime = 'image/png'): CmuxMediaBlob => ({ blob: new Blob([new Uint8Array(n)], { type: mime }), mime, size: n })

let urls: string[]
let revoked: string[]
beforeEach(() => {
  urls = []
  revoked = []
  let n = 0
  vi.stubGlobal('URL', Object.assign(URL, {
    createObjectURL: vi.fn(() => {
      const u = `blob:mock/${++n}`
      urls.push(u)
      return u
    }),
    revokeObjectURL: vi.fn((u: string) => revoked.push(u)),
  }))
})
afterEach(() => {
  vi.unstubAllGlobals()
  vi.useRealTimers()
})

describe('BlobLru', () => {
  it('evicts least recently used past the byte cap and revokes their URLs', () => {
    const lru = new BlobLru(100)
    const a = lru.put('a', blobOf(40))
    lru.put('b', blobOf(40))
    lru.get('a') // a is now newest
    const c = lru.put('c', blobOf(40))
    expect(lru.get('b')).toBeUndefined()
    expect(revoked).toEqual([urls[1]])
    expect(lru.bytes).toBe(80)
    expect(lru.get('a')?.url).toBe(a.url)
    lru.put('huge', blobOf(500)) // bigger than the cap: kept alone
    expect(lru.size).toBe(1)
    expect(revoked).toEqual(expect.arrayContaining([a.url, c.url]))
    lru.clear()
    expect(lru.bytes).toBe(0)
    expect(revoked).toHaveLength(4)
  })
})

describe('SessionMedia', () => {
  it('runs at most 3 fetches at once, shares one fetch per ref, and caches', async () => {
    const waiting: (() => void)[] = []
    let running = 0
    let peak = 0
    const fetcher = vi.fn(
      (_ref: string, _o: FetchMediaOptions) =>
        new Promise<CmuxMediaBlob>((resolve) => {
          running++
          peak = Math.max(peak, running)
          waiting.push(() => {
            running--
            resolve(blobOf(10))
          })
        }),
    )
    const media = new SessionMedia(fetcher)
    const loads = ['1:0', '2:0', '3:0', '4:0', '5:0', '1:0'].map((r) => media.load(r))
    await Promise.resolve()
    expect(fetcher).toHaveBeenCalledTimes(3)
    while (waiting.length) {
      waiting.shift()!()
      await new Promise((r) => setTimeout(r, 0))
    }
    await Promise.all(loads)
    expect(fetcher).toHaveBeenCalledTimes(5)
    expect(peak).toBe(3)
    expect(media.peek('1:0')).toBeTruthy()
    await media.load('1:0')
    expect(fetcher).toHaveBeenCalledTimes(5)
    media.dispose()
    expect(revoked).toHaveLength(5)
  })
})

describe('cmuxReducer media', () => {
  it('adds media items and shows a tool call’s image once', () => {
    const ev = (seq: number, e: Record<string, unknown>) => ({ seq, sub: 0, ...e })
    let s = applyCmux(initialCmuxState(), {
      type: 'events',
      events: [
        ev(1, { kind: 'tool_call', id: 't1', name: 'Read', input: '/x/a.png' }) as never,
        ev(2, { kind: 'media', ref: 'p:aaaaaaaaaaaaaaaa', mime: 'image/png', source: 'file', role: 'assistant', name: 'a.png', toolId: 't1' }) as never,
        ev(3, { kind: 'tool_result', id: 't1', ok: true, text: '[이미지]' }) as never,
        ev(4, { kind: 'media', ref: '4:0', mime: 'image/png', source: 'inline', role: 'assistant', toolId: 't1' }) as never,
        ev(5, { kind: 'media', ref: 'p:aaaaaaaaaaaaaaaa', mime: 'image/png', source: 'file', role: 'assistant', name: 'a.png', toolId: 't1' }) as never,
        ev(6, { kind: 'media', ref: '6:0', mime: 'image/png', source: 'inline', role: 'user' }) as never,
      ],
    })
    const media = s.items.filter((i) => i.kind === 'media')
    expect(media.map((m) => m.kind === 'media' && m.ref)).toEqual(['p:aaaaaaaaaaaaaaaa', '6:0'])
    s = applyCmux(s, { type: 'reset' })
    expect(s.toolMedia).toEqual({})
  })
})

/** A MockApi whose media fetch is the given function. */
function fakeApi(fetchCmuxMedia: ConsoleApi['fetchCmuxMedia']): MockApi {
  const api = new MockApi({ latency: 0, autoStart: false })
  Object.assign(api, { fetchCmuxMedia })
  return api
}

function renderBubble(api: MockApi, item: Parameters<typeof MediaBubble>[0]['item']) {
  return renderWithApp(<MediaBubble sessionId={SID} item={item} />, { api })
}

describe('MediaBubble', () => {
  it('skeleton, then the image; tap opens the viewer; unmount revokes', async () => {
    let resolve!: (b: CmuxMediaBlob) => void
    const api = fakeApi(vi.fn(() => new Promise<CmuxMediaBlob>((r) => (resolve = r))))
    const view = renderBubble(api, { ref: '3:0', mime: 'image/png', source: 'file', role: 'assistant', name: 'shot.png' })
    expect(screen.getByTestId('media-skeleton')).toBeInTheDocument()
    expect(screen.getByTestId('media-caption')).toHaveTextContent('shot.png')
    await act(async () => resolve(blobOf(10)))
    const img = await screen.findByTestId('media-image')
    expect(img).toHaveAttribute('src', urls[0])
    fireEvent.click(screen.getByRole('button', { name: 'shot.png 크게 보기' }))
    expect(screen.getByTestId('media-viewer')).toBeInTheDocument()
    fireEvent.keyDown(window, { key: 'Escape' })
    expect(screen.queryByTestId('media-viewer')).toBeNull()
    view.unmount()
    await waitFor(() => expect(revoked).toContain(urls[0]))
  })

  it('an error shows its reason and retries', async () => {
    const fetchMedia = vi.fn().mockRejectedValueOnce(new MediaFetchError('not_found')).mockResolvedValueOnce(blobOf(5))
    renderBubble(fakeApi(fetchMedia), { ref: 'p:bbbbbbbbbbbbbbbb', mime: 'image/png', source: 'file', role: 'assistant', name: 'gone.png' })
    expect(await screen.findByTestId('media-error')).toHaveTextContent('파일이 없어요')
    fireEvent.click(screen.getByTestId('media-retry'))
    expect(await screen.findByTestId('media-image')).toBeInTheDocument()
    expect(fetchMedia).toHaveBeenCalledTimes(2)
  })

  it('too big says so', async () => {
    renderBubble(fakeApi(vi.fn().mockRejectedValue(new MediaFetchError('too_large'))), { ref: '9:0', mime: 'image/png', source: 'inline', role: 'user' })
    expect(await screen.findByTestId('media-error')).toHaveTextContent('너무 커요')
  })

  it('video: poster and play, then progress, then an inline player', async () => {
    let finish!: (b: CmuxMediaBlob) => void
    let progress!: FetchMediaOptions['onProgress']
    const fetchMedia = vi.fn((_s: string, _r: string, o?: FetchMediaOptions) =>
      o?.variant === 'poster'
        ? Promise.resolve(blobOf(10, 'image/jpeg'))
        : new Promise<CmuxMediaBlob>((r) => {
            finish = r
            progress = o?.onProgress
          }),
    )
    renderBubble(fakeApi(fetchMedia), { ref: 'p:cccccccccccccccc', mime: 'video/mp4', source: 'file', role: 'assistant', name: 'clip.mp4' })
    fireEvent.click(await screen.findByTestId('media-play'))
    await waitFor(() => expect(fetchMedia).toHaveBeenCalledTimes(2))
    act(() => progress?.(50, 100))
    await waitFor(() => expect(screen.getByTestId('media-progress-text')).toHaveTextContent('50%'))
    await act(async () => finish(blobOf(100, 'video/mp4')))
    const video = await screen.findByTestId('media-video')
    expect(video).toHaveAttribute('playsinline')
    expect(video).toHaveAttribute('controls')
    expect(video).toHaveAttribute('poster', urls[0])
  })

  it('video without a poster still offers play', async () => {
    const fetchMedia = vi.fn((_s: string, _r: string, o?: FetchMediaOptions) =>
      o?.variant === 'poster' ? Promise.reject(new MediaFetchError('no_poster')) : Promise.resolve(blobOf(10, 'video/mp4')),
    )
    renderBubble(fakeApi(fetchMedia), { ref: 'p:dddddddddddddddd', mime: 'video/quicktime', source: 'file', role: 'assistant', name: 'a.mov' })
    fireEvent.click(await screen.findByTestId('media-play'))
    expect(await screen.findByTestId('media-video')).toBeInTheDocument()
  })
})

describe('MediaViewer', () => {
  it('zoom math keeps the pinch point and clamps', () => {
    expect(zoomAt({ scale: 1, x: 0, y: 0 }, 2, 100, 0)).toEqual({ scale: 2, x: -100, y: 0 })
    expect(zoomAt({ scale: 2, x: -100, y: 0 }, 0.1, 0, 0)).toEqual({ scale: 1, x: 0, y: 0 })
    expect(zoomAt({ scale: 5, x: 0, y: 0 }, 3, 0, 0).scale).toBe(6)
  })

  it('double click zooms; save and close buttons work', () => {
    const onSave = vi.fn()
    const onClose = vi.fn()
    render(<MediaViewer src="blob:x" alt="a" name="a.png" onClose={onClose} onSave={onSave} />)
    const stage = screen.getByTestId('media-viewer-stage')
    fireEvent.doubleClick(stage, { clientX: 0, clientY: 0 })
    expect(stage).toHaveAttribute('data-scale', '2.50')
    fireEvent.click(screen.getByTestId('media-share'))
    expect(onSave).toHaveBeenCalled()
    fireEvent.click(screen.getByTestId('media-close'))
    expect(onClose).toHaveBeenCalled()
  })
})

describe('saveBlob', () => {
  it('iOS: the share sheet with the file', async () => {
    const share = vi.fn(async () => {})
    vi.stubGlobal('navigator', { ...navigator, userAgent: 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)', share, canShare: () => true, maxTouchPoints: 5 })
    expect(await saveBlob(new Blob(['x'], { type: 'image/png' }), 'a.png')).toBe('shared')
    const files = (share.mock.calls[0] as unknown as [{ files: File[] }])[0].files
    expect(files[0].name).toBe('a.png')
  })

  it('iOS share cancelled: nothing else happens; no share: an <a download>', async () => {
    const abort = Object.assign(new Error('x'), { name: 'AbortError' })
    vi.stubGlobal('navigator', { ...navigator, userAgent: 'iPhone', share: vi.fn().mockRejectedValue(abort), canShare: () => true, maxTouchPoints: 5 })
    expect(await saveBlob(new Blob(['x']), 'a.png')).toBe('cancelled')
    vi.stubGlobal('navigator', { ...navigator, userAgent: 'Mozilla/5.0 (Macintosh)', maxTouchPoints: 0 })
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
    expect(await saveBlob(new Blob(['x']), 'b.png')).toBe('downloaded')
    expect(click).toHaveBeenCalled()
    click.mockRestore()
  })
})
