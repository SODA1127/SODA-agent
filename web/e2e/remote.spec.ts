import { expect, test, type Page, type TestInfo } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, isMobile, shot } from './helpers'
import { AUTH as AUTH_URL } from './ports'

// Mock remote control (see src/api/mock/cmux.ts): any 6 digits pass the step-up once, 000000 is wrong.
const CMUX_LIVE = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01' // soda-agent 하네스, the mock ask's session
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02' // 브리핑 웹 다크 모드 테두리 (alive)
const ROOT = '/Users/me/projects'

async function check(page: Page, info: TestInfo) {
  await assertNoPageOverflow(page)
  await assertNoHorizontalOverflow(page, info)
}

test.describe('remote control (mock)', () => {
  test('composer, step-up modal, then the message lands', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}?speed=4`)
    const box = page.getByRole('textbox', { name: '메시지' })
    await box.fill('테두리 색을 한 단계 더 진하게 해 줘.\n다크 모드만 바꾸면 돼.')
    await expect(page.getByTestId('composer-send')).toBeEnabled()
    await check(page, info)
    await shot(page, info, '24-cmux-composer')
    if (isMobile(info)) await page.getByTestId('composer-send').click()
    else await box.press('Control+Enter')
    const code = page.getByLabel('인증 코드')
    await expect(code).toBeVisible()
    await expect(code).toHaveAttribute('inputmode', 'numeric')
    await expect(code).toHaveAttribute('autocomplete', 'one-time-code')
    await code.fill('000000')
    await expect(page.getByTestId('stepup-modal').getByRole('alert')).toContainText('맞지 않습니다')
    await check(page, info)
    await page.waitForTimeout(400) // let the sheet animation finish
    await shot(page, info, '25-stepup-modal')
    await code.fill('246810')
    await expect(page.getByTestId('stepup-modal')).toBeHidden()
    await expect(box).toHaveValue('')
    await expect(page.getByTestId('bubble-user').last()).toContainText('다크 모드만 바꾸면 돼.')
    await expect(page.getByTestId('bubble-assistant').last()).toContainText('확인했습니다')
  })

  test('sent bubbles: 전송 실패 with retry, 전달 대기, then the transcript message', async ({ page }, info) => {
    // The live session is busy (running), so cmux queues the message; the first send fails.
    await page.goto(`/cmux/${CMUX_LIVE}?stepup=1&sendfail=1`)
    const box = page.getByRole('textbox', { name: '메시지' })
    await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
    await box.fill('타입 오류 고치면 390px 스크린샷도 같이 봐 줘.')
    await page.getByTestId('composer-send').click()
    const failed = page.locator('[data-testid="bubble-pending"][data-status="failed"]')
    await expect(failed).toContainText('전송 실패')
    await box.fill('테스트가 끝나면 커밋하기 전에 알려 줘.')
    await page.getByTestId('composer-send').click()
    const queued = page.locator('[data-testid="bubble-pending"][data-status="queued"]')
    await expect(queued).toContainText('전달 대기')
    await expect(failed.getByTestId('pending-retry')).toBeVisible()
    await check(page, info)
    await shot(page, info, '42-cmux-sent-pending')
    await expect(queued).toHaveCount(0, { timeout: 20_000 })
    await failed.getByTestId('pending-retry').click()
    await expect(page.getByTestId('bubble-pending')).toHaveCount(0, { timeout: 20_000 })
    const mine = page.getByTestId('bubble-user').filter({ has: page.getByTestId('cmux-via') })
    await expect(mine).toHaveCount(2)
    await expect(mine.last()).toContainText('콘솔에서 보냄')
    await expect(page.getByText('테스트가 끝나면 커밋하기 전에 알려 줘.')).toHaveCount(1)
    await page.waitForTimeout(300)
    await check(page, info)
    await shot(page, info, '43-cmux-sent-reconciled')
  })

  test('transcript line before the send result: the 전달 대기 bubble does not stay', async ({ page }) => {
    await page.goto(`/cmux/${CMUX_WEB}?stepup=1&eventfirst=1`)
    await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
    await page.getByRole('textbox', { name: '메시지' }).fill('결과보다 기록이 먼저')
    await page.getByTestId('composer-send').click()
    await expect(page.getByTestId('bubble-user').filter({ hasText: '결과보다 기록이 먼저' })).toHaveCount(1)
    await expect(page.getByTestId('bubble-pending')).toHaveCount(0)
    await expect(page.getByText('결과보다 기록이 먼저')).toHaveCount(1)
    // Reload: nothing comes back from sessionStorage.
    await page.reload()
    await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
    await expect(page.getByTestId('bubble-pending')).toHaveCount(0)
  })

  test('✕ on a failed bubble removes it, with 되돌리기 for 4 s', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}?stepup=1&sendfail=1`)
    await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
    await page.getByRole('textbox', { name: '메시지' }).fill('이 메시지는 실패할 거야')
    await page.getByTestId('composer-send').click()
    const failed = page.locator('[data-testid="bubble-pending"][data-status="failed"]')
    await expect(failed).toContainText('전송 실패')
    const x = failed.getByRole('button', { name: '실패한 메시지 지우기' })
    await expect(x).toBeVisible()
    const box = await x.boundingBox()
    expect(box!.width).toBeGreaterThanOrEqual(44)
    expect(box!.height).toBeGreaterThanOrEqual(44)
    await expect(failed.getByTestId('pending-retry')).toBeVisible()
    await check(page, info)
    await shot(page, info, '55-failed-dismiss')
    await x.click()
    await expect(page.getByTestId('bubble-pending')).toHaveCount(0)
    await expect(page.getByTestId('undo-toast')).toBeVisible()
    await check(page, info)
    await shot(page, info, '56-dismiss-undo-toast')
    await page.getByTestId('undo-dismiss').click()
    await expect(failed).toBeVisible()
    // Gone after a reload too once dismissed for good.
    await failed.getByRole('button', { name: '실패한 메시지 지우기' }).click()
    await expect(page.getByTestId('undo-toast')).toHaveCount(0, { timeout: 6000 })
    await page.reload()
    await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
    await expect(page.getByTestId('bubble-pending')).toHaveCount(0)
  })

  test('new session from the cmux tab opens its chat', async ({ page }, info) => {
    await page.goto('/cmux?stepup=1&speed=4')
    await page.getByTestId('new-session-link').first().click()
    await expect(page).toHaveURL(/\/cmux\/new$/)
    await page.getByLabel('프로젝트').selectOption(`${ROOT}/users-api`)
    await page.getByLabel('프롬프트').fill('정렬 테스트가 가끔 실패해. created_at이 같을 때 id로 한 번 더 정렬하도록 고치고 테스트를 20번 돌려 확인해 줘.')
    await page.getByLabel('이름 (선택)').fill('users-api 정렬 고치기')
    await check(page, info)
    await shot(page, info, '26-new-session')
    await page.getByRole('button', { name: '세션 시작' }).click()
    await expect(page).toHaveURL(/\/cmux\/[0-9a-f-]{36}/)
    await expect(page.getByRole('heading', { name: 'users-api 정렬 고치기', level: 1 })).toBeVisible()
    await expect(page.getByTestId('bubble-user').first()).toContainText('정렬 테스트가')
    await check(page, info)
    await shot(page, info, '27-new-session-chat')
  })

  test('projects: real repos with sessions, detail, new project form', async ({ page }, info) => {
    await page.goto('/')
    await expect(page.getByTestId('project-card')).toHaveCount(5)
    await expect(page.getByTestId('project-card').first().getByTestId('project-sessions')).toContainText('soda-agent 하네스')
    if (!isMobile(info)) await expect(page.getByTestId('event-stream')).toBeVisible() // mocked sprints of SODA-agent
    await check(page, info)
    await shot(page, info, '28-projects-real')
    await page.goto('/projects/SODA-agent')
    await expect(page.getByTestId('project-detail')).toContainText(`${ROOT}/SODA-agent`)
    await expect(page.getByTestId('detail-start-session')).toBeVisible()
    await expect(page.getByTestId('sprint-row').first()).toBeVisible()
    if (!isMobile(info)) await expect(page.getByTestId('event-stream')).toBeVisible()
    await check(page, info)
    await shot(page, info, '29-project-detail')
    await page.goto('/projects/new?stepup=1&speed=4')
    await page.getByLabel('이름').fill('Todo App')
    await expect(page.getByText(/소문자·숫자로 시작/)).toBeVisible()
    await page.getByLabel('이름').fill('todo-app')
    await expect(page.getByText(`${ROOT}/todo-app`)).toBeVisible()
    await page.getByLabel('설명 (선택)').fill('폰에서 만든 할 일 앱')
    await page.getByLabel('첫 프롬프트').fill('Vite + React로 할 일 목록 앱 뼈대를 만들어 줘.')
    await expect(page.getByTestId('start-now')).toHaveAttribute('aria-checked', 'true')
    await check(page, info)
    await shot(page, info, '30-new-project')
    await page.getByRole('button', { name: '만들고 세션 시작' }).click()
    await expect(page).toHaveURL(/\/cmux\/[0-9a-f-]{36}/)
    await expect(page.getByRole('heading', { name: 'todo-app', level: 1 })).toBeVisible()
  })

  test('cmux permission ask: full input, approve after step-up', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_LIVE}?ask=1`)
    const panel = page.getByTestId('permission-panel')
    if (isMobile(info)) await expect(page.getByRole('dialog', { name: '권한 승인' })).toBeVisible() // opens by itself here
    else await expect(page.getByTestId('permission-float')).toBeVisible()
    await expect(panel.getByTestId('ask-source')).toContainText('soda-agent 하네스 (block/buzz 참고)')
    await expect(panel.getByTestId('ask-source')).toContainText(`${ROOT}/SODA-agent`)
    await expect(panel.getByTestId('ask-input')).toContainText('npx playwright install chromium')
    await check(page, info)
    await page.waitForTimeout(400)
    await shot(page, info, '31-cmux-permission')
    await panel.getByRole('button', { name: '승인' }).click()
    await page.getByLabel('인증 코드').fill('112233')
    await expect(panel).toBeHidden()
    await expect(page.getByTestId('tool-call').last()).toContainText('npm install')
  })

  test('settings: remote control state, step-up time left, lock now', async ({ page }, info) => {
    await page.goto('/settings?stepup=1')
    const section = page.getByTestId('remote-settings')
    await expect(section.getByTestId('remote-state')).toHaveText('켜짐')
    await expect(section.getByTestId('stepup-left')).toContainText(/(59|60):\d\d 남음/)
    await section.scrollIntoViewIfNeeded()
    await check(page, info)
    await shot(page, info, '32-settings-remote')
    await section.getByRole('button', { name: '지금 잠금' }).click()
    await expect(section.getByTestId('stepup-left')).toHaveText('잠김')
  })

  test('remote.disabled on the Mac turns writes off', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_WEB}?remote=off`)
    await expect(page.getByTestId('view-only')).toContainText('원격 제어가 꺼져')
    await page.goto('/cmux/new?remote=off')
    await expect(page.getByTestId('remote-notice')).toContainText('remote.disabled')
    await expect(page.getByRole('button', { name: '세션 시작' })).toBeDisabled()
    await check(page, info)
    await shot(page, info, '33-remote-disabled')
    await page.goto('/settings?remote=off')
    await expect(page.getByTestId('remote-state')).toContainText('꺼짐')
  })
})

test.describe('folder trust (mock)', () => {
  const TRUST = 'c8a1f3e4-2b7d-4e6a-9c10-5d4e3f2a1b07'

  test('badge in the list, card in the chat, trust after step-up', async ({ page }, info) => {
    await page.goto('/cmux?trust=1&speed=4')
    const row = page.getByTestId('cmux-workspace').filter({ hasText: '알림 시간대 버그 고치기' })
    await expect(row.getByTestId('workspace-statuses')).toContainText('trust this folder')
    await check(page, info)
    await shot(page, info, '36-trust-badge')
    await row.click()
    const card = page.getByTestId('trust-card')
    await expect(card.getByTestId('trust-path')).toHaveText(`${ROOT}/schedule-bot`)
    await check(page, info)
    await shot(page, info, '37-trust-card')
    await card.getByTestId('trust-accept').click()
    await page.getByLabel('인증 코드').fill('314159')
    await expect(card).toBeHidden()
    await expect(page.getByTestId('bubble-user').first()).toContainText('사용자 시간대로')
  })

  test('close the waiting session', async ({ page }) => {
    await page.goto(`/cmux/${TRUST}?trust=1&stepup=1`)
    await page.getByTestId('trust-close').click()
    await expect(page).toHaveURL(/\/cmux(\?|$)/)
    await expect(page.getByTestId('cmux-workspace').first()).toBeVisible()
    await expect(page.getByTestId('cmux-workspace').filter({ hasText: '알림 시간대 버그 고치기' })).toHaveCount(0)
  })
})

test.describe('cmux sidebar mirror (mock)', () => {
  const HARNESS_LIVE = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01'
  const NOTES_WS = 'a0000000-0000-4000-8000-000000000005'

  test('workspace list like the cmux sidebar', async ({ page }, info) => {
    await page.goto('/cmux?trust=1')
    const cards = page.getByTestId('cmux-workspace')
    await expect(cards).toHaveCount(7)
    await expect(cards.nth(2).getByTestId('workspace-unread')).toHaveText('2')
    await check(page, info)
    await shot(page, info, '38-cmux-workspaces')
  })

  test('older sessions of a workspace, and a workspace without Claude', async ({ page }, info) => {
    await page.goto(`/cmux/${HARNESS_LIVE}`)
    await expect(page.getByTestId('session-switcher')).toBeVisible()
    await check(page, info)
    await shot(page, info, '39-session-switcher')
    await page.goto(`/cmux/w/${NOTES_WS}`)
    await expect(page.getByTestId('no-session')).toContainText('Claude 세션 없음')
    await check(page, info)
    await shot(page, info, '40-no-session')
  })
})

test.describe('dark theme (remote control)', () => {
  test.use({ colorScheme: 'dark' })
  test('workspace list in dark', async ({ page }, info) => {
    await page.goto('/cmux?trust=1')
    await expect(page.getByTestId('cmux-workspace')).toHaveCount(7)
    await shot(page, info, '41-dark-cmux-workspaces')
  })

  test('permission ask and step-up modal in dark', async ({ page }, info) => {
    await page.goto(`/cmux/${CMUX_LIVE}?ask=1`)
    await expect(page.getByTestId('permission-panel')).toBeVisible()
    await page.waitForTimeout(400)
    await shot(page, info, '34-dark-cmux-permission')
    await page.goto(`/cmux/${CMUX_WEB}`)
    await page.getByRole('textbox', { name: '메시지' }).fill('다크에서 보내기')
    await page.getByTestId('composer-send').click()
    await expect(page.getByTestId('stepup-modal')).toBeVisible()
    await page.waitForTimeout(400)
    await shot(page, info, '35-dark-stepup')
  })
})

test.describe('HttpApi step-up round trip (production build, stubbed Worker)', () => {
  const AUTH = AUTH_URL
  const sid = '30e0516d-0000-4000-8000-0000000000aa'

  test('401 stepup_required → code → retry succeeds', async ({ page }) => {
    let unlocked = false
    const sent: unknown[] = []
    await page.route('**/api/session', (r) => r.fulfill({ json: { authenticated: true } }))
    await page.route('**/api/cmux/sessions', (r) =>
      r.fulfill({
        json: {
          runnerOnline: true,
          lastSeen: new Date().toISOString(),
          remote: { disabled: false },
          items: [{ id: sid, agent: 'claude', cwd: '/Users/me/Documents/git/real', title: '실제 워크스페이스', updated: new Date().toISOString(), pidExists: true, status: 'idle' }],
        },
      }),
    )
    await page.route('**/api/stepup', async (r) => {
      if (r.request().method() === 'GET') return r.fulfill({ json: { configured: true, active: unlocked, expiresAt: null } })
      const body = r.request().postDataJSON() as { code: string }
      if (body.code !== '777777') return r.fulfill({ status: 401, json: { error: 'invalid_code' } })
      unlocked = true
      return r.fulfill({ json: { ok: true, active: true, expiresAt: new Date(Date.now() + 900_000).toISOString() } })
    })
    await page.route(`**/api/cmux/sessions/${sid}/messages`, async (r) => {
      if (!unlocked) return r.fulfill({ status: 401, json: { error: 'stepup_required' } })
      sent.push(r.request().postDataJSON())
      return r.fulfill({ json: { ok: true, data: { sessionId: sid } } })
    })
    await page.routeWebSocket('**/api/cmux/sessions/*/stream*', (ws) => ws.send(JSON.stringify({ type: 'runner', online: true })))
    await page.routeWebSocket('**/api/cmux/live*', (ws) => {
      ws.send(JSON.stringify({ type: 'runner', online: true, remote: { disabled: false } }))
      ws.send(JSON.stringify({ type: 'asks', items: [] }))
    })
    await page.goto(`${AUTH}/cmux/${sid}`)
    await expect(page.getByRole('heading', { name: '실제 워크스페이스' })).toBeVisible()
    await page.getByRole('textbox', { name: '메시지' }).fill('진짜 백엔드로')
    await page.getByTestId('composer-send').click()
    await page.getByLabel('인증 코드').fill('123456')
    await expect(page.getByTestId('stepup-modal').getByRole('alert')).toContainText('맞지 않습니다')
    await page.getByLabel('인증 코드').fill('777777')
    await expect(page.getByTestId('stepup-modal')).toBeHidden()
    await expect.poll(() => sent).toEqual([{ text: '진짜 백엔드로' }])
  })
})
