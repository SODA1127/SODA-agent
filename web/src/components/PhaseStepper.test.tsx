import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { PhaseStepper } from './PhaseStepper'

const statuses = () => screen.getAllByRole('listitem').map((li) => li.getAttribute('data-status'))

describe('PhaseStepper', () => {
  it('marks earlier phases finished and the current one active', () => {
    render(<PhaseStepper phase="generating" attempt={2} state="running" />)
    expect(statuses()).toEqual(['finished', 'finished', 'active', 'idle'])
    expect(screen.getByText('시도 2')).toBeInTheDocument()
  })

  it('marks every phase finished when done', () => {
    render(<PhaseStepper phase="evaluating" attempt={1} state="done" />)
    expect(statuses()).toEqual(['finished', 'finished', 'finished', 'finished'])
  })

  it('marks the phase where a failed run stopped', () => {
    render(<PhaseStepper phase="evaluating" attempt={3} state="failed" />)
    expect(statuses()).toEqual(['finished', 'finished', 'finished', 'stopped'])
  })
})
