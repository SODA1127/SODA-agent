import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../api/mock/MockApi'
import { MOCK_CMUX_IDS, MOCK_WS_IDS } from '../api/mock/cmux'
import { renderWithApp } from '../test/render'
import { CmuxScreen } from './CmuxScreen'

let api: MockApi
afterEach(() => {
  api?.dispose()
  window.__desktop = false
})

describe('CmuxScreen', () => {
  it('mirrors the cmux sidebar: workspaces in order with statuses, unread, notification and short cwd', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: '/cmux', path: '/cmux' })
    const cards = await screen.findAllByTestId('cmux-workspace')
    expect(cards.map((c) => within(c).getByTestId('workspace-title').textContent)).toEqual([
      'soda-agent 하네스 (block/buzz 참고)',
      'users-api 정렬 테스트 가끔 실패',
      '브리핑 웹 다크 모드 테두리',
      '회의 메모 정리',
      '배포 스크립트에 롤백 단계 넣기 — 스테이징에서 먼저 확인하고 프로덕션으로 넘기는 순서까지 정리',
      'MATLAB 과제 그래프',
    ])
    expect(cards[0]).toHaveAttribute('data-selected', 'true') // cmux's selected workspace
    expect(cards[0]).toHaveAttribute('href', `/cmux/${MOCK_CMUX_IDS.live}`) // the newest live session
    expect(within(cards[1]).getByTestId('workspace-unread')).toHaveTextContent('2')
    expect(within(cards[1]).getByTestId('workspace-statuses')).toHaveTextContent('Waiting')
    expect(within(cards[1]).getByTestId('workspace-notification')).toHaveTextContent('Claude is waiting for your input')
    expect(cards[3]).toHaveTextContent('~')
    expect(cards[3]).toHaveAttribute('href', `/cmux/w/${MOCK_WS_IDS.notes}`) // no Claude session
    expect(within(cards[4]).getByTestId('workspace-statuses')).toHaveTextContent('완료')
  })

  it('falls back to the session list when the runner sends no workspaces (older runner)', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    api.listCmuxWorkspaces = async () => ({ runnerOnline: true, lastSeen: null, items: [] })
    renderWithApp(<CmuxScreen />, { api, route: '/cmux', path: '/cmux' })
    const rows = await screen.findAllByTestId('cmux-row')
    expect(within(rows[0]).getByTestId('cmux-title')).toHaveTextContent('soda-agent 하네스 (block/buzz 참고)')
    expect(within(rows[rows.length - 1]).getByTestId('cmux-title-suffix')).toHaveTextContent('이전 세션 · a41d9e ·')
    expect(rows[1]).toHaveTextContent('14분 전')
  })

  it('a workspace without Claude shows the no-session state', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/w/${MOCK_WS_IDS.notes}`, path: '/cmux/w/:workspaceId' })
    expect(await screen.findByTestId('no-session')).toHaveTextContent('Claude 세션 없음')
    expect(screen.queryByTestId('no-session-start')).toBeNull() // ~ is not a project folder
  })

  it('a workspace with two sessions gets a session switcher in the chat', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.live}`, path: '/cmux/:sessionId' })
    const sw = await screen.findByTestId('session-switcher')
    expect(within(sw).getAllByRole('option').map((o) => o.textContent)).toEqual([
      expect.stringContaining('지금 세션'),
      expect.stringContaining('이전 세션'),
    ])
  })

  it('shows the runner offline banner', async () => {
    api = new MockApi({ latency: 0, autoStart: false, cmuxRunnerOnline: false })
    renderWithApp(<CmuxScreen />, { api, route: '/cmux', path: '/cmux' })
    expect(await screen.findByTestId('runner-offline')).toHaveTextContent('오프라인')
  })

  it('opens a chat with bubbles, tool cards and the message composer', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    expect((await screen.findAllByTestId('bubble-user'))[0]).toHaveTextContent('다크 모드')
    expect(screen.getAllByTestId('bubble-assistant').length).toBeGreaterThan(2)
    // A message another agent sent with cmux carries its sender.
    expect(screen.getByTestId('cmux-via')).toHaveTextContent('design-review에서 보냄')
    const cards = screen.getAllByTestId('tool-call')
    expect(cards.some((c) => c.getAttribute('data-status') === 'failed')).toBe(true)
    expect(await screen.findByTestId('composer')).toBeInTheDocument()
    expect(screen.getByRole('textbox', { name: '메시지' })).toBeInTheDocument()
    expect(screen.queryByTestId('view-only')).toBeNull()
    expect(screen.getByRole('link', { name: '뒤로' })).toHaveAttribute('href', '/cmux')
  })

  it('an ended session is view-only', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.ended}`, path: '/cmux/:sessionId' })
    await waitFor(() => expect(screen.getByTestId('view-only')).toHaveTextContent('세션이 끝나'))
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('desktop shows list and chat side by side', async () => {
    window.__desktop = true
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.api}`, path: '/cmux/:sessionId' })
    expect(await screen.findByTestId('cmux-desktop')).toBeInTheDocument()
    await waitFor(() => expect(screen.getAllByTestId('cmux-workspace').length).toBeGreaterThan(3))
    const current = screen.getAllByTestId('cmux-workspace').find((r) => r.getAttribute('aria-current') === 'page')
    expect(current).toHaveTextContent('users-api')
    expect(await screen.findByTestId('bubble-user')).toHaveTextContent('users-api')
  })

})

describe('older history', () => {
  it('starts with the tail, loads older pages on tap until 대화의 시작, and keeps them across a remount', async () => {
    const user = userEvent.setup()
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, cmuxLongHistory: true })
    const route = `/cmux/${MOCK_CMUX_IDS.home}`
    const first = renderWithApp(<CmuxScreen />, { api, route, path: '/cmux/:sessionId' })
    await waitFor(() => expect(screen.getAllByTestId('bubble-user').at(-1)).toHaveTextContent('160번째 요청'))
    // Only the last 200 lines: the early turns are not there yet.
    expect(screen.queryByText(/^1번째 요청/)).toBeNull()
    const tail = screen.getAllByTestId('bubble-user').length
    expect(tail).toBeLessThan(60)
    let pages = 0
    while (!screen.queryByTestId('history-start') && pages < 12) {
      await user.click(await screen.findByTestId('history-more'))
      await waitFor(() => expect(screen.queryByTestId('history-loading')).toBeNull())
      pages += 1
    }
    expect(screen.getByTestId('history-start')).toHaveTextContent('대화의 시작')
    expect(pages).toBeGreaterThan(3)
    const users = screen.getAllByTestId('bubble-user')
    expect(users).toHaveLength(160) // every turn once (deduped by seq)
    expect(users[0]).toHaveTextContent('1번째 요청')
    // Leave the chat and come back (same app): the history is still there.
    first.unmount()
    renderWithApp(<CmuxScreen />, { api, route, path: '/cmux/:sessionId' })
    await waitFor(() => expect(screen.getAllByTestId('bubble-user')).toHaveLength(160))
    expect(screen.getByTestId('history-start')).toBeInTheDocument()
  })
})

describe('older history: a lost reply', () => {
  afterEach(() => vi.useRealTimers())

  it('stops the spinner after 15 s with 불러오지 못했어요 · 다시 시도, and the retry loads', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    api = new MockApi({ latency: 0, autoStart: false, speed: 100, cmuxLongHistory: true, cmuxHistoryDrop: 1 })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.home}`, path: '/cmux/:sessionId' })
    await waitFor(() => expect(screen.getAllByTestId('bubble-user').at(-1)).toHaveTextContent('160번째 요청'))
    const before = screen.getAllByTestId('bubble-user').length
    await user.click(screen.getByTestId('history-more'))
    expect(screen.getByTestId('history-loading')).toBeInTheDocument()
    await vi.advanceTimersByTimeAsync(14_000)
    expect(screen.getByTestId('history-loading')).toBeInTheDocument()
    await vi.advanceTimersByTimeAsync(1_500)
    expect(screen.queryByTestId('history-loading')).toBeNull()
    expect(screen.getByTestId('history-more')).toHaveTextContent('불러오지 못했어요 · 다시 시도')
    await user.click(screen.getByTestId('history-more'))
    await vi.advanceTimersByTimeAsync(100)
    await waitFor(() => expect(screen.getAllByTestId('bubble-user').length).toBeGreaterThan(before))
    expect(screen.getByTestId('history-more')).toHaveTextContent('이전 대화 불러오기')
  })
})

describe('stream start point', () => {
  it('a fresh chat starts from the tail even when an old sent bubble waits; a reconnect resumes from the last seq', async () => {
    const { pendingStore, forgetSeen } = await import('../state/pendingMessages')
    forgetSeen()
    // A bubble sent long ago (its seq is far back) is still waiting in sessionStorage.
    const p = pendingStore.add(MOCK_CMUX_IDS.web, '오래된 대기 메시지')
    pendingStore.update(MOCK_CMUX_IDS.web, p.localId, { status: 'queued', messageId: 'never-seen', afterSeq: 4580 })
    api = new MockApi({ latency: 0, autoStart: false, speed: 100 })
    const calls: number[] = []
    const real = api.subscribeCmux.bind(api)
    api.subscribeCmux = (id, since, cb, onStatus) => {
      calls.push(since)
      return real(id, since, cb, onStatus)
    }
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    await screen.findAllByTestId('bubble-assistant')
    expect(calls[0]).toBe(0) // never 4580
    api.simulateDisconnect(10)
    await waitFor(() => expect(calls.length).toBeGreaterThan(1), { timeout: 5000 })
    expect(calls.at(-1)).toBeGreaterThan(0) // resumes from the highest seq it has
    pendingStore.clear()
  })
})
