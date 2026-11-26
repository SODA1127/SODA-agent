import { expect, test, type Page } from '@playwright/test'
import { shot } from './helpers'
import { AUTH as AUTH_URL } from './ports'

// iPhone 13 size (the "mobile" project, 390x844). Playwright has no iOS keyboard, so a fake
// window.visualViewport stands in: __kb(px) shrinks it the way the iOS keyboard does (the layout
// viewport, 100dvh and env(safe-area-inset-bottom) stay as they are).
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02'
const KEYBOARD = 336

test.skip(({ isMobile }) => !isMobile, 'iPhone keyboard only')

test.beforeEach(async ({ page }) => {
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

test('cmux chat: the composer sits right on the keyboard, no gap', async ({ page }, info) => {
  await page.goto(`/cmux/${CMUX_WEB}`)
  const box = page.getByRole('textbox', { name: '메시지' })
  await expect(page.getByTestId('bubble-assistant').last()).toBeVisible()
  await box.focus()
  await keyboard(page, KEYBOARD)
  await expect(page.locator('html')).toHaveClass(/kb-open/)
  const composer = page.getByTestId('composer')
  await expect.poll(async () => {
    const b = await composer.boundingBox()
    return Math.abs(b!.y + b!.height - (await visibleBottom(page)))
  }).toBeLessThanOrEqual(2)
  // The message list is the scroll container and stays at the bottom.
  const atBottom = await page.getByTestId('cmux-scroll').evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight < 4)
  expect(atBottom).toBe(true)
  expect(await page.evaluate(() => window.scrollY)).toBe(0)
  await expect(page.getByTestId('tab-bar')).toHaveCount(0) // the chat has no tab bar
  await shot(page, info, '44-keyboard-open-chat')
  await keyboard(page, 0)
  await expect(page.locator('html')).not.toHaveClass(/kb-open/)
  const b = await composer.boundingBox()
  expect(Math.abs(b!.y + b!.height - 844)).toBeLessThanOrEqual(2)
})

test('forms and the code sheet with the keyboard up: tab bar hidden, sheet on the keyboard', async ({ page }, info) => {
  await page.goto('/cmux/new')
  await expect(page.getByTestId('tab-bar')).toBeVisible()
  await page.getByLabel('프롬프트').focus()
  await keyboard(page, KEYBOARD)
  await expect(page.getByTestId('tab-bar')).toBeHidden()
  const padding = await page.locator('main').evaluate((el) => getComputedStyle(el).paddingBottom)
  expect(padding).toBe('0px')
  await keyboard(page, 0)
  await expect(page.getByTestId('tab-bar')).toBeVisible()

  await page.goto('/projects/new')
  await page.getByLabel('이름').first().focus()
  await keyboard(page, KEYBOARD)
  await expect(page.getByTestId('tab-bar')).toBeHidden()
  await keyboard(page, 0)

  // Step-up code sheet: its bottom edge on the keyboard.
  await page.goto(`/cmux/${CMUX_WEB}`)
  await page.getByRole('textbox', { name: '메시지' }).fill('코드 시트')
  await page.getByTestId('composer-send').click()
  const code = page.getByLabel('인증 코드')
  await code.focus()
  await keyboard(page, KEYBOARD)
  const sheet = page.getByTestId('stepup-modal')
  await expect.poll(async () => {
    const b = await sheet.boundingBox()
    return Math.abs(b!.y + b!.height - (await visibleBottom(page)))
  }, { timeout: 5000 }).toBeLessThanOrEqual(2)
  await page.waitForTimeout(400)
  await shot(page, info, '45-keyboard-open-stepup')
})

test('login with the keyboard up has no safe-area gap', async ({ page }) => {
  await page.route('**/api/session', (r) => r.fulfill({ status: 401, json: { authenticated: false } }))
  await page.goto(`${AUTH_URL}/login`)
  const pw = page.locator('input[type="password"]').first()
  await pw.focus()
  await keyboard(page, KEYBOARD)
  await expect(page.locator('html')).toHaveClass(/kb-open/)
  const pad = await page.locator('.pb-safe').first().evaluate((el) => getComputedStyle(el).paddingBottom)
  expect(pad).toBe('0px')
})
