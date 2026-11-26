import { useQuery } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { Navigate, useLocation } from 'react-router'
import { Wordmark } from '../components/ui'
import { authDisabled, fetchSession } from './auth'

export const sessionKey = ['session'] as const

export function useSession() {
  return useQuery({
    queryKey: sessionKey,
    queryFn: fetchSession,
    enabled: !authDisabled,
    staleTime: 5 * 60_000,
    retry: false,
  })
}

/** Redirects to /login unless the Worker says the session cookie is valid. */
export function RequireAuth({ children }: { children: ReactNode }) {
  const session = useSession()
  const location = useLocation()
  if (authDisabled) return <>{children}</>
  if (session.isPending) {
    return (
      <div className="flex min-h-dvh items-center justify-center bg-bg">
        <Wordmark className="text-faint" />
      </div>
    )
  }
  if (!session.data) {
    const next = location.pathname + location.search
    return <Navigate to={next === '/' ? '/login' : `/login?next=${encodeURIComponent(next)}`} replace />
  }
  return <>{children}</>
}
