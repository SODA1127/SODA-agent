import { expect, test, type Page } from '@playwright/test'
import { AUTH as AUTH_URL, MOCK as MOCK_URL } from './ports'

// The production build (login on) on :4174 is the one that registers the service worker.
const AUTH = AUTH_URL
const MOCK = MOCK_URL

test.use({ serviceWorkers: 'allow' })

/** Width and height from a PNG's IHDR chunk. */
function pngSize(buf: Buffer) {
  expect(buf.subarray(1, 4).toString('ascii')).toBe('PNG')
  return { width: buf.readUInt32BE(16), height: buf.readUInt32BE(20) }
}

async function shot(page: Page, project: string, name: string) {
  await page.screenshot({ path: `screenshots/${project}-${name}.png` })
}

test.describe('PWA', () => {
  test('manifest is valid and reachable without a session', async ({ request }) => {
    const res = await request.get(`${AUTH}/manifest.webmanifest`)
    expect(res.status()).toBe(200)
    expect(res.headers()['content-type']).toMatch(/application\/manifest\+json|application\/json/)
    const m = await res.json()
    expect(m).toMatchObject({
      name: 'SODA Console',
      short_name: 'SODA',
      start_url: '/',
      scope: '/',
      display: 'standalone',
      background_color: '#f6f6f7',
      theme_color: '#f6f6f7',
    })
    const icons = m.icons as { src: string; sizes: string; type: string; purpose: string }[]
    expect(icons.map((i) => `${i.sizes} ${i.purpose}`).sort()).toEqual(['192x192 any', '512x512 any', '512x512 maskable'])
    for (const icon of [...icons, { src: '/apple-touch-icon.png', sizes: '180x180', type: 'image/png' }, { src: '/favicon-32.png', sizes: '32x32', type: 'image/png' }]) {
      const r = await request.get(AUTH + icon.src)
      expect(r.status(), icon.src).toBe(200)
      expect(r.headers()['content-type'], icon.src).toContain('image/png')
      const { width, height } = pngSize(await r.body())
      expect(`${width}x${height}`, icon.src).toBe(icon.sizes)
    }
    const html = await (await request.get(`${AUTH}/login`)).text()
    expect(html).toContain('<link rel="manifest" href="/manifest.webmanifest"')
    expect(html).toContain('<link rel="apple-touch-icon" href="/apple-touch-icon.png"')
    expect(html).toContain('name="apple-mobile-web-app-capable" content="yes"')
    expect(html).toContain('name="apple-mobile-web-app-status-bar-style" content="default"')
    expect(html).toContain('name="apple-mobile-web-app-title" content="SODA"')
    expect(html).toContain('viewport-fit=cover')
    expect(html).toMatch(/theme-color" content="#f6f6f7" media="\(prefers-color-scheme: light\)"/)
    expect(html).toMatch(/theme-color" content="#0e0f12" media="\(prefers-color-scheme: dark\)"/)
  })

  test('sw.js has its precache list filled in at build time', async ({ request }) => {
    const sw = await (await request.get(`${AUTH}/sw.js`)).text()
    expect(sw).not.toContain('__SODA_')
    const list = JSON.parse(/const PRECACHE = (\[.*\])/.exec(sw)![1]) as string[]
    expect(list[0]).toBe('/')
    expect(list.slice(1).every((u) => /^\/assets\/[\w.-]+\.(js|css)$/.test(u))).toBe(true)
    expect(list.some((u) => u.includes('/api'))).toBe(false)
  })

  test('the service worker registers in the production build, not in the mock build', async ({ page }) => {
    await page.goto(`${AUTH}/login`)
    const script = await page.evaluate(async () => (await navigator.serviceWorker.ready).active?.scriptURL)
    expect(script).toBe(`${AUTH}/sw.js`)
    await page.waitForFunction(() => navigator.serviceWorker.controller !== null)
    const cached = await page.evaluate(async () => {
      const keys = await caches.keys()
      const shell = await caches.open(keys.find((k) => k.startsWith('soda-shell-'))!)
      return (await shell.keys()).map((r) => new URL(r.url).pathname)
    })
    expect(cached).toContain('/')
    expect(cached.every((p) => p === '/' || p.startsWith('/assets/'))).toBe(true)

    await page.goto(`${MOCK}/settings`)
    await page.waitForTimeout(500)
    expect(await page.evaluate(async () => (await navigator.serviceWorker.getRegistrations()).length)).toBe(0)
  })

  test('offline reload shows the cached app shell; /api stays uncached', async ({ page, context }, info) => {
    await page.goto(`${AUTH}/login`)
    await page.evaluate(async () => navigator.serviceWorker.ready)
    await page.waitForFunction(() => navigator.serviceWorker.controller !== null)
    await expect(page.getByLabel('비밀번호')).toBeVisible()
    await context.setOffline(true)
    await page.reload()
    await expect(page.getByLabel('비밀번호')).toBeVisible()
    await expect(page.getByRole('button', { name: '로그인' })).toBeVisible()
    const apiCached = await page.evaluate(async () => {
      for (const k of await caches.keys()) {
        const c = await caches.open(k)
        if ((await c.keys()).some((r) => new URL(r.url).pathname.startsWith('/api'))) return true
      }
      return false
    })
    expect(apiCached).toBe(false)
    await shot(page, info.project.name, '20-offline-shell')
    await context.setOffline(false)
  })
})

test.describe('standalone layout', () => {
  test('safe-area insets keep headers and footers clear (iPhone-like insets)', async ({ page }, info) => {
    test.skip(info.project.name !== 'mobile', 'phone layout only')
    const cdp = await page.context().newCDPSession(page)
    await cdp.send('Emulation.setSafeAreaInsetsOverride', { insets: { top: 47, bottom: 34, left: 0, right: 0 } })
    await page.addInitScript(() => Object.defineProperty(navigator, 'standalone', { value: true }))

    await page.goto(`${MOCK}/settings`)
    await expect(page.getByTestId('install-state')).toHaveText('설치됨 · 앱으로 실행 중')
    const header = await page.locator('header').first().evaluate((el) => parseFloat(getComputedStyle(el).paddingTop))
    expect(header).toBe(47)
    const tabbar = await page.getByRole('navigation', { name: '주 메뉴' }).last().evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom))
    expect(tabbar).toBe(34)
    await shot(page, info.project.name, '21-standalone-settings')

    await page.goto(`${MOCK}/cmux/7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02`)
    await expect(page.getByTestId('bubble-user').first()).toBeVisible()
    const footer = await page.getByTestId('composer').evaluate((el) => parseFloat(getComputedStyle(el).paddingBottom))
    expect(footer).toBe(34)
    await shot(page, info.project.name, '22-standalone-cmux-chat')
  })

  test('settings shows install help in a browser tab', async ({ page }, info) => {
    await page.goto(`${MOCK}/settings`)
    await expect(page.getByTestId('install-state')).toHaveText('브라우저에서 실행 중')
    await expect(page.getByTestId('install-help')).toContainText('홈 화면에 추가')
    await shot(page, info.project.name, '23-settings-install')
  })
})
