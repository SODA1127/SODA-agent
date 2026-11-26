import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, shot } from './helpers'

// Mock media (src/api/mock/media.ts): the web session has a pasted screenshot, a Playwright
// screenshot (card-dark.png) and a recorded clip (toggle-dark.webm); the api session a deleted file.
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02'
const CMUX_API = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b03'

async function check(page: Page, info: TestInfo) {
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
}

test.describe('Claude → console media (mock)', () => {
  test('chat shows an image and a video; the video plays inline', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}?speed=4`)
    const bubbles = page.getByTestId('bubble-media')
    await expect(bubbles).toHaveCount(3) // the Bash output repeats the screenshot path: shown once
    const card = bubbles.filter({ has: page.getByTestId('media-caption').filter({ hasText: 'card-dark.png' }) })
    await card.scrollIntoViewIfNeeded()
    await expect(card.getByTestId('media-image')).toBeVisible()
    await expect.poll(() => card.getByTestId('media-image').evaluate((img: HTMLImageElement) => img.naturalWidth)).toBe(1080)
    const clip = bubbles.filter({ hasText: 'toggle-dark.webm' })
    await clip.scrollIntoViewIfNeeded()
    await expect(clip.getByTestId('media-play')).toBeVisible()
    await check(page, info)
    await shot(page, info, '50-media-chat')

    await clip.getByTestId('media-play').click()
    await expect(clip.getByTestId('media-progress')).toBeVisible()
    await shot(page, info, '51-media-video-progress')
    const video = clip.getByTestId('media-video')
    await expect(video).toBeVisible()
    await expect(video).toHaveAttribute('playsinline', '')
    await expect(video).toHaveAttribute('controls', '')
    await expect.poll(() => video.evaluate((v: HTMLVideoElement) => v.readyState)).toBeGreaterThan(0)
    await video.evaluate((v: HTMLVideoElement) => v.pause())
    await shot(page, info, '52-media-video-ready')
  })

  test('viewer: full screen, zoom, close', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}?speed=4`)
    const card = page.getByTestId('bubble-media').filter({ hasText: 'card-dark.png' })
    await card.scrollIntoViewIfNeeded()
    await card.getByRole('button', { name: /크게 보기/ }).click()
    const viewer = page.getByTestId('media-viewer')
    await expect(viewer).toBeVisible()
    await expect(viewer.getByTestId('media-share')).toBeVisible()
    await check(page, info)
    await shot(page, info, '53-media-viewer')
    const stage = viewer.getByTestId('media-viewer-stage')
    await stage.dblclick()
    await expect(stage).toHaveAttribute('data-scale', '2.50')
    await shot(page, info, '54-media-viewer-zoomed')
    await page.keyboard.press('Escape')
    await expect(viewer).toBeHidden()
  })

  test('a file that is gone shows an error with retry', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_API}?speed=4`)
    const bubble = page.getByTestId('bubble-media').filter({ hasText: 'flaky-timeline.png' })
    await bubble.scrollIntoViewIfNeeded()
    const err = bubble.getByTestId('media-error')
    await expect(err).toContainText('파일이 없어요')
    await expect(err.getByTestId('media-retry')).toBeVisible()
    await check(page, info)
    await shot(page, info, '55-media-error')
    await err.getByTestId('media-retry').click()
    await expect(bubble.getByTestId('media-error')).toContainText('파일이 없어요')
  })
})
