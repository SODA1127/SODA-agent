import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../../api/mock/MockApi'
import type { PermissionAskView } from '../../state/sprintReducer'
import { renderWithApp } from '../../test/render'
import { Countdown } from './PermissionPanel'
import { PermissionDock } from './PermissionSheet'

afterEach(() => {
  window.__desktop = false
})

async function apiWithAsks(n: number) {
  const api = new MockApi({ latency: 0, autoStart: false, speed: Infinity })
  const ids: string[] = []
  for (let i = 0; i < n; i++) {
    api.setNextScenario('permission')
    ids.push((await api.createSprint({ projectId: 'users-api', skill: 'web/backend', goal: `goal ${i}`, profile: 'workspace-write', backend: 'claude' })).sprintId)
  }
  await new Promise((r) => setTimeout(r, 20)) // let the runs reach their asks
  return { api, ids }
}

describe('PermissionSheet (mobile)', () => {
  it('opens by itself on the asking sprint page and approves', async () => {
    const { api, ids } = await apiWithAsks(1)
    const spy = vi.spyOn(api, 'decidePermission')
    renderWithApp(<PermissionDock />, { api, route: `/sprints/${ids[0]}`, path: '/sprints/:sprintId' })
    const dialog = await screen.findByRole('dialog', { name: '권한 승인' })
    expect(within(dialog).getByText('npm install zod@3.25.76')).toBeInTheDocument()
    expect(within(dialog).getByTestId('countdown')).toHaveTextContent(/[12]:\d\d/)
    expect(within(dialog).queryByTestId('queue-position')).not.toBeInTheDocument()
    await userEvent.click(within(dialog).getByRole('button', { name: '승인' }))
    expect(spy).toHaveBeenCalledWith(expect.stringMatching(/^ask-/), 'allow')
    await vi.waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    api.dispose()
  })

  it('shows a pill with the queue size elsewhere and a position inside', async () => {
    const { api } = await apiWithAsks(2)
    renderWithApp(<PermissionDock />, { api, route: '/sessions', path: '/sessions' })
    const pill = await screen.findByTestId('permission-pill')
    expect(pill).toHaveTextContent('권한 승인 대기 2건')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await userEvent.click(pill)
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByTestId('queue-position')).toHaveTextContent('1 / 2')
    await userEvent.click(within(dialog).getByRole('button', { name: '거부' }))
    await vi.waitFor(() => expect(within(screen.getByRole('dialog')).queryByTestId('queue-position')).not.toBeInTheDocument())
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /나중에/ }))
    expect(screen.getByTestId('permission-pill')).toHaveTextContent('1건')
    api.dispose()
  })
})

describe('PermissionCard (desktop)', () => {
  it('floats outside session pages and answers A / D shortcuts', async () => {
    window.__desktop = true
    const { api } = await apiWithAsks(2)
    const spy = vi.spyOn(api, 'decidePermission')
    renderWithApp(
      <>
        <input aria-label="검색" />
        <PermissionDock />
      </>,
      { api, route: '/sessions', path: '/sessions' },
    )
    expect(await screen.findByTestId('permission-float')).toBeInTheDocument()
    await userEvent.click(screen.getByLabelText('검색'))
    await userEvent.keyboard('a')
    expect(spy).not.toHaveBeenCalled() // typing in a field is not a decision
    ;(document.activeElement as HTMLElement).blur()
    await userEvent.keyboard('a')
    expect(spy).toHaveBeenLastCalledWith(expect.any(String), 'allow')
    await vi.waitFor(() => expect(screen.queryByTestId('queue-position')).not.toBeInTheDocument())
    await userEvent.keyboard('d')
    expect(spy).toHaveBeenLastCalledWith(expect.any(String), 'deny')
    await vi.waitFor(() => expect(screen.queryByTestId('permission-float')).not.toBeInTheDocument())
    api.dispose()
  })
})

describe('Countdown', () => {
  const ask = (secondsAgo: number): PermissionAskView => ({
    askId: 'a',
    sprintId: 's',
    tool: 'shell',
    argsPreview: '',
    reason: '',
    ts: new Date(Date.now() - secondsAgo * 1000).toISOString(),
  })

  it('counts down from 120 s and ticks every second', () => {
    vi.useFakeTimers()
    try {
      render(<Countdown ask={ask(0)} />)
      expect(screen.getByTestId('countdown')).toHaveTextContent('2:00')
      act(() => vi.advanceTimersByTime(5000))
      expect(screen.getByTestId('countdown')).toHaveTextContent('1:55')
    } finally {
      vi.useRealTimers()
    }
  })

  it('says time is up after 120 s', () => {
    render(<Countdown ask={ask(125)} />)
    expect(screen.getByTestId('countdown')).toHaveTextContent('시간 초과')
  })
})
