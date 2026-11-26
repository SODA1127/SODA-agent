// Synthetic cmux sessions and a scripted live chat for MockApi. No real transcript content.
import type { StatusCallback } from '../ConsoleApi'
import type { CmuxEvent, CmuxSession, CmuxSessionList, CmuxStreamMessage } from '../types'

type Body =
  | { kind: 'message'; role: 'user' | 'assistant'; text: string }
  | { kind: 'tool_call'; id: string; name: string; input: string }
  | { kind: 'tool_result'; id: string; ok: boolean; text: string }

/** A step of a mock transcript: `gap` JSONL lines skipped (meta lines), `delay` ms in live playback. */
interface Line {
  body: Body
  gap?: number
  delay?: number
}

const u = (text: string, gap = 2): Line => ({ body: { kind: 'message', role: 'user', text }, gap })
const a = (text: string, delay = 1400): Line => ({ body: { kind: 'message', role: 'assistant', text }, delay })
const call = (id: string, name: string, input: string, delay = 900): Line => ({ body: { kind: 'tool_call', id, name, input }, delay })
const res = (id: string, text: string, ok = true, delay = 1100): Line => ({ body: { kind: 'tool_result', id, ok, text }, delay })

const HARNESS_TITLE = 'soda-agent 하네스 (block/buzz 참고)'

export const MOCK_CMUX_IDS = {
  live: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01',
  web: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02',
  api: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b03',
  ended: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b04',
  home: 'a41d9e02-6c2f-4d8e-8b53-1e2f3a4b5c06',
} as const

const HISTORY: Record<string, Line[]> = {
  [MOCK_CMUX_IDS.live]: [
    u('web/ 콘솔에 cmux 세션 목록 화면을 추가해줘. 모바일은 하단 탭, 데스크탑은 사이드바.'),
    a('먼저 기존 레이아웃과 탭 구성을 확인하겠습니다.'),
    call('toolu_m01', 'Read', 'web/src/components/layout/AppShell.tsx'),
    res('toolu_m01', "import { Link, Outlet } from 'react-router'\n…\nconst NAV: NavItem[] = [\n  { to: '/', label: '프로젝트' },\n  …\n]"),
    call('toolu_m02', 'Bash', 'npm test -- --run src/state'),
    res('toolu_m02', ' ✓ src/state/sprintReducer.test.ts (14)\n ✓ src/state/streamHub.test.ts (9)\n\n Test Files  2 passed (2)\n      Tests  23 passed (23)'),
    a('탭은 NAV 배열 하나에서 사이드바와 하단 탭 바가 같이 만들어집니다. 여기에 cmux 항목을 더하고, 목록 → 채팅 두 화면을 붙이겠습니다.'),
  ],
  [MOCK_CMUX_IDS.web]: [
    u('briefing-web 다크 모드에서 카드 테두리가 안 보여'),
    a('다크 테마 토큰을 보겠습니다.'),
    call('toolu_w01', 'Grep', '--border', 300),
    res('toolu_w01', 'src/index.css:41:  --border: #e2e2e6;\nsrc/index.css:72:    --border: #1c1e23;'),
    a('다크 테마의 `--border`가 표면색과 거의 같습니다. `#272a30`으로 올리면 대비가 3:1을 넘습니다.'),
    call('toolu_w02', 'Edit', 'src/index.css'),
    res('toolu_w02', 'The file src/index.css has been updated.'),
    call('toolu_w03', 'Bash', 'npm run build'),
    res('toolu_w03', 'src/components/Card.tsx(12,7): error TS2322: Type \'string\' is not assignable to type \'number\'.\n\nFound 1 error.', false),
    a('빌드가 타입 오류로 실패했습니다. Card의 `radius` prop이 문자열로 넘어갑니다. 고치고 다시 빌드하겠습니다.'),
    call('toolu_w04', 'Edit', 'src/components/Card.tsx'),
    res('toolu_w04', 'The file src/components/Card.tsx has been updated.'),
    call('toolu_w05', 'Bash', 'npm run build'),
    res('toolu_w05', 'vite v7.3.7 building for production...\n✓ 212 modules transformed.\n✓ built in 1.84s'),
    a('고쳤습니다. 다크 모드 테두리 대비를 올리고, 타입 오류도 함께 정리했습니다.'),
  ],
  [MOCK_CMUX_IDS.api]: [
    u('users-api 테스트가 가끔 실패해. 원인 찾아줘'),
    a('실패 로그를 모아 보겠습니다.'),
    call('toolu_a01', 'Bash', 'pytest tests/test_users.py -x -q --count 20'),
    res('toolu_a01', 'FAILED tests/test_users.py::test_list_users_sorted - AssertionError\n1 failed, 19 passed', false),
    a('정렬 기준이 `created_at`만이라 같은 시각에 만든 사용자의 순서가 바뀝니다. `id`를 두 번째 키로 넣겠습니다.'),
  ],
  [MOCK_CMUX_IDS.ended]: [
    u('배포 스크립트에 롤백 단계 넣어줘'),
    a('`deploy.sh`에 직전 릴리스로 되돌리는 `rollback` 하위 명령을 추가했습니다.'),
  ],
  [MOCK_CMUX_IDS.home]: [u('오늘 일정 정리해줘'), a('캘린더에서 오늘 일정 3건을 찾았습니다.')],
}

/** Played live on the `live` session after its history. */
const LIVE_SCRIPT: Line[] = [
  call('toolu_m03', 'Edit', 'web/src/components/layout/AppShell.tsx', 1600),
  res('toolu_m03', 'The file web/src/components/layout/AppShell.tsx has been updated.'),
  call('toolu_m04', 'Write', 'web/src/screens/CmuxScreen.tsx'),
  res('toolu_m04', 'File created successfully at: web/src/screens/CmuxScreen.tsx'),
  a('세션 목록과 채팅 화면을 만들었습니다. 타입 검사를 돌려 보겠습니다.'),
  call('toolu_m05', 'Bash', 'npx tsc -b'),
  res('toolu_m05', "src/screens/CmuxScreen.tsx(48,19): error TS2339: Property 'cwd' does not exist on type 'never'.", false),
  a('목록이 비었을 때 타입이 좁혀지는 문제입니다. 빈 배열 기본값에 타입을 붙이겠습니다.'),
  call('toolu_m06', 'Edit', 'web/src/screens/CmuxScreen.tsx'),
  res('toolu_m06', 'The file web/src/screens/CmuxScreen.tsx has been updated.'),
  call('toolu_m07', 'Bash', 'npx tsc -b && npm test'),
  res('toolu_m07', ' Test Files  18 passed (18)\n      Tests  131 passed (131)'),
  a('타입 검사와 테스트가 모두 통과했습니다. 다음으로 390px과 1440px에서 스크린샷을 확인하겠습니다.'),
]

interface SessionRecord {
  session: CmuxSession
  events: CmuxEvent[]
  nextSeq: number
  subs: Set<Sub>
}

interface Sub {
  cb: (m: CmuxStreamMessage) => void
  onStatus?: StatusCallback
  open: boolean
  closed: boolean
}

export interface MockCmuxOptions {
  speed: number
  latency: number
  now: () => number
  runnerOnline?: boolean
  autoStart?: boolean
}

export class MockCmux {
  private readonly records = new Map<string, SessionRecord>()
  private readonly timers = new Set<ReturnType<typeof setTimeout>>()
  private readonly opts: MockCmuxOptions
  runnerOnline: boolean
  private downUntil = 0

  constructor(opts: MockCmuxOptions) {
    this.opts = opts
    this.runnerOnline = opts.runnerOnline ?? true
    const now = opts.now()
    // [id, cwd, minutes ago, alive, status, workspace title, workspace ref]
    const seeds: [string, string, number, boolean, string | undefined, string, string][] = [
      [MOCK_CMUX_IDS.live, '/Users/me/projects/SODA-agent', 0.2, true, 'running', HARNESS_TITLE, 'workspace:3'],
      [MOCK_CMUX_IDS.web, '/Users/me/projects/briefing-web', 14, true, 'idle', '브리핑 웹 다크 모드 테두리', 'workspace:5'],
      [MOCK_CMUX_IDS.api, '/Users/me/work/users-api', 95, true, 'idle', 'users-api 정렬 테스트 가끔 실패', 'workspace:6'],
      [
        MOCK_CMUX_IDS.ended,
        '/Users/me/work/infra/deploy-scripts-with-a-rather-long-directory-name',
        60 * 26,
        false,
        undefined,
        '배포 스크립트에 롤백 단계 넣기 — 스테이징에서 먼저 확인하고 프로덕션으로 넘기는 순서까지 정리',
        'workspace:9',
      ],
      // An older session in the same workspace as `live`: same title, told apart in the list.
      [MOCK_CMUX_IDS.home, '/Users/me/projects/SODA-agent', 60 * 50, false, undefined, HARNESS_TITLE, 'workspace:3'],
    ]
    for (const [id, cwd, minsAgo, alive, status, title, workspaceRef] of seeds) {
      const rec: SessionRecord = {
        session: {
          id,
          agent: 'claude',
          title,
          workspaceRef,
          cwd,
          updated: new Date(now - minsAgo * 60_000).toISOString(),
          pidExists: alive,
          ...(status ? { status } : {}),
        },
        events: [],
        nextSeq: 1,
        subs: new Set(),
      }
      this.records.set(id, rec)
      let t = now - minsAgo * 60_000 - HISTORY[id].length * 20_000
      for (const line of HISTORY[id]) this.append(rec, line, (t += 20_000))
    }
    if (opts.autoStart ?? true) this.play(MOCK_CMUX_IDS.live, LIVE_SCRIPT)
  }

  async list(): Promise<CmuxSessionList> {
    await this.wait()
    const items = [...this.records.values()].map((r) => structuredClone(r.session))
    return {
      runnerOnline: this.runnerOnline,
      lastSeen: new Date(this.opts.now() - (this.runnerOnline ? 2_000 : 42 * 60_000)).toISOString(),
      items,
    }
  }

  subscribe(id: string, since: number, cb: (m: CmuxStreamMessage) => void, onStatus?: StatusCallback): () => void {
    const rec = this.records.get(id)
    const sub: Sub = { cb, onStatus, open: false, closed: false }
    onStatus?.('connecting')
    this.later(() => {
      if (sub.closed) return
      if (this.downUntil > this.opts.now()) {
        sub.closed = true
        onStatus?.('closed')
        return
      }
      sub.open = true
      onStatus?.('open')
      cb({ type: 'runner', online: this.runnerOnline })
      if (!rec) {
        cb({ type: 'unavailable', reason: 'unknown_session' })
        return
      }
      rec.subs.add(sub)
      const events = rec.events.filter((e) => e.seq > since)
      if (events.length) cb({ type: 'events', events: structuredClone(events) })
    }, this.opts.latency)
    return () => {
      sub.closed = true
      rec?.subs.delete(sub)
    }
  }

  /** Drops every open cmux stream for `ms`. */
  disconnect(ms: number): void {
    this.downUntil = this.opts.now() + ms
    for (const rec of this.records.values()) {
      for (const sub of rec.subs) {
        sub.closed = true
        sub.onStatus?.('closed')
      }
      rec.subs.clear()
    }
  }

  dispose(): void {
    for (const t of this.timers) clearTimeout(t)
    this.timers.clear()
  }

  private append(rec: SessionRecord, line: Line, atMs: number): CmuxEvent {
    rec.nextSeq += line.gap ?? 1
    const event = { ...line.body, seq: rec.nextSeq, sub: 0, ts: new Date(atMs).toISOString() } as CmuxEvent
    rec.nextSeq += 1
    rec.events.push(event)
    return event
  }

  private play(id: string, lines: Line[]): void {
    const rec = this.records.get(id)
    if (!rec) return
    let i = 0
    const step = () => {
      const line = lines[i++]
      if (!line) {
        rec.session.status = 'idle'
        return
      }
      const now = this.opts.now()
      const event = this.append(rec, line, now)
      rec.session.updated = new Date(now).toISOString()
      for (const sub of rec.subs) if (sub.open && !sub.closed) sub.cb({ type: 'events', events: [structuredClone(event)] })
      this.later(step, (lines[i]?.delay ?? 1000) / this.opts.speed)
    }
    this.later(step, (lines[0]?.delay ?? 1000) / this.opts.speed)
  }

  private later(fn: () => void, ms: number): void {
    const t = setTimeout(() => {
      this.timers.delete(t)
      fn()
    }, ms)
    this.timers.add(t)
  }

  private wait(): Promise<void> {
    if (this.opts.latency <= 0) return Promise.resolve()
    return new Promise((r) => this.later(r, this.opts.latency))
  }
}
