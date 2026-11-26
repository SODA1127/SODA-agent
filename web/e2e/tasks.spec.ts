import { expect, test } from '@playwright/test'
import { assertNoHorizontalOverflow, assertNoPageOverflow, isMobile, shot } from './helpers'

// Mock live session (src/api/mock/cmux.ts LIVE_TASKS): 3 running, 1 just completed, 1 just failed.
const CMUX_LIVE = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01'
const CMUX_WEB = '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02'

for (const scheme of ['light', 'dark'] as const) {
  test.describe(`background tasks panel (${scheme})`, () => {
    test.use({ colorScheme: scheme })

    test('running count, rows with chips and live elapsed time', async ({ page }, info) => {
      await page.goto(`/cmux/${CMUX_LIVE}?speed=0.25`)
      const panel = page.getByTestId('tasks-panel')
      await expect(panel).toContainText('백그라운드 작업 3개 실행 중')
      // Above the composer, below the chat.
      const [p, c] = await Promise.all([panel.boundingBox(), page.getByTestId('composer').boundingBox()])
      expect(p!.y + p!.height).toBeLessThanOrEqual(c!.y + 1)
      const suffix = scheme === 'dark' ? '-dark' : ''
      if (isMobile(info)) {
        await expect(page.getByTestId('tasks-list')).toHaveCount(0)
        await expect(page.getByTestId('tasks-peek')).toContainText('npm run dev')
        await assertNoPageOverflow(page)
        await assertNoHorizontalOverflow(page, info)
        await shot(page, info, `50-cmux-tasks-collapsed${suffix}`)
        await page.getByTestId('tasks-toggle').click()
      }
      const rows = page.getByTestId('task-row')
      await expect(rows).toHaveCount(5)
      await expect(rows.nth(1)).toContainText('code-reviewer')
      await expect(rows.nth(3)).toHaveAttribute('data-status', 'failed')
      await expect(rows.nth(4)).toHaveAttribute('data-status', 'completed')
      const t0 = await rows.first().getByTestId('task-elapsed').textContent()
      await expect(rows.first().getByTestId('task-elapsed')).not.toHaveText(t0!, { timeout: 3000 })
      await assertNoPageOverflow(page)
      await assertNoHorizontalOverflow(page, info)
      await shot(page, info, `51-cmux-tasks-expanded${suffix}`)
    })
  })
}

test('no panel on a session without background tasks', async ({ page }) => {
  await page.goto(`/cmux/${CMUX_WEB}`)
  await expect(page.getByTestId('bubble-assistant').first()).toBeVisible()
  await expect(page.getByTestId('tasks-panel')).toHaveCount(0)
})

test('panel still shows when the stream starts past the snapshot (since > its seq)', async ({ page }) => {
  // A message sent before a reload makes the chat stream start at its seq, here past every mock line.
  await page.addInitScript((sid) => {
    const pending = [{ localId: 'p1', text: '대기 중인 메시지', createdAt: Date.now(), status: 'queued', messageId: 'm-1', afterSeq: 9000 }]
    sessionStorage.setItem('soda.cmux.pending.v1', JSON.stringify({ [sid]: pending }))
  }, CMUX_LIVE)
  await page.goto(`/cmux/${CMUX_LIVE}?speed=0.25`)
  await expect(page.getByTestId('bubble-pending')).toBeVisible()
  await expect(page.getByTestId('tasks-panel')).toContainText('백그라운드 작업 3개 실행 중')
  // Leave and come back: a new stream, again from since=9000.
  await page.goto('/cmux')
  await page.goto(`/cmux/${CMUX_LIVE}?speed=0.25`)
  await expect(page.getByTestId('tasks-panel')).toContainText('백그라운드 작업 3개 실행 중')
})


for (const scheme of ['light', 'dark'] as const) {
  test.describe(`subagent chat (${scheme})`, () => {
    test.use({ colorScheme: scheme })

    test('tap a running agent task: its chat opens read-only; back returns to the parent', async ({ page }, info) => {
      await page.goto(`/cmux/${CMUX_LIVE}?speed=0.25`)
      const panel = page.getByTestId('tasks-panel')
      await expect(panel).toContainText('백그라운드 작업 3개 실행 중')
      if (isMobile(info)) await page.getByTestId('tasks-toggle').click()
      // Shells have no transcript: not tappable.
      await expect(page.locator('[data-testid="task-row"][data-kind="bash"] [data-testid="task-open"]')).toHaveCount(0)
      await page.getByTestId('task-row').filter({ hasText: '코드 리뷰' }).getByTestId('task-open').click()
      await expect(page).toHaveURL(new RegExp(`/cmux/${CMUX_LIVE}/agent/a1c0de0000000c01$`))
      await expect(page.getByTestId('subagent-title')).toHaveText('cmux 목록 화면 코드 리뷰')
      await expect(page.getByTestId('subagent-chip')).toBeVisible()
      await expect(page.getByTestId('subagent-status')).toHaveAttribute('data-status', 'running')
      await expect(page.getByTestId('view-only-subagent')).toContainText('보기 전용 · 서브에이전트')
      await expect(page.getByTestId('composer')).toHaveCount(0)
      await expect(page.getByTestId('bubble-assistant').last()).toContainText('min-h-11')
      await assertNoPageOverflow(page)
      await assertNoHorizontalOverflow(page, info)
      await shot(page, info, `52-cmux-subagent${scheme === 'dark' ? '-dark' : ''}`)
      await page.getByRole('link', { name: '뒤로' }).click()
      await expect(page).toHaveURL(new RegExp(`/cmux/${CMUX_LIVE}$`))
      await expect(page.getByTestId('composer')).toBeVisible()
      await expect(page.getByTestId('tasks-panel')).toBeVisible()
    })
  })
}

test('an Agent tool card opens the same subagent view', async ({ page }) => {
  await page.goto(`/cmux/${CMUX_LIVE}?speed=0.25`)
  await page.getByTestId('open-subagent').first().click()
  await expect(page).toHaveURL(new RegExp(`/agent/a1c0de0000000e01$`))
  await expect(page.getByTestId('subagent-title')).toHaveText('AppShell 탭 구성 조사')
  await expect(page.getByTestId('subagent-status')).toHaveAttribute('data-status', 'completed')
})
