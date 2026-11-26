import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MemoryRouter, Route, Routes } from 'react-router'
import { LoginScreen } from './LoginScreen'

function renderLogin(route = '/login?next=%2Fsessions') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[route]}>
        <Routes>
          <Route path="/login" element={<LoginScreen />} />
          <Route path="*" element={<p>signed in</p>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function mockFetch(login: number) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (input) => {
    const url = String(input)
    if (url.endsWith('/api/session')) {
      return new Response(JSON.stringify({ authenticated: false }), { headers: { 'content-type': 'application/json' } })
    }
    return new Response('{}', { status: login, headers: { 'content-type': 'application/json' } })
  })
}

afterEach(() => vi.restoreAllMocks())

describe('LoginScreen', () => {
  it('shows an error on a wrong password and clears the field', async () => {
    mockFetch(401)
    renderLogin()
    const input = await screen.findByLabelText('비밀번호')
    await userEvent.type(input, 'nope')
    await userEvent.click(screen.getByRole('button', { name: '로그인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('비밀번호가 맞지 않습니다.')
    expect(input).toHaveValue('')
  })

  it('shows the rate-limit message on 429', async () => {
    mockFetch(429)
    renderLogin()
    await userEvent.type(await screen.findByLabelText('비밀번호'), 'x')
    await userEvent.click(screen.getByRole('button', { name: '로그인' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('1분 뒤에')
  })

  it('goes to `next` after a successful login', async () => {
    const f = mockFetch(200)
    renderLogin()
    await userEvent.type(await screen.findByLabelText('비밀번호'), 'right')
    await userEvent.click(screen.getByRole('button', { name: '로그인' }))
    expect(await screen.findByText('signed in')).toBeInTheDocument()
    const loginCall = f.mock.calls.find(([u]) => String(u).endsWith('/api/login'))!
    expect(JSON.parse(String(loginCall[1]?.body))).toEqual({ password: 'right' })
  })
})
