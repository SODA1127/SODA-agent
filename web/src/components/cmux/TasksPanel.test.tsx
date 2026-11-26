import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { MockApi } from '../../api/mock/MockApi'
import { MOCK_CMUX_IDS } from '../../api/mock/cmux'
import type { CmuxTask } from '../../api/types'
import { CmuxScreen } from '../../screens/CmuxScreen'
import { renderWithApp } from '../../test/render'
import { elapsed, TasksPanel, visibleTasks } from './TasksPanel'

const NOW = Date.parse('2026-11-26T09:10:00Z')
const iso = (secondsAgo: number) => new Date(NOW - secondsAgo * 1000).toISOString()
const running = (id: string, description: string, ago: number, extra: Partial<CmuxTask> = {}): CmuxTask => ({
  id,
  kind: 'agent',
  description,
  startedAt: iso(ago),
  status: 'running',
  ...extra,
})

describe('visibleTasks and elapsed', () => {
  it('keeps running tasks and the last 30 s of finished ones; drops stale ones', () => {
    const items: CmuxTask[] = [
      running('a', 'A', 60),
      running('stale', 'old', 7 * 3600),
      { ...running('b', 'B', 120), status: 'completed', endedAt: iso(10) },
      { ...running('c', 'C', 120), status: 'failed', endedAt: iso(2) },
      { ...running('d', 'D', 300), status: 'completed', endedAt: iso(45) },
    ]
    const v = visibleTasks(items, NOW)
    expect(v.running.map((t) => t.id)).toEqual(['a'])
    expect(v.recent.map((t) => t.id)).toEqual(['c', 'b']) // newest first
  })

  it('formats elapsed time', () => {
    expect(elapsed(iso(7), NOW)).toBe('0:07')
    expect(elapsed(iso(12 * 60 + 45), NOW)).toBe('12:45')
    expect(elapsed(iso(3723), NOW)).toBe('1:02:03')
    expect(elapsed(iso(-5), NOW)).toBe('0:00') // Mac clock slightly ahead
  })
})

describe('TasksPanel', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    vi.setSystemTime(NOW)
  })
  afterEach(() => {
    vi.useRealTimers()
    window.__desktop = false
  })

  const items: CmuxTask[] = [
    running('a', 'Review cmux list screen', 252, { subagentType: 'code-reviewer' }),
    running('b', 'npm run dev', 581, { kind: 'bash' }),
    { ...running('c', 'Explore tabs', 180, { subagentType: 'Explore' }), status: 'completed', endedAt: iso(8) },
    { ...running('d', 'tsc --watch', 400, { kind: 'bash' }), status: 'failed', endedAt: iso(3) },
  ]

  it('is hidden with no tasks or only old finished ones', () => {
    const { container, rerender } = render(<TasksPanel />)
    expect(container).toBeEmptyDOMElement()
    rerender(<TasksPanel tasks={[{ ...items[2], endedAt: iso(31) }]} />)
    expect(container).toBeEmptyDOMElement()
  })

  it('mobile: one line with the count and the first task, opens on tap', () => {
    render(<TasksPanel tasks={items} />)
    const toggle = screen.getByTestId('tasks-toggle')
    expect(toggle).toHaveTextContent('백그라운드 작업 2개 실행 중')
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByTestId('tasks-peek')).toHaveTextContent('Review cmux list screen')
    expect(screen.queryByTestId('tasks-list')).toBeNull()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const rows = screen.getAllByTestId('task-row')
    expect(rows.map((r) => r.dataset.status)).toEqual(['running', 'running', 'failed', 'completed'])
    expect(within(rows[0]).getByText('code-reviewer')).toBeInTheDocument()
    expect(within(rows[1]).getByText('셸')).toBeInTheDocument() // kind chip when there is no subagent type
    expect(within(rows[2]).getByText('실패')).toBeInTheDocument()
    expect(within(rows[3]).getByText('완료')).toBeInTheDocument()
    expect(within(rows[3]).getByTestId('task-elapsed')).toHaveTextContent('2:52') // start → end
    fireEvent.click(toggle)
    expect(screen.queryByTestId('tasks-list')).toBeNull()
  })

  it('desktop: always open; elapsed ticks live and finished rows leave after 30 s', () => {
    window.__desktop = true
    render(<TasksPanel tasks={items} />)
    expect(screen.queryByTestId('tasks-toggle')).toBeNull()
    const first = () => within(screen.getAllByTestId('task-row')[0]).getByTestId('task-elapsed')
    expect(first()).toHaveTextContent('4:12')
    act(() => void vi.advanceTimersByTime(3000))
    expect(first()).toHaveTextContent('4:15')
    act(() => void vi.advanceTimersByTime(30_000))
    expect(screen.getAllByTestId('task-row').map((r) => r.dataset.status)).toEqual(['running', 'running'])
  })

  it('says when everything finished, then hides', () => {
    window.__desktop = true
    render(<TasksPanel tasks={[items[2]]} />)
    expect(screen.getByTestId('tasks-panel')).toHaveTextContent('백그라운드 작업 모두 끝남')
    act(() => void vi.advanceTimersByTime(25_000))
    expect(screen.queryByTestId('tasks-panel')).toBeNull()
  })
})

describe('TasksPanel in the cmux chat (MockApi)', () => {
  let api: MockApi
  afterEach(() => api?.dispose())

  it('shows the mock live session tasks above the composer, and none on a quiet session', async () => {
    api = new MockApi({ latency: 0, autoStart: false })
    const { unmount } = renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.live}`, path: '/cmux/:sessionId' })
    const panel = await screen.findByTestId('tasks-panel')
    expect(panel).toHaveTextContent('백그라운드 작업 3개 실행 중')
    expect(panel.nextElementSibling).toHaveAttribute('data-testid', 'composer')
    unmount()
    renderWithApp(<CmuxScreen />, { api, route: `/cmux/${MOCK_CMUX_IDS.web}`, path: '/cmux/:sessionId' })
    await screen.findAllByTestId('bubble-assistant')
    expect(screen.queryByTestId('tasks-panel')).toBeNull()
  })
})
