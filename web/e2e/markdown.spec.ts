import { expect, test } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, shot } from './helpers'

const CMUX_API = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b03' // users-api, ends with a rich Markdown reply

for (const scheme of ['light', 'dark'] as const) {
  test(`markdown reply in the cmux chat (${scheme})`, async ({ page }, info) => {
    await page.emulateMedia({ colorScheme: scheme })
    await page.goto(`/cmux/${CMUX_API}`)
    const table = page.getByTestId('md-table')
    await expect(table).toBeVisible()
    const reply = page.getByTestId('bubble-assistant').last()
    await expect(reply.getByRole('heading', { name: '원인과 수정' })).toBeVisible()
    await expect(reply.getByTestId('md-code')).toContainText('order_by')
    await expect(reply.getByRole('link', { name: 'SQLAlchemy order_by 문서' })).toHaveAttribute('target', '_blank')
    await expect(reply.getByTestId('md-image')).toBeVisible()
    await expect(reply.locator('img')).toHaveCount(0) // remote image not loaded
    // Long code scrolls inside its block, not the page.
    const pre = reply.locator('pre')
    expect(await pre.evaluate((el) => getComputedStyle(el).overflowX)).toBe('auto')
    if (info.project.name === 'mobile') expect(await pre.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true)
    await assertNoPageOverflow(page)
    await assertNoHorizontalOverflow(page, info)
    await reply.scrollIntoViewIfNeeded()
    await page.getByTestId('cmux-scroll').evaluate((el) => (el.scrollTop = el.scrollHeight))
    await page.waitForTimeout(200)
    await shot(page, info, `46-markdown-${scheme}`)
  })
}
