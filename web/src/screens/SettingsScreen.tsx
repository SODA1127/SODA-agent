import { useQueryClient } from '@tanstack/react-query'
import { useState, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import { isMockApi } from '../api'
import { useApi } from '../api/ApiContext'
import { authDisabled, logout } from '../auth/auth'
import { sessionKey } from '../auth/AuthGate'
import { Button, ScreenHeader, Section } from '../components/ui'
import { useMediaQuery } from '../hooks/useMediaQuery'

export function SettingsScreen() {
  const api = useApi()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const dark = useMediaQuery('(prefers-color-scheme: dark)')
  const [loggingOut, setLoggingOut] = useState(false)
  const [dropped, setDropped] = useState(false)

  return (
    <div>
      <ScreenHeader title="설정" inner="px-2 lg:mx-auto lg:max-w-xl lg:px-8" />
      <div className="mx-auto max-w-xl space-y-6 px-4 py-5 lg:px-8">
        <Section title="화면">
          <Card>
            <Row label="테마" value={`시스템 설정을 따름 (지금: ${dark ? '다크' : '라이트'})`} />
          </Card>
        </Section>

        <Section title="연결">
          <Card>
            <Row label="API" value={<span className="font-mono">{api.kind}</span>} />
            {isMockApi(api) && (
              <div className="space-y-2 pt-3">
                <p className="text-[13px] text-muted">
                  모든 이벤트 스트림을 4초 동안 끊습니다. 배너가 뜨고, 다시 연결되면 놓친 이벤트를 <code className="font-mono">since</code>로 이어 받습니다.
                </p>
                <Button
                  className="w-full"
                  onClick={() => {
                    api.simulateDisconnect(4000)
                    setDropped(true)
                    setTimeout(() => setDropped(false), 4000)
                  }}
                  disabled={dropped}
                  data-testid="simulate-disconnect"
                >
                  {dropped ? '끊긴 상태…' : '연결 끊김 시뮬레이션'}
                </Button>
              </div>
            )}
          </Card>
        </Section>

        <Section title="계정">
          <Card>
            {authDisabled ? (
              <p className="py-3 text-[13px] text-muted">
                로그인이 꺼진 빌드입니다 (<code className="font-mono">VITE_AUTH=off</code>). 배포 빌드에서는 켜집니다.
              </p>
            ) : (
              <Button
                variant="secondary"
                className="w-full text-fail"
                disabled={loggingOut}
                onClick={async () => {
                  setLoggingOut(true)
                  await logout().catch(() => undefined)
                  qc.setQueryData(sessionKey, false)
                  navigate('/login', { replace: true })
                }}
              >
                로그아웃
              </Button>
            )}
          </Card>
        </Section>

        <p className="text-center font-mono text-xs text-faint">soda-console 0.1.0</p>
      </div>
    </div>
  )
}

function Card({ children }: { children: ReactNode }) {
  return <div className="divide-y divide-border rounded-xl border border-border bg-surface px-4 py-1">{children}</div>
}

function Row({ label, value }: { label: string; value: ReactNode }) {
  return (
    <div className="flex min-h-12 items-center justify-between gap-4 py-2 text-sm">
      <span className="font-medium">{label}</span>
      <span className="min-w-0 text-right text-muted">{value}</span>
    </div>
  )
}
