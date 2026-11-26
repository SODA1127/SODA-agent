import { expect, test, type Page } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, shot } from './helpers'

const CMUX_HOME = 'a41d9e02-6c2f-4d8e-8b53-1e2f3a4b5c06' // 회의 메모 정리; ?long=1 gives it ~1 300 lines

/** The first item at the top of the list, and its offset from the list's top edge. */
const firstVisible = (page: Page) =>
  page.getByTestId('cmux-scroll').evaluate((box) => {
    const top = box.getBoundingClientRect().top
    for (const el of box.querySelectorAll<HTMLElement>('[data-key]')) {
      const r = el.getBoundingClientRect()
      if (r.bottom > top + 1) return { key: el.dataset.key!, y: r.top - top }
    }
    return null
  })

const yOf = (page: Page, key: string) =>
  page.getByTestId('cmux-scroll').evaluate((box, k) => {
    const el = box.querySelector<HTMLElement>(`[data-key="${k}"]`)!
    return el.getBoundingClientRect().top - box.getBoundingClientRect().top
  }, key)

test('scrolling to the top loads older history without moving what is on screen', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_HOME}?long=1`)
  await expect(page.getByTestId('bubble-user').last()).toContainText('160번째 요청')
  await expect(page.getByText('1번째 요청: 회의 메모 1장을 정리해 줘.')).toHaveCount(0)
  const scroller = page.getByTestId('cmux-scroll')
  const before = await page.getByTestId('bubble-user').count()

  // Scroll to the top: the next page loads, with a spinner at the top.
  await scroller.evaluate((el) => (el.scrollTop = 0))
  await expect(page.getByTestId('history-loading')).toBeVisible()
  const anchor = (await firstVisible(page))!
  await shot(page, info, '52-history-loading')
  await expect(page.getByTestId('history-loading')).toHaveCount(0)
  expect(await page.getByTestId('bubble-user').count()).toBeGreaterThan(before)
  // The item that was at the top is still where it was (±4 px).
  expect(Math.abs((await yOf(page, anchor.key)) - anchor.y)).toBeLessThanOrEqual(4)
  expect(await scroller.evaluate((el) => el.scrollTop)).toBeGreaterThan(200)

  // Keep going up to the start.
  for (let i = 0; i < 12 && !(await page.getByTestId('history-start').count()); i++) {
    await scroller.evaluate((el) => (el.scrollTop = 0))
    await page.waitForTimeout(50)
    await expect(page.getByTestId('history-loading')).toHaveCount(0)
  }
  await scroller.evaluate((el) => (el.scrollTop = 0))
  await expect(page.getByTestId('history-start')).toBeVisible()
  await expect(page.getByText('1번째 요청: 회의 메모 1장을 정리해 줘.')).toHaveCount(1)
  await expect(page.getByTestId('bubble-user')).toHaveCount(160)
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, '53-history-start')
})

test('a short tail is filled to about two screens with older pages', async ({ page }) => {
  // sparse: the last 200 lines hold only ~3 turns (tool-heavy); the chat asks for up to two more pages.
  await page.goto(`/cmux/${CMUX_HOME}?long=sparse`)
  await expect(page.getByTestId('bubble-user').last()).toContainText('160번째 요청')
  await expect.poll(() => page.getByTestId('bubble-user').count()).toBeGreaterThan(3) // more than the tail alone
  await page.waitForTimeout(1500) // let the fill finish
  await expect(page.getByTestId('history-loading')).toHaveCount(0)
  const users = await page.getByTestId('bubble-user').count()
  expect(users).toBeLessThanOrEqual(9) // two pages at most, not the whole transcript
  const { content, view } = await page.getByTestId('cmux-scroll').evaluate((el) => ({ content: el.scrollHeight, view: el.clientHeight }))
  // Filled to two screens, or it used both extra pages trying.
  expect(content >= 2 * view || users === 9).toBe(true)
})

test('a slow older page keeps the spinner, then lands', async ({ page }) => {
  await page.goto(`/cmux/${CMUX_HOME}?long=1&histslow=2500`)
  await expect(page.getByTestId('bubble-user').last()).toContainText('160번째 요청')
  const before = await page.getByTestId('bubble-user').count()
  await page.getByTestId('cmux-scroll').evaluate((el) => (el.scrollTop = 0))
  await expect(page.getByTestId('history-loading')).toBeVisible()
  await page.waitForTimeout(1500)
  await expect(page.getByTestId('history-loading')).toBeVisible()
  await expect(page.getByTestId('history-loading')).toHaveCount(0, { timeout: 10_000 })
  expect(await page.getByTestId('bubble-user').count()).toBeGreaterThan(before)
})

test('a lost older page stops spinning after 15 s and the retry works', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_HOME}?long=1&histdrop=1`)
  await expect(page.getByTestId('bubble-user').last()).toContainText('160번째 요청')
  const before = await page.getByTestId('bubble-user').count()
  await page.getByTestId('cmux-scroll').evaluate((el) => (el.scrollTop = 0))
  await expect(page.getByTestId('history-loading')).toBeVisible()
  const retry = page.getByTestId('history-more')
  await expect(retry).toHaveText('불러오지 못했어요 · 다시 시도', { timeout: 17_000 })
  await expect(page.getByTestId('history-loading')).toHaveCount(0)
  // Scrolling at the top does not retry by itself after a failure; the tap does.
  await page.getByTestId('cmux-scroll').evaluate((el) => (el.scrollTop = 1))
  await page.waitForTimeout(300)
  await expect(retry).toHaveText('불러오지 못했어요 · 다시 시도')
  await shot(page, info, '54-history-failed')
  await retry.click()
  await expect.poll(() => page.getByTestId('bubble-user').count()).toBeGreaterThan(before)
})
