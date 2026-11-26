import { render } from '@testing-library/react'
import type { ReactElement } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { MockApi } from '../api/mock/MockApi'
import { createQueryClient, Providers } from '../App'
import { PermissionProvider } from '../components/permission/PermissionContext'

export function renderWithApp(
  ui: ReactElement,
  { api = new MockApi({ latency: 0, autoStart: false }), route = '/', path = '*' }: { api?: MockApi; route?: string; path?: string } = {},
) {
  const queryClient = createQueryClient()
  queryClient.setDefaultOptions({ queries: { retry: false, staleTime: 0 } })
  const utils = render(
    <Providers api={api} queryClient={queryClient}>
      <MemoryRouter initialEntries={[route]}>
        <PermissionProvider pollMs={1000}>
          <Routes>
            <Route path={path} element={ui} />
            <Route path="*" element={<div data-testid="elsewhere" />} />
          </Routes>
        </PermissionProvider>
      </MemoryRouter>
    </Providers>,
  )
  return { ...utils, api, queryClient }
}
