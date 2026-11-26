import { useQueryClient } from '@tanstack/react-query'
import { useState, useSyncExternalStore, type ReactNode } from 'react'
import { useNavigate } from 'react-router'
import { mockSprints } from '../api'
import { useApi } from '../api/ApiContext'
import { errorText } from '../api/ConsoleApi'
import { useCmuxSessions, useStepUpState } from '../api/queries'
import { authDisabled, logout } from '../auth/auth'
import { sessionKey } from '../auth/AuthGate'
import { Button, ScreenHeader, Section } from '../components/ui'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { useNow } from '../hooks/useNow'
import { countdown } from '../lib/format'
import { useStepUp } from '../state/StepUpContext'
import { isIos, isStandalone, promptInstall, pwaStore } from '../pwa/pwa'

export function SettingsScreen() {
  const api = useApi()
  const navigate = useNavigate()
  const qc = useQueryClient()
  const dark = useMediaQuery('(prefers-color-scheme: dark)')
  const [loggingOut, setLoggingOut] = useState(false)
  const [dropped, setDropped] = useState(false)
  const mock = mockSprints(api)

  return (
    <div>
      <ScreenHeader title="설정" inner="px-2 lg:mx-auto lg:max-w-xl lg:px-8" />
      <div className="mx-auto max-w-xl space-y-6 px-4 py-5 lg:px-8">
        <Section title="화면">
          <Card>
            <Row label="테마" value={`시스템 설정을 따름 (지금: ${dark ? '다크' : '라이트'})`} />
          </Card>
        </Section>

        <Section title="홈 화면에 추가">
          <Card>
            <InstallHelp />
          </Card>
        </Section>

        <Section title="원격 제어">
          <Card>
            <RemoteControlSettings />
          </Card>
        </Section>

        <Section title="연결">
          <Card>
            <Row label="스프린트 API" value={<ModeBadge kind={api.kind} />} />
            <Row label="cmux API" value={<ModeBadge kind={api.cmuxKind} />} />
            <p className="py-3 text-[13px] text-muted" data-testid="api-mode-note">
              {api.cmuxKind === 'http'
                ? 'cmux 화면은 Mac 실행기(soda-runner)가 보내는 실제 세션을 보여 줍니다.'
                : 'cmux 화면은 목업 세션을 보여 줍니다.'}{' '}
              {api.kind === 'mock' ? '스프린트 화면은 아직 목업입니다.' : ''}
            </p>
            {mock && (
              <div className="space-y-2 pt-3">
                <p className="text-[13px] text-muted">
                  모든 이벤트 스트림을 4초 동안 끊습니다. 배너가 뜨고, 다시 연결되면 놓친 이벤트를 <code className="font-mono">since</code>로 이어 받습니다.
                </p>
                <Button
                  className="w-full"
                  onClick={() => {
                    mock.simulateDisconnect(4000)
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

function RemoteControlSettings() {
  const sessions = useCmuxSessions()
  const stepUp = useStepUpState()
  const { prompt, lock } = useStepUp()
  const now = useNow(1000)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const online = sessions.data?.runnerOnline
  const remote = sessions.data?.remote
  const exp = stepUp.data?.expiresAt ? Date.parse(stepUp.data.expiresAt) : 0
  const left = Math.max(0, (exp - now) / 1000)
  const active = !!stepUp.data?.active && left > 0

  let state: { text: string; tone: string }
  if (!sessions.data) state = { text: '확인하는 중', tone: 'text-muted' }
  else if (!online) state = { text: 'Mac 실행기 오프라인', tone: 'text-warn' }
  else if (remote?.disabled) state = { text: '꺼짐 · Mac의 remote.disabled', tone: 'text-warn' }
  else state = { text: '켜짐', tone: 'font-medium text-ok' }

  return (
    <div data-testid="remote-settings">
      <Row label="원격 제어" value={<span data-testid="remote-state" className={state.tone}>{state.text}</span>} />
      <Row
        label="2차 인증"
        value={
          <span data-testid="stepup-left" className={active ? 'font-mono font-medium text-fg tabular-nums' : undefined}>
            {stepUp.data && !stepUp.data.configured ? 'TOTP 미설정' : active ? `${countdown(left)} 남음` : '잠김'}
          </span>
        }
      />
      {remote?.roots && remote.roots.length > 0 && (
        <Row label="허용 폴더" value={<span className="font-mono text-[12.5px] wrap-anywhere">{remote.roots.join(', ')}</span>} />
      )}
      <div className="space-y-2 py-3">
        <p className="text-[13px] text-muted">
          메시지 보내기, 세션·프로젝트 만들기, 권한 승인은 인증 앱 코드를 넣은 뒤 15분 동안 열립니다. Mac에서{' '}
          <code className="font-mono">touch ~/.config/soda-console/remote.disabled</code>로 모두 끌 수 있습니다.
        </p>
        <div className="grid grid-cols-2 gap-2.5">
          <Button
            disabled={busy || !stepUp.data?.configured}
            onClick={() => {
              setError(null)
              void prompt()
            }}
          >
            {active ? '다시 인증' : '지금 인증'}
          </Button>
          <Button
            variant="secondary"
            className="text-fail"
            disabled={busy || !active}
            onClick={async () => {
              setBusy(true)
              setError(null)
              try {
                await lock()
              } catch (e) {
                setError(errorText(e))
              } finally {
                setBusy(false)
              }
            }}
          >
            지금 잠금
          </Button>
        </div>
        {error && (
          <p role="alert" className="text-sm text-fail">
            {error}
          </p>
        )}
      </div>
    </div>
  )
}

function InstallHelp() {
  const { canInstall } = useSyncExternalStore(pwaStore.subscribe, pwaStore.get, pwaStore.get)
  const standaloneQuery = useMediaQuery('(display-mode: standalone)')
  const standalone = standaloneQuery || isStandalone()
  const ios = isIos()
  return (
    <div data-testid="install-help">
      <Row
        label="상태"
        value={
          <span data-testid="install-state" className={standalone ? 'font-medium text-ok' : undefined}>
            {standalone ? '설치됨 · 앱으로 실행 중' : '브라우저에서 실행 중'}
          </span>
        }
      />
      {!standalone && (
        <div className="space-y-3 py-3 text-[13px] text-muted">
          {ios ? (
            <p>
              Safari 아래쪽 <span className="font-medium text-fg">공유</span> 버튼 →{' '}
              <span className="font-medium text-fg">홈 화면에 추가</span>를 누르세요. 홈 화면의 SODA 아이콘으로 열면 주소창 없이
              전체 화면으로 열립니다.
            </p>
          ) : canInstall ? (
            <>
              <p>이 기기에 SODA 앱으로 설치할 수 있습니다.</p>
              <Button variant="primary" className="w-full" data-testid="install-button" onClick={() => void promptInstall()}>
                앱 설치
              </Button>
            </>
          ) : (
            <p>
              Android Chrome: 메뉴(⋮) → <span className="font-medium text-fg">앱 설치</span> 또는{' '}
              <span className="font-medium text-fg">홈 화면에 추가</span>. iPhone: Safari 공유 버튼 → 홈 화면에 추가.
            </p>
          )}
        </div>
      )}
    </div>
  )
}

function ModeBadge({ kind }: { kind: 'mock' | 'http' }) {
  return (
    <span
      data-testid={`mode-${kind}`}
      className={
        kind === 'http'
          ? 'inline-flex h-6 items-center rounded-md bg-ok-soft px-2 font-mono text-xs font-medium text-ok'
          : 'inline-flex h-6 items-center rounded-md bg-surface-2 px-2 font-mono text-xs font-medium text-muted'
      }
    >
      {kind === 'http' ? 'http · 실제' : 'mock · 목업'}
    </span>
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
