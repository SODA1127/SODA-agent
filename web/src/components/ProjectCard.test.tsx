import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import type { Project } from '../api/types'
import { ProjectCard } from './ProjectCard'

const project: Project = {
  id: 'p',
  name: 'users-api',
  repoPath: '~/dev/users-api',
  lastSprint: {
    id: 'sp-1',
    projectId: 'p',
    goal: '스키마 검증',
    skill: 'web/backend',
    state: 'running',
    attempts: 1,
    branch: 'soda/sp-1',
    startedAt: new Date().toISOString(),
  },
}

describe('ProjectCard', () => {
  it('shows name, path, state, branch and a pulse while running', () => {
    const { container } = render(
      <MemoryRouter>
        <ProjectCard project={project} to="/projects/p" />
      </MemoryRouter>,
    )
    expect(screen.getByRole('heading', { name: 'users-api' })).toBeInTheDocument()
    expect(screen.getByText('~/dev/users-api')).toBeInTheDocument()
    expect(screen.getByText('soda/sp-1')).toBeInTheDocument()
    expect(screen.getByText('실행 중')).toBeInTheDocument()
    expect(container.querySelectorAll('.animate-soda-pulse').length).toBeGreaterThan(0)
  })

  it('has no pulse and says so when there is no sprint', () => {
    const { container } = render(
      <MemoryRouter>
        <ProjectCard project={{ ...project, lastSprint: undefined }} to="/projects/p" />
      </MemoryRouter>,
    )
    expect(screen.getByText('스프린트 없음')).toBeInTheDocument()
    expect(container.querySelector('.animate-soda-pulse')).toBeNull()
  })
})
