import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { BrowserRouter, Route, Routes } from 'react-router'
import { ApiContext } from './api/ApiContext'
import type { ConsoleApi } from './api/ConsoleApi'
import { qk } from './api/queries'
import { RequireAuth } from './auth/AuthGate'
import { AppShell } from './components/layout/AppShell'
import { PermissionProvider } from './components/permission/PermissionContext'
import { CmuxScreen } from './screens/CmuxScreen'
import { NewCmuxSessionScreen } from './screens/NewCmuxSessionScreen'
import { NewProjectScreen } from './screens/NewProjectScreen'
import { LoginScreen } from './screens/LoginScreen'
import { NewSprintScreen } from './screens/NewSprintScreen'
import { NotFoundScreen } from './screens/NotFoundScreen'
import { ProjectsScreen } from './screens/ProjectsScreen'
import { ResultScreen } from './screens/ResultScreen'
import { SessionScreen } from './screens/SessionScreen'
import { SessionsScreen } from './screens/SessionsScreen'
import { SettingsScreen } from './screens/SettingsScreen'
import { HubContext } from './state/HubContext'
import { StepUpProvider } from './state/StepUpContext'
import { StreamHub } from './state/streamHub'
import { useKeyboardViewport } from './hooks/useKeyboardViewport'

export function createQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: { staleTime: 5_000, retry: 1, refetchOnWindowFocus: false },
    },
  })
}

/** API, stream hub and query cache. The hub invalidates queries when a sprint changes phase or ends. */
export function Providers({ api, queryClient, children }: { api: ConsoleApi; queryClient: QueryClient; children: ReactNode }) {
  const [hub] = useState(
    () =>
      new StreamHub(api, {
        onEvent: (e) => {
          if (e.type !== 'phase' && e.type !== 'done') return
          void queryClient.invalidateQueries({ queryKey: qk.sprint(e.sprintId) })
          void queryClient.invalidateQueries({ queryKey: ['sprints'] })
          void queryClient.invalidateQueries({ queryKey: qk.projects })
          if (e.type === 'done') void queryClient.invalidateQueries({ queryKey: qk.diff(e.sprintId) })
        },
      }),
  )
  useKeyboardViewport()
  return (
    <QueryClientProvider client={queryClient}>
      <ApiContext.Provider value={api}>
        <HubContext.Provider value={hub}>{children}</HubContext.Provider>
      </ApiContext.Provider>
    </QueryClientProvider>
  )
}

export function AppRoutes() {
  return (
    <Routes>
      <Route path="/login" element={<LoginScreen />} />
      <Route
        element={
          <RequireAuth>
            <StepUpProvider>
              <PermissionProvider>
                <AppShell />
              </PermissionProvider>
            </StepUpProvider>
          </RequireAuth>
        }
      >
        <Route index element={<ProjectsScreen />} />
        <Route path="projects/new" element={<NewProjectScreen />} />
        <Route path="projects/:projectId" element={<ProjectsScreen />} />
        <Route path="new" element={<NewSprintScreen />} />
        <Route path="sessions" element={<SessionsScreen />} />
        <Route path="cmux" element={<CmuxScreen />} />
        <Route path="cmux/new" element={<NewCmuxSessionScreen />} />
        <Route path="cmux/w/:workspaceId" element={<CmuxScreen />} />
        <Route path="cmux/:sessionId" element={<CmuxScreen />} />
        <Route path="cmux/:sessionId/agent/:agentId" element={<CmuxScreen />} />
        <Route path="settings" element={<SettingsScreen />} />
        <Route path="sprints/:sprintId" element={<SessionScreen />} />
        <Route path="sprints/:sprintId/result" element={<ResultScreen />} />
        <Route path="*" element={<NotFoundScreen />} />
      </Route>
    </Routes>
  )
}

export function App({ api, queryClient }: { api: ConsoleApi; queryClient: QueryClient }) {
  return (
    <Providers api={api} queryClient={queryClient}>
      <BrowserRouter>
        <AppRoutes />
      </BrowserRouter>
    </Providers>
  )
}
