import { useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router'
import { authDisabled, login, type LoginResult } from '../auth/auth'
import { sessionKey, useSession } from '../auth/AuthGate'
import { Button, Wordmark } from '../components/ui'

const MESSAGES: Record<Exclude<LoginResult, 'ok'>, string> = {
  invalid: '비밀번호가 맞지 않습니다.',
  rate_limited: '시도가 너무 많습니다. 1분 뒤에 다시 시도하세요.',
  error: '서버에 연결하지 못했습니다.',
}

/** Only allow same-site paths as the post-login target. */
function safeNext(next: string | null): string {
  return next && next.startsWith('/') && !next.startsWith('//') ? next : '/'
}

export function LoginScreen() {
  const [params] = useSearchParams()
  const next = safeNext(params.get('next'))
  const navigate = useNavigate()
  const qc = useQueryClient()
  const session = useSession()
  const [password, setPassword] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)

  if (authDisabled || session.data === true) return <Navigate to={next} replace />

  async function onSubmit(e: FormEvent) {
    e.preventDefault()
    if (!password || pending) return
    setPending(true)
    setError(null)
    const result = await login(password)
    setPending(false)
    if (result === 'ok') {
      qc.setQueryData(sessionKey, true)
      navigate(next, { replace: true })
      return
    }
    setError(MESSAGES[result])
    setPassword('')
  }

  return (
    <div className="pt-safe pb-safe flex min-h-dvh flex-col items-center justify-center bg-bg px-4">
      <form onSubmit={onSubmit} className="w-full max-w-[360px] space-y-6" aria-labelledby="login-title">
        <div className="space-y-2 text-center">
          <Wordmark className="text-xl" />
          <h1 id="login-title" className="text-sm text-muted">
            콘솔에 로그인
          </h1>
        </div>
        <div className="space-y-4 rounded-xl border border-border bg-surface p-5">
          <label className="block space-y-1.5">
            <span className="text-sm font-medium">비밀번호</span>
            <input
              type="password"
              name="password"
              autoComplete="current-password"
              autoFocus
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              aria-invalid={!!error}
              aria-describedby={error ? 'login-error' : undefined}
              className="block h-12 w-full rounded-lg border border-border-strong bg-bg px-3 font-mono text-base outline-none focus:border-accent focus:ring-2 focus:ring-accent/25"
            />
          </label>
          {error && (
            <p id="login-error" role="alert" className="text-sm text-fail">
              {error}
            </p>
          )}
          <Button type="submit" variant="primary" className="w-full" disabled={pending || !password}>
            {pending ? '확인 중…' : '로그인'}
          </Button>
        </div>
        <p className="text-center text-xs text-faint">단일 사용자 콘솔 · 세션 30일 유지</p>
      </form>
    </div>
  )
}
