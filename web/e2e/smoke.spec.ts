import { expect, test, type Page, type TestInfo } from '@playwright/test'

// Seeded MockApi ids (see src/api/mock/seed.ts):
const LIVE_PERMISSION = 'sp-0144' // users-api, permission scenario, starts on load
const LIVE_RETRY = 'sp-0146' // schedule-bot, retry scenario, starts on load
const DONE_HANDOFF = 'sp-0141' // briefing-web, finished with a 3-file diff
// Seeded mock cmux sessions (see src/api/mock/cmux.ts):
const CMUX_LIVE = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01' // SODA-agent, scripted live chat
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02' // briefing-web, history with a failed build

async function shot(page: Page, info: TestInfo, name: string) {
  await page.screenshot({ path: `screenshots/${info.project.name}-${name}.png`, fullPage: false })
}

/** Mobile checks: no horizontal scroll at 390px, and every visible control is at least 44px tall. */
async function assertNoHorizontalOverflow(page: Page, info: TestInfo) {
  if (info.project.name !== 'mobile') return
  const { scrollWidth, innerWidth, small } = await page.evaluate(() => {
    const controls = document.querySelectorAll<HTMLElement>(
      'button, a[href], select, input, textarea, summary, [role="radio"]',
    )
    const small: string[] = []
    for (const el of controls) {
      const r = el.getBoundingClientRect()
      if (r.width === 0 || r.height === 0) continue // hidden
      if (el.closest('p')) continue // inline text links
      if (r.height < 44) small.push(`${el.tagName.toLowerCase()} "${(el.textContent ?? '').trim().slice(0, 30)}" ${Math.round(r.height)}px`)
    }
    return { scrollWidth: document.documentElement.scrollWidth, innerWidth: window.innerWidth, small }
  })
  expect(scrollWidth, 'no horizontal scroll at 390px').toBeLessThanOrEqual(innerWidth)
  expect(small, 'touch targets >= 44px').toEqual([])
}

const isMobile = (info: TestInfo) => info.project.name === 'mobile'

test.describe('screens', () => {
  test('projects', async ({ page }, info) => {
    await page.goto('/')
    await expect(page.getByTestId('project-card').first()).toBeVisible()
    await expect(page.getByTestId('project-card')).toHaveCount(5)
    if (!isMobile(info)) await expect(page.getByTestId('event-stream')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '01-projects')
  })

  test('project sessions', async ({ page }, info) => {
    await page.goto('/projects/briefing-web')
    await expect(page.getByTestId('sprint-row').first()).toBeVisible()
    if (!isMobile(info)) await expect(page.getByTestId('session-embedded')).toBeVisible()
    await page.waitForTimeout(400)
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '02-project-sessions')
  })

  test('new sprint', async ({ page }, info) => {
    await page.goto('/new?project=users-api')
    await expect(page.getByLabel('목표')).toBeVisible()
    await page.getByLabel('스킬').selectOption('devops')
    await expect(page.getByTestId('profile-note')).toContainText('낮췄습니다')
    await expect(page.getByRole('radio', { name: 'full' })).toBeDisabled()
    await page.getByLabel('목표').fill('배포 스크립트에 롤백 단계 추가')
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '03-new-sprint')
  })

  test('live session', async ({ page }, info) => {
    await page.goto(`/sprints/${LIVE_RETRY}?speed=4`)
    await expect(page.getByTestId('tool-call').first()).toBeVisible()
    await page.waitForTimeout(2500)
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '04-live-session')
  })

  test('permission ask', async ({ page }, info) => {
    await page.goto(`/sprints/${LIVE_PERMISSION}?speed=4`)
    await expect(page.getByTestId('permission-panel')).toBeVisible()
    await expect(page.getByTestId('countdown')).toContainText(/1:5\d|2:00/)
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '05-permission')
  })

  test('permission badge elsewhere', async ({ page }, info) => {
    await page.goto('/sessions?speed=4')
    await expect(page.getByTestId('pending-badge').first()).toHaveText('1')
    if (isMobile(info)) await expect(page.getByTestId('permission-pill')).toBeVisible()
    else await expect(page.getByTestId('permission-float')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '06-sessions-with-pending')
  })

  test('result', async ({ page }, info) => {
    await page.goto(`/sprints/${DONE_HANDOFF}/result`)
    await expect(page.getByTestId('evaluation')).toContainText('90')
    await expect(page.getByTestId(isMobile(info) ? 'diff-mobile' : 'diff-desktop')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '07-result')
  })

  test('finished session stream', async ({ page }, info) => {
    await page.goto(`/sprints/${DONE_HANDOFF}`)
    await expect(page.getByTestId('handoff').first()).toBeVisible()
    await expect(page.getByTestId('done-marker')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '08-finished-session')
  })

  test('settings and disconnect banner', async ({ page }, info) => {
    await page.goto(`/settings`)
    await expect(page.getByText('시스템 설정을 따름')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '09-settings')
    // Running sprints are streamed in the background; drop those streams.
    await page.getByTestId('simulate-disconnect').click()
    await expect(page.getByTestId('disconnect-banner')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '10-disconnected')
    await expect(page.getByTestId('disconnect-banner')).toBeHidden({ timeout: 15_000 })
  })
})

test.describe('cmux sessions', () => {
  test('list', async ({ page }, info) => {
    await page.goto('/cmux')
    await expect(page.getByTestId('cmux-row').first()).toContainText('SODA-agent')
    await expect(page.getByTestId('cmux-row')).toHaveCount(5)
    await expect(page.getByRole('link', { name: 'cmux', exact: true }).first()).toHaveAttribute('aria-current', 'page')
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '13-cmux-list')
  })

  test('chat', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}`)
    await expect(page.getByTestId('bubble-user').first()).toBeVisible()
    await expect(page.getByTestId('tool-call').first()).toBeVisible()
    await expect(page.getByTestId('view-only')).toContainText('보기 전용')
    if (isMobile(info)) {
      await expect(page.getByRole('navigation', { name: '주 메뉴' })).toBeHidden() // full-screen chat
    } else {
      await expect(page.getByTestId('cmux-desktop')).toBeVisible()
      await expect(page.locator('[data-testid="cmux-row"][aria-current="page"]')).toContainText('briefing-web')
    }
    // Pinned to the newest message.
    await expect
      .poll(() => page.getByTestId('cmux-scroll').evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight))
      .toBeLessThan(2)
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '14-cmux-chat')
  })

  test('live chat: jump button when scrolled up', async ({ page }, info) => {
    // A short window so the scripted chat overflows quickly at both widths.
    await page.setViewportSize({ width: isMobile(info) ? 390 : 1440, height: isMobile(info) ? 844 : 640 })
    await page.goto(`/cmux/${CMUX_LIVE}?speed=3`)
    await expect(page.getByTestId('bubble-user').first()).toBeVisible()
    const scroller = page.getByTestId('cmux-scroll')
    await expect.poll(() => scroller.evaluate((el) => el.scrollHeight - el.clientHeight), { timeout: 15_000 }).toBeGreaterThan(200)
    // Scroll to the top and fire the scroll event now, so a resize in the same frame cannot re-pin.
    await scroller.evaluate((el) => {
      el.scrollTop = 0
      el.dispatchEvent(new Event('scroll'))
    })
    await expect(page.getByTestId('new-messages')).toBeVisible({ timeout: 10_000 })
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '15-cmux-new-messages')
    await page.getByTestId('new-messages').click()
    await expect(page.getByTestId('new-messages')).toBeHidden()
    await expect
      .poll(() => scroller.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight))
      .toBeLessThan(80)
  })

  test('runner offline', async ({ page }, info) => {
    await page.goto(`/cmux${isMobile(info) ? '' : `/${CMUX_WEB}`}?runner=offline`)
    await expect(page.getByTestId('runner-offline').first()).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '16-cmux-offline')
  })

  test('reconnect banner after a dropped stream', async ({ page }, info) => {
    await page.goto('/settings')
    await page.getByTestId('simulate-disconnect').click()
    await page.getByRole('link', { name: 'cmux', exact: true }).first().click()
    await page.getByTestId('cmux-row').first().click()
    await expect(page.getByTestId('cmux-reconnecting')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await expect(page.getByTestId('cmux-reconnecting')).toBeHidden({ timeout: 15_000 })
    await expect(page.getByTestId('bubble-user').first()).toBeVisible()
  })
})

test.describe('dark theme', () => {
  test.use({ colorScheme: 'dark' })
  test('projects and session in dark', async ({ page }, info) => {
    await page.goto('/')
    await expect(page.getByTestId('project-card').first()).toBeVisible()
    if (!isMobile(info)) await expect(page.getByTestId('event-stream')).toBeVisible()
    await shot(page, info, '11-dark-projects')
    await page.goto(`/sprints/${LIVE_PERMISSION}?speed=4`)
    await expect(page.getByTestId('permission-panel')).toBeVisible()
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '12-dark-permission')
    await page.goto(`/cmux/${CMUX_WEB}`)
    await expect(page.getByTestId('bubble-user').first()).toBeVisible()
    await shot(page, info, '18-dark-cmux-chat')
  })
})

test.describe('flows', () => {
  test('approve a permission ask and the run continues to done', async ({ page }, info) => {
    await page.goto(`/sprints/${LIVE_PERMISSION}?speed=8`)
    await expect(page.getByTestId('permission-panel')).toBeVisible()
    if (isMobile(info)) await page.getByRole('button', { name: '승인', exact: true }).click()
    else await page.keyboard.press('a')
    await expect(page.getByTestId('permission-panel')).toBeHidden()
    await expect(page.getByTestId('permission-item').first()).toContainText('승인 · 사용자')
    await expect(page.getByTestId('done-marker')).toBeVisible({ timeout: 30_000 })
  })

  test('deny with D on desktop takes the fallback branch', async ({ page }, info) => {
    test.skip(isMobile(info), 'keyboard shortcuts are desktop-only')
    await page.goto(`/sprints/${LIVE_PERMISSION}?speed=8`)
    await expect(page.getByTestId('permission-card')).toBeVisible()
    await page.keyboard.press('d')
    await expect(page.getByTestId('permission-item').first()).toContainText('거부 · 사용자')
    await expect(page.getByText('설치가 거부되어')).toBeVisible({ timeout: 20_000 })
  })

  test('start a sprint, cancel it with confirm', async ({ page }) => {
    await page.goto('/new?project=soda-agent&speed=4')
    await page.getByLabel('mock 시나리오').selectOption('cancel')
    await page.getByLabel('목표').fill('긴 작업 취소 테스트')
    await page.getByRole('button', { name: '스프린트 시작' }).click()
    await expect(page).toHaveURL(/\/sprints\/sp-\d+$/)
    await expect(page.getByTestId('tool-call').first()).toBeVisible()
    await page.getByTestId('cancel-start').click()
    await page.getByTestId('cancel-confirm-btn').click()
    await expect(page.getByTestId('done-marker')).toContainText('user_cancelled')
  })

  test('start a success sprint and open its result', async ({ page }) => {
    await page.goto('/new?project=briefing-web&speed=20')
    await page.getByLabel('mock 시나리오').selectOption('success')
    await page.getByLabel('목표').fill('토글 추가')
    await page.getByRole('button', { name: '스프린트 시작' }).click()
    await expect(page.getByTestId('done-marker')).toBeVisible({ timeout: 30_000 })
    await page.getByRole('link', { name: '결과 보기' }).click()
    await expect(page.getByTestId('evaluation')).toContainText('92')
  })
})

test.describe('login (auth build, /api stubbed)', () => {
  const AUTH = 'http://localhost:4174'

  test('redirects to /login and signs in', async ({ page }, info) => {
    let authed = false
    await page.route('**/api/session', (r) =>
      r.fulfill({ json: { authenticated: authed }, headers: { 'content-type': 'application/json' } }),
    )
    await page.route('**/api/login', async (r) => {
      const body = r.request().postDataJSON() as { password: string }
      if (body.password === 'correct horse') {
        authed = true
        return r.fulfill({ status: 200, json: { ok: true } })
      }
      return r.fulfill({ status: 401, json: { error: 'invalid' } })
    })
    await page.goto(`${AUTH}/sessions`)
    await expect(page).toHaveURL(/\/login\?next=%2Fsessions/)
    await page.getByLabel('비밀번호').fill('wrong')
    await page.getByRole('button', { name: '로그인' }).click()
    await expect(page.getByRole('alert')).toHaveText('비밀번호가 맞지 않습니다.')
    await assertNoHorizontalOverflow(page, info)
    await shot(page, info, '00-login')
    await page.getByLabel('비밀번호').fill('correct horse')
    await page.getByRole('button', { name: '로그인' }).click()
    await expect(page).toHaveURL(`${AUTH}/sessions`)
    await expect(page.getByRole('heading', { name: '세션' })).toBeVisible()
  })

  test('cmux over HttpApi (production build, stubbed Worker)', async ({ page }, info) => {
    const sid = '30e0516d-0000-4000-8000-0000000000aa'
    await page.route('**/api/session', (r) => r.fulfill({ json: { authenticated: true } }))
    await page.route('**/api/cmux/sessions', (r) =>
      r.fulfill({
        json: {
          runnerOnline: true,
          lastSeen: new Date().toISOString(),
          items: [
            { id: sid, agent: 'claude', cwd: '/Users/me/projects/real-thing', updated: new Date().toISOString(), pidExists: true, status: 'running' },
          ],
        },
      }),
    )
    let streamUrl = ''
    await page.routeWebSocket('**/api/cmux/sessions/*/stream*', (ws) => {
      streamUrl = ws.url()
      ws.send(JSON.stringify({ type: 'runner', online: true }))
      ws.send(
        JSON.stringify({
          type: 'events',
          events: [
            { seq: 3, sub: 0, kind: 'message', role: 'user', text: 'HttpApi로 받은 질문', ts: new Date().toISOString() },
            { seq: 5, sub: 0, kind: 'tool_call', id: 't1', name: 'Bash', input: 'git status' },
            { seq: 6, sub: 0, kind: 'tool_result', id: 't1', ok: true, text: 'nothing to commit' },
            { seq: 8, sub: 0, kind: 'message', role: 'assistant', text: '작업 트리가 깨끗합니다.' },
          ],
        }),
      )
    })
    await page.goto(`${AUTH}/cmux`)
    await expect(page.getByTestId('cmux-row')).toContainText('real-thing')
    await page.getByTestId('cmux-row').click()
    await expect(page.getByTestId('bubble-assistant')).toContainText('작업 트리가 깨끗합니다.')
    expect(streamUrl).toMatch(new RegExp(`/api/cmux/sessions/${sid}/stream\\?since=0$`))
    await page.goto(`${AUTH}/settings`)
    await expect(page.getByTestId('mode-http')).toBeVisible()
    await expect(page.getByTestId('mode-mock')).toBeVisible()
    await shot(page, info, '17-settings-api-modes')
  })

  test('shows the rate-limit message on 429', async ({ page }) => {
    await page.route('**/api/session', (r) => r.fulfill({ json: { authenticated: false } }))
    await page.route('**/api/login', (r) => r.fulfill({ status: 429, json: { error: 'rate_limited' } }))
    await page.goto(`${AUTH}/login`)
    await page.getByLabel('비밀번호').fill('x')
    await page.getByRole('button', { name: '로그인' }).click()
    await expect(page.getByRole('alert')).toContainText('1분 뒤에')
  })
})
