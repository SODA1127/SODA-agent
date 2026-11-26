import { screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { MockApi } from '../../api/mock/MockApi'
import { MOCK_AGENT_IDS, MOCK_CMUX_IDS } from '../../api/mock/cmux'
import { CmuxScreen } from '../../screens/CmuxScreen'
import { renderWithApp } from '../../test/render'

const LIVE = MOCK_CMUX_IDS.live
const PATH = '/cmux/:sessionId/agent/:agentId'

let api: MockApi
afterEach(() => {
  api?.dispose()
  window.__desktop = false
})

describe('subagent sub-session', () => {
  it('opens read-only with the description, a 서브에이전트 chip, the parent state and a back link', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${LIVE}/agent/${MOCK_AGENT_IDS.review}`, path: PATH })
    // The description arrives with the parent's tasks snapshot.
    await waitFor(() => expect(screen.getByTestId('subagent-title')).toHaveTextContent('cmux 목록 화면 코드 리뷰'))
    expect(screen.getByTestId('subagent-chip')).toHaveTextContent('서브에이전트')
    expect(await screen.findByTestId('subagent-status')).toHaveAttribute('data-status', 'running')
    expect(screen.getByTestId('view-only-subagent')).toHaveTextContent('보기 전용 · 서브에이전트')
    expect(screen.queryByTestId('composer')).toBeNull()
    expect(screen.queryByTestId('tasks-panel')).toBeNull()
    expect(screen.getByRole('link', { name: '뒤로' })).toHaveAttribute('href', `/cmux/${LIVE}`)
    await waitFor(() => expect(screen.getAllByTestId('bubble-assistant').at(-1)).toHaveTextContent('min-h-11'))
    expect(screen.queryByTestId('open-subagent')).toBeNull() // no nesting from inside a subagent
  })

  it('a finished agent shows 완료; an unknown one still opens with a generic title', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const { unmount } = renderWithApp(<CmuxScreen />, { api, route: `/cmux/${LIVE}/agent/${MOCK_AGENT_IDS.explore}`, path: PATH })
    expect(await screen.findByTestId('subagent-status')).toHaveAttribute('data-status', 'completed')
    unmount()
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${LIVE}/agent/ffffffffffffffff`, path: PATH })
    expect(await screen.findByTestId('subagent-title')).toHaveTextContent('서브에이전트')
    expect(await screen.findByText('대화를 볼 수 없습니다')).toBeInTheDocument()
  })

  it('tasks panel agent rows and Agent tool cards link to the subagent; shells do not', async () => {
    window.__desktop = true
    api = new MockApi({ latency: 0, autoStart: false })
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${LIVE}`, path: '/cmux/:sessionId' })
    const panel = await screen.findByTestId('tasks-panel')
    const rows = within(panel).getAllByTestId('task-row')
    const bash = rows.find((r) => r.dataset.kind === 'bash')!
    expect(within(bash).queryByTestId('task-open')).toBeNull()
    const review = rows.find((r) => r.textContent?.includes('코드 리뷰'))!
    expect(within(review).getByTestId('task-open')).toHaveAttribute('href', `/cmux/${LIVE}/agent/${MOCK_AGENT_IDS.review}`)
    expect(await screen.findByTestId('open-subagent')).toHaveAttribute('href', `/cmux/${LIVE}/agent/${MOCK_AGENT_IDS.explore}`)
  })
})
