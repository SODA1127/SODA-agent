import { useEffect, useLayoutEffect, useRef, useSyncExternalStore, type ComponentType } from 'react'
import { Link, Outlet, useLocation, useMatch } from 'react-router'
import { useApi } from '../../api/ApiContext'
import { useOnline } from '../../hooks/useOnline'
import { cx } from '../../lib/format'
import { applyUpdate, pwaStore } from '../../pwa/pwa'
import { useDisconnected, useHub } from '../../state/HubContext'
import { ActivityIcon, FolderIcon, OfflineIcon, PlusIcon, SettingsIcon, TerminalIcon } from '../icons'
import { PermissionDock } from '../permission/PermissionSheet'
import { usePermissions } from '../permission/PermissionContext'
import { Wordmark } from '../ui'

interface NavItem {
  to: string
  label: string
  icon: ComponentType<{ size?: number; className?: string }>
  badge?: boolean
}

const NAV: NavItem[] = [
  { to: '/', label: '프로젝트', icon: FolderIcon },
  { to: '/new', label: '새 스프린트', icon: PlusIcon },
  { to: '/sessions', label: '세션', icon: ActivityIcon, badge: true },
  { to: '/cmux', label: 'cmux', icon: TerminalIcon },
  { to: '/settings', label: '설정', icon: SettingsIcon },
]

function isActivePath(to: string, pathname: string): boolean {
  if (to === '/') return pathname === '/' || pathname.startsWith('/projects')
  if (to === '/sessions') return pathname.startsWith('/sessions') || pathname.startsWith('/sprints')
  if (to === '/cmux') return pathname === '/cmux' || pathname.startsWith('/cmux/')
  return pathname.startsWith(to)
}

export function AppShell() {
  const liveSession = useMatch('/sprints/:sprintId')
  const cmuxMatch = useMatch('/cmux/:sessionId')
  const subagentChat = useMatch('/cmux/:sessionId/agent/:agentId')
  const cmuxChat = (!!cmuxMatch && cmuxMatch.params.sessionId !== 'new') || !!subagentChat
  // Full-height screens with their own footer: no tab bar on mobile.
  const fullScreen = !!liveSession || cmuxChat
  return (
    <div className="min-h-dvh bg-bg text-fg lg:flex">
      <Sidebar />
      <div className="min-w-0 flex-1">
        <TopBanners />
        <main data-tabpad className={cx('min-w-0', !fullScreen && 'pb-[calc(64px+env(safe-area-inset-bottom))] lg:pb-0')}>
          <Outlet />
        </main>
      </div>
      {!fullScreen && <TabBar />}
      <PermissionDock />
    </div>
  )
}

function PendingBadge({ className }: { className?: string }) {
  const { queue } = usePermissions()
  if (queue.length === 0) return null
  return (
    <span
      data-testid="pending-badge"
      aria-label={`승인 대기 ${queue.length}건`}
      className={cx(
        'inline-flex h-[18px] min-w-[18px] items-center justify-center rounded-full bg-accent px-1 font-mono text-[11px] font-semibold text-accent-fg',
        className,
      )}
    >
      {queue.length}
    </span>
  )
}

function Sidebar() {
  const api = useApi()
  const { pathname } = useLocation()
  return (
    <aside className="sticky top-0 hidden h-dvh w-56 shrink-0 flex-col border-r border-border bg-surface lg:flex">
      <div className="flex h-14 items-center px-5">
        <Wordmark />
      </div>
      <nav aria-label="주 메뉴" className="flex-1 space-y-0.5 px-2 py-2">
        {NAV.map((item) => (
          <Link
            key={item.to}
            to={item.to}
            aria-current={isActivePath(item.to, pathname) ? 'page' : undefined}
            className={cx(
              'flex min-h-10 items-center gap-3 rounded-lg px-3 text-[14px]',
              isActivePath(item.to, pathname)
                ? 'bg-surface-2 font-medium text-fg'
                : 'text-muted hover:bg-surface-2 hover:text-fg',
            )}
          >
            <item.icon size={18} />
            <span className="flex-1">{item.label}</span>
            {item.badge && <PendingBadge />}
          </Link>
        ))}
      </nav>
      <div className="space-y-1 border-t border-border px-5 py-4 text-xs text-faint">
        <ConnectionLine />
        <p className="font-mono">
          api: {api.kind} · cmux: {api.cmuxKind}
        </p>
      </div>
    </aside>
  )
}

function ConnectionLine() {
  const disconnected = useDisconnected()
  const online = useOnline()
  const ok = online && !disconnected
  return (
    <p className="flex items-center gap-2">
      <span className={cx('h-1.5 w-1.5 rounded-full', ok ? 'bg-ok' : 'bg-fail')} />
      {ok ? '연결됨' : '연결 끊김'}
    </p>
  )
}

function TabBar() {
  const { pathname } = useLocation()
  return (
    <nav
      aria-label="주 메뉴"
      data-tabbar
      data-testid="tab-bar"
      className="pb-safe fixed inset-x-0 bottom-0 z-30 border-t border-border bg-surface/95 backdrop-blur lg:hidden"
    >
      <ul className="grid grid-cols-5">
        {NAV.map((item) => (
          <li key={item.to}>
            <Link
              to={item.to}
              aria-current={isActivePath(item.to, pathname) ? 'page' : undefined}
              className={cx(
                'relative flex h-16 flex-col items-center justify-center gap-1 text-[11px]',
                isActivePath(item.to, pathname) ? 'font-medium text-accent' : 'text-muted',
              )}
            >
              <span className="relative">
                <item.icon size={22} />
                {item.badge && <PendingBadge className="absolute -top-1.5 -right-3" />}
              </span>
              {item.label}
            </Link>
          </li>
        ))}
      </ul>
    </nav>
  )
}

function TopBanners() {
  const hub = useHub()
  const disconnected = useDisconnected()
  const online = useOnline()
  const { updateReady } = useSyncExternalStore(pwaStore.subscribe, pwaStore.get, pwaStore.get)
  const ref = useRef<HTMLDivElement>(null)
  const offline = !online || disconnected
  const visible = offline || updateReady

  // Sticky screen headers sit below the banners while they show.
  useLayoutEffect(() => {
    const root = document.documentElement
    const h = visible ? (ref.current?.offsetHeight ?? 44) : 0
    root.style.setProperty('--banner-h', `${h}px`)
    return () => root.style.setProperty('--banner-h', '0px')
  }, [visible, offline, updateReady])

  useEffect(() => {
    const onOnline = () => hub.reconnectNow()
    window.addEventListener('online', onOnline)
    return () => window.removeEventListener('online', onOnline)
  }, [hub])

  if (!visible) return null
  return (
    <div ref={ref} className="pt-safe sticky top-0 z-40 bg-bg">
      {updateReady && (
        <div
          role="status"
          data-testid="update-banner"
          className="flex min-h-11 items-center gap-2.5 border-b border-accent/30 bg-accent-soft px-4 text-sm text-accent lg:px-6"
        >
          <span className="min-w-0 flex-1">새 버전이 준비됐습니다.</span>
          <button
            type="button"
            onClick={applyUpdate}
            className="min-h-11 shrink-0 rounded-md px-2 font-semibold underline underline-offset-2"
          >
            업데이트
          </button>
        </div>
      )}
      {offline && (
        <div
          role="status"
          data-testid="disconnect-banner"
          className="flex min-h-11 items-center gap-2.5 border-b border-fail/30 bg-fail-soft px-4 text-sm text-fail backdrop-blur lg:px-6"
        >
          <OfflineIcon size={18} className="shrink-0" />
          <span className="min-w-0 flex-1">
            {online ? '서버 연결이 끊겼습니다. 다시 연결하는 중…' : '오프라인입니다. 네트워크가 돌아오면 다시 연결합니다.'}
          </span>
          {online && (
            <button
              type="button"
              onClick={() => hub.reconnectNow()}
              className="min-h-11 shrink-0 rounded-md px-2 font-medium underline underline-offset-2"
            >
              지금 재시도
            </button>
          )}
        </div>
      )}
    </div>
  )
}
