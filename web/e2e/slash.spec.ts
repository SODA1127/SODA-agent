import { expect, test, type Page } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, isMobile, shot } from './helpers'

// The `/` menu of the cmux composer (mock catalog: src/api/mock/slash.ts).
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02' // idle mock session
const KEYBOARD = 336

test.beforeEach(async ({ page }) => {
  // Same fake visualViewport as keyboard.spec.ts: __kb(px) shrinks it like the iOS keyboard.
  await page.addInitScript(() => {
    const vv = Object.assign(new EventTarget(), { height: window.innerHeight, width: window.innerWidth, offsetTop: 0, offsetLeft: 0, pageTop: 0, pageLeft: 0, scale: 1 })
    Object.defineProperty(window, 'visualViewport', { configurable: true, get: () => vv })
    ;(window as unknown as { __kb: (px: number) => void }).__kb = (px: number) => {
      vv.height = window.innerHeight - px
      vv.dispatchEvent(new Event('resize'))
    }
  })
})

const keyboard = (page: Page, px: number) => page.evaluate((h) => (window as unknown as { __kb: (px: number) => void }).__kb(h), px)
const visibleBottom = (page: Page) => page.evaluate(() => window.visualViewport!.offsetTop + window.visualViewport!.height)

test('slash menu: filter, keys or tap, then the command runs', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1&speed=4`)
  const box = page.getByRole('textbox', { name: '메시지' })
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await box.focus()
  if (isMobile(info)) {
    await keyboard(page, KEYBOARD)
    await expect(page.locator('html')).toHaveClass(/kb-open/)
  }
  await box.pressSequentially('/')
  const menu = page.getByTestId('slash-menu')
  await expect(menu).toBeVisible()
  const options = page.getByTestId('slash-option')
  expect(await options.count()).toBeGreaterThan(8)
  // At most 8 rows visible, then the list scrolls; the menu sits on the composer.
  const list = menu.getByRole('listbox')
  const { client, scroll } = await list.evaluate((el) => ({ client: el.clientHeight, scroll: el.scrollHeight }))
  expect(client).toBeLessThanOrEqual(8 * 52 + 8)
  expect(scroll).toBeGreaterThan(client)
  const composer = page.getByTestId('composer')
  const mb = (await menu.boundingBox())!
  const cb = (await composer.boundingBox())!
  expect(Math.abs(mb.y + mb.height - cb.y)).toBeLessThanOrEqual(2)
  expect(mb.y).toBeGreaterThanOrEqual(0)
  if (isMobile(info)) {
    // The composer stays right on the keyboard while the menu is open.
    expect(Math.abs(cb.y + cb.height - (await visibleBottom(page)))).toBeLessThanOrEqual(2)
  }
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, isMobile(info) ? '60-slash-menu-keyboard' : '60-slash-menu')

  await box.pressSequentially('co')
  await expect(options.first()).toContainText('/compact')
  await expect(options.first()).toContainText('내장')
  await shot(page, info, '61-slash-filtered')
  if (isMobile(info)) {
    await options.first().tap()
    await expect(box).toBeFocused()
  } else {
    await box.press('ArrowDown')
    await expect(options.nth(1)).toHaveAttribute('aria-selected', 'true')
    await box.press('ArrowUp')
    await box.press('Enter')
  }
  await expect(box).toHaveValue('/compact ')
  await expect(menu).toBeHidden()
  await box.pressSequentially('이전 계획은 남겨 줘')
  await expect(page.getByTestId('slash-hint')).toContainText('명령으로 실행')
  await shot(page, info, '62-slash-hint')
  if (isMobile(info)) await page.getByTestId('composer-send').click()
  else await box.press('Control+Enter')
  await expect(box).toHaveValue('')
  await expect(page.getByTestId('slash-status')).toHaveAttribute('data-status', 'sent')
  await expect(page.getByTestId('bubble-user').last()).toContainText('/compact 이전 계획은 남겨 줘')
  await expect(page.getByTestId('bubble-assistant').last()).toContainText('요약했습니다')
  await expect(page.getByTestId('bubble-pending')).toHaveCount(0)
})

test('slash command when cmux refuses (draft or dialog): message, then retry', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1&slashbusy=1`)
  const box = page.getByRole('textbox', { name: '메시지' })
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await box.fill('/cost')
  await box.press('Escape')
  await page.getByTestId('composer-send').click()
  const status = page.getByTestId('slash-status')
  await expect(status).toHaveAttribute('data-status', 'busy')
  await expect(status).toContainText('입력창에 쓰던 글이나 열린 창이 있어요. Mac에서 정리한 뒤 다시 보내 주세요.')
  await assertNoHorizontalOverflow(page, info)
  await shot(page, info, '63-slash-busy')
  await page.getByTestId('slash-retry').click()
  await expect(status).toHaveAttribute('data-status', 'sent')
})

test('catalog missed by the stream: / still opens the menu, then the full list arrives', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1&nocatalog=1`)
  const box = page.getByRole('textbox', { name: '메시지' })
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await box.focus()
  if (isMobile(info)) await keyboard(page, KEYBOARD)
  await box.pressSequentially('／') // fullwidth slash (Korean iOS keyboard)
  await expect(box).toHaveValue('/')
  await expect(page.getByTestId('slash-menu')).toBeVisible()
  await expect(page.getByTestId('slash-option').first()).toContainText('/clear')
  await expect(page.getByTestId('slash-loading')).toBeVisible()
  await shot(page, info, '64-slash-loading')
  await expect(page.getByTestId('slash-loading')).toBeHidden()
  await expect(page.getByTestId('slash-option').filter({ hasText: '/superpowers:brainstorming' })).toHaveCount(1)
  if (isMobile(info)) {
    const cb = (await page.getByTestId('composer').boundingBox())!
    expect(Math.abs(cb.y + cb.height - (await visibleBottom(page)))).toBeLessThanOrEqual(2)
  }
})

test('/status: the terminal screen card, then Esc and full screen', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}?stepup=1`)
  const box = page.getByRole('textbox', { name: '메시지' })
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await box.fill('/status')
  await box.press('Escape')
  await page.getByTestId('composer-send').click()
  const card = page.getByTestId('screen-card')
  await expect(card).toBeVisible()
  await expect(card).toContainText('터미널 화면')
  await expect(card).toContainText('Version:')
  await expect(card).toContainText('선택은 Mac에서 해 주세요')
  // Long lines scroll inside the card, never the page.
  const text = page.getByTestId('screen-text')
  expect(await text.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true)
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
  await card.scrollIntoViewIfNeeded()
  await shot(page, info, '65-screen-card')
  await page.getByTestId('screen-expand').click()
  await expect(page.getByTestId('screen-viewer')).toBeVisible()
  await shot(page, info, '66-screen-viewer')
  await page.getByRole('button', { name: '닫기', exact: true }).click()
  await expect(page.getByTestId('screen-viewer')).toBeHidden()
  await page.getByTestId('screen-escape').click()
  await expect(page.getByTestId('screen-text')).toContainText('? for shortcuts')
})
