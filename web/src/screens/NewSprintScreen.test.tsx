import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { MockApi } from '../api/mock/MockApi'
import { renderWithApp } from '../test/render'
import { clampProfile, NewSprintScreen } from './NewSprintScreen'

describe('clampProfile', () => {
  it('caps remote sprints at workspace-write', () => {
    expect(clampProfile('full')).toBe('workspace-write')
    expect(clampProfile('workspace-write')).toBe('workspace-write')
    expect(clampProfile('read-only')).toBe('read-only')
  })
})

describe('NewSprintScreen', () => {
  it('fills the project default skill and its profile', async () => {
    renderWithApp(<NewSprintScreen />, { route: '/new?project=briefing-web' })
    expect(await screen.findByDisplayValue('web/frontend (workspace-write)')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'workspace-write' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByRole('radio', { name: 'full' })).toBeDisabled()
  })

  it('auto-fills read-only for a review skill and clamps full with a note', async () => {
    renderWithApp(<NewSprintScreen />, { route: '/new' })
    const skill = await screen.findByLabelText('스킬')
    await screen.findByDisplayValue('general (workspace-write)')
    await userEvent.selectOptions(skill, 'android/code-review')
    expect(screen.getByRole('radio', { name: 'read-only' })).toHaveAttribute('aria-checked', 'true')
    await userEvent.selectOptions(skill, 'devops')
    expect(screen.getByRole('radio', { name: 'workspace-write' })).toHaveAttribute('aria-checked', 'true')
    expect(screen.getByTestId('profile-note')).toHaveTextContent('낮췄습니다')
  })

  it('creates a sprint with the chosen fields', async () => {
    const api = new MockApi({ latency: 0, autoStart: false, speed: Infinity })
    const spy = vi.spyOn(api, 'createSprint')
    renderWithApp(<NewSprintScreen />, { api, route: '/new?project=users-api', path: '/new' })
    await screen.findByDisplayValue('web/backend (workspace-write)')
    await userEvent.type(screen.getByLabelText('목표'), '페이지네이션 추가')
    await userEvent.click(screen.getByRole('radio', { name: 'read-only' }))
    await userEvent.click(screen.getByRole('radio', { name: 'Claude' }))
    await userEvent.click(screen.getByRole('button', { name: '스프린트 시작' }))
    expect(spy).toHaveBeenCalledWith({
      projectId: 'users-api',
      skill: 'web/backend',
      goal: '페이지네이션 추가',
      profile: 'read-only',
      backend: 'claude',
    })
    expect(await screen.findByTestId('elsewhere')).toBeInTheDocument() // navigated to /sprints/:id
    api.dispose()
  })
})
