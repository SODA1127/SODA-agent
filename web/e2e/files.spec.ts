import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, shot } from './helpers'

// Mock downloads (src/api/mock/media.ts): the users-api session references a PDF report, a log zip,
// a .env (refused: sensitive) and a database dump (refused: over 100 MB). Any 6 digits pass the step-up.
const CMUX_API = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b03'

async function check(page: Page, info: TestInfo) {
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
}

const chip = (page: Page, name: string) => page.getByTestId('bubble-file').filter({ hasText: name })

test.describe('Claude → console file downloads (mock)', () => {
  test('chips, step-up, progress, then saved', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_API}?speed=1`)
    const pdf = chip(page, 'flaky-sort.pdf')
    await pdf.scrollIntoViewIfNeeded()
    await expect(page.getByTestId('bubble-file')).toHaveCount(4)
    await expect(pdf.getByTestId('file-meta')).toHaveText('PDF · 눌러서 받기')
    await check(page, info)
    await shot(page, info, '60-file-chips')

    const download = info.project.name === 'mobile' ? null : page.waitForEvent('download')
    await pdf.getByRole('button', { name: 'flaky-sort.pdf 받기' }).click()
    await page.getByLabel('인증 코드').fill('123456')
    await expect(pdf.getByTestId('file-progress')).toBeVisible()
    await expect(pdf.getByTestId('file-cancel')).toBeVisible()
    await check(page, info)
    await shot(page, info, '61-file-progress')
    if (info.project.name === 'mobile') {
      // Touch devices get a save button (the share sheet needs a fresh tap).
      await expect(pdf.getByTestId('file-save')).toBeVisible({ timeout: 15_000 })
      await shot(page, info, '62-file-ready')
    } else {
      const d = (await download)!
      expect(d.suggestedFilename()).toBe('flaky-sort.pdf')
      await expect(pdf.getByTestId('file-meta')).toHaveText('240 KB · 저장함')
      await shot(page, info, '62-file-saved')
    }
  })

  test('refused files say why', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_API}?stepup=1&speed=4`)
    const env = chip(page, '.env')
    await env.scrollIntoViewIfNeeded()
    await env.getByRole('button', { name: '.env 받기' }).click()
    await expect(env.getByTestId('file-error')).toHaveText(/보안상 받을 수 없는 파일이에요/)
    const dump = chip(page, 'prod-snapshot.sql.gz')
    await dump.getByRole('button', { name: 'prod-snapshot.sql.gz 받기' }).click()
    await expect(dump.getByTestId('file-error')).toHaveText(/너무 커요 \(100MB 초과\)/)
    await dump.scrollIntoViewIfNeeded()
    await check(page, info)
    await shot(page, info, '63-file-errors')
  })
})
