import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import type { DiffFile } from '../api/types'
import { DiffViewer, parsePatch } from './DiffViewer'

const files: DiffFile[] = [
  { path: 'src/a.ts', status: 'modified', additions: 1, deletions: 1, patch: '@@ -10,2 +10,2 @@\n-old\n+new\n same' },
  { path: 'src/lib/b.ts', status: 'added', additions: 1, deletions: 0, patch: '@@ -0,0 +1,1 @@\n+export const b = 1' },
]

describe('parsePatch', () => {
  it('numbers old and new lines from the hunk header', () => {
    const lines = parsePatch(files[0].patch)
    expect(lines[0]).toMatchObject({ kind: 'hunk' })
    expect(lines[1]).toMatchObject({ kind: 'del', text: 'old', oldNo: 10 })
    expect(lines[2]).toMatchObject({ kind: 'add', text: 'new', newNo: 10 })
    expect(lines[3]).toMatchObject({ kind: 'ctx', text: 'same', oldNo: 11, newNo: 11 })
  })
})

describe('DiffViewer', () => {
  it('mobile: one collapsible block per file, first open', async () => {
    render(<DiffViewer files={files} forceLayout="mobile" />)
    const blocks = screen.getAllByTestId('diff-file')
    expect(blocks).toHaveLength(2)
    expect(within(blocks[0]).getByRole('button')).toHaveAttribute('aria-expanded', 'true')
    expect(within(blocks[1]).getByRole('button')).toHaveAttribute('aria-expanded', 'false')
    await userEvent.click(within(blocks[1]).getByRole('button'))
    expect(within(blocks[1]).getByText('export const b = 1')).toBeInTheDocument()
  })

  it('desktop: file tree selects the shown patch', async () => {
    render(<DiffViewer files={files} forceLayout="desktop" />)
    expect(screen.getByText('old')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: /b\.ts/ }))
    expect(screen.queryByText('old')).not.toBeInTheDocument()
    expect(screen.getByText('export const b = 1')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /b\.ts/ })).toHaveAttribute('aria-current', 'true')
  })

  it('shows an empty state without files', () => {
    render(<DiffViewer files={[]} forceLayout="mobile" />)
    expect(screen.getByText('변경 사항이 없습니다')).toBeInTheDocument()
  })
})
