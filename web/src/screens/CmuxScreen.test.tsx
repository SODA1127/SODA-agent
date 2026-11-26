import { screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { MockApi } from '../api/mock/MockApi'
import { MOCK_CMUX_IDS } from '../api/mock/cmux'
import { renderWithApp } from '../test/render'
import { CmuxScreen } from './CmuxScreen'

let api: MockApi
afterEach(() => {
  api?.dispose()
  window.__desktop = false
})

describe('CmuxScreen', () => {
  it('lists sessions newest first with name, path, alive badge and time', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: '/cmux', path: '/cmux' })
    const rows = await screen.findAllByTestId('cmux-row')
    expect(within(rows[0]).getByTestId('cmux-title')).toHaveTextContent('soda-agent 하네스 (block/buzz 참고)')
    expect(rows[0]).toHaveTextContent('/Users/me/projects/SODA-agent')
    // Same workspace title twice: the live one stays plain, the ended one is marked.
    expect(within(rows[0]).queryByTestId('cmux-title-suffix')).toBeNull()
    expect(within(rows[rows.length - 1]).getByTestId('cmux-title-suffix')).toHaveTextContent('이전 세션 · a41d9e ·')
    expect(within(rows[0]).getByTestId('alive-badge')).toHaveAttribute('data-alive', 'working')
    expect(within(rows[rows.length - 1]).getByTestId('alive-badge')).toHaveAttribute('data-alive', 'ended')
    expect(rows[1]).toHaveTextContent('14분 전')
    expect(screen.queryByTestId('runner-offline')).toBeNull()
  })

  it('shows the runner offline banner', async () => {
    api = new MockApi({ latency: 0, autoStart: false, cmuxRunnerOnline: false })
    renderWithApp(<CmuxScreen />, { api, route: '/cmux', path: '/cmux' })
    expect(await screen.findByTestId('runner-offline')).toHaveTextContent('오프라인')
  })

  it('opens a chat with bubbles, tool cards and the message composer', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    expect(await screen.findByTestId('bubble-user')).toHaveTextContent('다크 모드')
    expect(screen.getAllByTestId('bubble-assistant').length).toBeGreaterThan(2)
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
    await waitFor(() => expect(screen.getAllByTestId('cmux-row').length).toBeGreaterThan(3))
    const current = screen.getAllByTestId('cmux-row').find((r) => r.getAttribute('aria-current') === 'page')
    expect(current).toHaveTextContent('users-api')
    expect(await screen.findByTestId('bubble-user')).toHaveTextContent('users-api')
  })
})
