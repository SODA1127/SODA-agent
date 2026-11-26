import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { ToolCallView } from '../state/sprintReducer'
import { ToolCallCard } from './ToolCallCard'

const base: ToolCallView = { callId: 'c1', tool: 'shell', argsPreview: 'npm test', status: 'completed', output: '1 passed', seq: 1 }

describe('ToolCallCard', () => {
  it('starts collapsed and toggles its output', async () => {
    render(<ToolCallCard call={base} />)
    const toggle = screen.getByRole('button', { name: /shell/ })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('1 passed')).not.toBeInTheDocument()
    await userEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText('1 passed')).toBeInTheDocument()
    await userEvent.click(toggle)
    expect(screen.queryByText('1 passed')).not.toBeInTheDocument()
  })

  it('opens by itself when the call fails', () => {
    const { rerender } = render(<ToolCallCard call={{ ...base, status: 'in_progress', output: undefined }} />)
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false')
    rerender(<ToolCallCard call={{ ...base, status: 'failed', output: 'E   ValueError' }} />)
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByText(/ValueError/)).toBeInTheDocument()
  })

  it('shows a placeholder while running', async () => {
    render(<ToolCallCard call={{ ...base, status: 'in_progress', output: undefined }} />)
    await userEvent.click(screen.getByRole('button'))
    expect(screen.getByText('실행 중…')).toBeInTheDocument()
  })
})
