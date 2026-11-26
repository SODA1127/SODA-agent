import { expect, test, type Page } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, shot } from './helpers'

const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02'

/** Puts generated images (and a stand-in video file) into the hidden file input, like the picker would. */
async function pick(page: Page, { padBytes = 0, video = false } = {}) {
  await page.evaluate(
    async ({ padBytes, video }) => {
      const make = (hue: number, label: string) =>
        new Promise<Blob>((resolve) => {
          const c = document.createElement('canvas')
          c.width = 480
          c.height = 360
          const g = c.getContext('2d')!
          const grad = g.createLinearGradient(0, 0, 480, 360)
          grad.addColorStop(0, `hsl(${hue} 70% 55%)`)
          grad.addColorStop(1, `hsl(${hue + 60} 70% 35%)`)
          g.fillStyle = grad
          g.fillRect(0, 0, 480, 360)
          g.fillStyle = 'white'
          g.font = 'bold 56px sans-serif'
          g.fillText(label, 40, 200)
          c.toBlob((b) => resolve(b!), 'image/png')
        })
      const dt = new DataTransfer()
      const a = await make(210, 'UI 1')
      dt.items.add(new File([a, new Uint8Array(padBytes)], 'screen-1.png', { type: 'image/png' }))
      dt.items.add(new File([await make(20, 'UI 2')], 'screen-2.png', { type: 'image/png' }))
      if (video) dt.items.add(new File([new Uint8Array(4000)], 'clip.mov', { type: 'video/quicktime' }))
      const input = document.querySelector<HTMLInputElement>('[data-testid="attach-input"]')!
      input.files = dt.files
      input.dispatchEvent(new Event('change', { bubbles: true }))
    },
    { padBytes, video },
  )
}

test('composer with attachments, upload progress, then thumbnails in the bubble', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1&speed=1`)
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await pick(page, { padBytes: 2_400_000, video: true })
  await expect(page.getByTestId('attach-tile')).toHaveCount(3)
  await page.getByRole('textbox', { name: '메시지' }).fill('다크 모드에서 이렇게 보여. 테두리 확인해 줘.')
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, '47-attach-composer')
  await page.getByTestId('composer-send').click()
  await expect(page.getByTestId('attach-cancel')).toBeVisible()
  await expect.poll(async () => page.locator('[data-testid="attach-tile"][data-state="uploading"]').count()).toBe(1)
  await page.waitForTimeout(500)
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, '48-attach-uploading')
  await expect(page.getByTestId('attach-tile')).toHaveCount(0, { timeout: 20_000 })
  const bubble = page.getByTestId('bubble-user').filter({ hasText: '테두리 확인해 줘' })
  await expect(bubble.getByTestId('media-thumb')).toHaveCount(3, { timeout: 20_000 })
  await expect(page.getByTestId('bubble-pending')).toHaveCount(0, { timeout: 20_000 })
  await expect(bubble).not.toContainText('첨부:')
  await page.waitForTimeout(300)
  await shot(page, info, '49-attach-sent')
  await bubble.getByTestId('media-thumb').first().click()
  await expect(page.getByTestId('media-viewer')).toBeVisible()
  await shot(page, info, '50-attach-viewer')
  await page.getByTestId('media-close').click()
})

test('a failed upload shows on its tile', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1&speed=4&attachfail=1`)
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await pick(page, { padBytes: 1_200_000 })
  await page.getByTestId('composer-send').click()
  await expect(page.locator('[data-testid="attach-tile"][data-state="failed"]')).toHaveCount(1)
  await expect(page.getByTestId('composer-note')).toContainText('업로드 실패')
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, '51-attach-failed')
})
