// Synthetic cmux sessions, git projects and remote control for MockApi. No real transcript content.
import { ApiError, type StatusCallback } from '../ConsoleApi'
import { MOCK_FILE_PATHS, MOCK_FILE_REFS, MOCK_MEDIA_PATHS, MOCK_MEDIA_REFS, mockDownload, mockFetchMedia } from './media'
import {
  MAX_MESSAGE_BYTES,
  PERMISSION_TIMEOUT_MS,
  PROJECT_NAME_RE,
  type CmuxAsk,
  type CmuxEvent,
  type CmuxLiveMessage,
  type CmuxMediaBlob,
  type FetchMediaOptions,
  type CmuxSession,
  type CmuxSessionList,
  type CmuxWorkspace,
  type CmuxWorkspaceList,
  type CmuxStreamMessage,
  type CmuxTask,
  type CreateCmuxSessionInput,
  type CreatedCmuxSession,
  type CreatedProject,
  type CreateProjectInput,
  type Decision,
  type RepoProject,
  type RepoProjectList,
  type SentCmuxMessage,
  type SentCmuxSlash,
  type CmuxScreen,
  type StepUpState,
  MAX_SLASH_BYTES,
  SESSION_KEYS,
  type AttachmentBegin,
  type AttachmentStored,
  ATTACH_IMAGE_MAX_BYTES,
  ATTACH_MIMES,
  ATTACH_VIDEO_MAX_BYTES,
  CONSOLE_SENDER,
} from '../types'
import { MOCK_CATALOG, MOCK_PANEL_TABS, mockPromptScreen, mockSlashReply, mockStatusScreen } from './slash'

type Body =
  | { kind: 'message'; role: 'user' | 'assistant'; text: string; via?: 'cmux'; from?: string; messageId?: string }
  | { kind: 'tool_call'; id: string; name: string; input: string }
  | { kind: 'tool_result'; id: string; ok: boolean; text: string; agentId?: string }
  | { kind: 'media'; ref: string; mime: string; source: 'inline' | 'file'; role: 'user' | 'assistant'; name?: string; toolId?: string }
  | { kind: 'file'; ref: string; name: string; ext: string; toolId?: string }
  | { kind: 'tasks'; items: CmuxTask[] }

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
/** A `cmux agent message` from another agent or the console, as the runner maps it. */
const cm = (text: string, from: string, messageId: string): Line => ({
  body: { kind: 'message', role: 'user', text, via: 'cmux', from, messageId },
  gap: 3,
})

/** A media event the way the runner maps it (a path's base name as caption). */
const md = (ref: string, mime: string, path: string | null, toolId?: string, role: 'user' | 'assistant' = 'assistant', delay = 600): Line => ({
  body: {
    kind: 'media',
    ref,
    mime,
    source: path ? 'file' : 'inline',
    role,
    ...(path ? { name: path.split('/').pop() } : {}),
    ...(toolId ? { toolId } : {}),
  },
  delay,
})

/** A file chip (download) the way the runner maps a referenced path. */
const fl = (ref: string, path: string, toolId?: string, delay = 500): Line => {
  const name = path.split('/').pop() ?? path
  const m = /\.([A-Za-z0-9]*[A-Za-z][A-Za-z0-9]*)$/.exec(name)
  return { body: { kind: 'file', ref, name, ext: m ? m[1].toLowerCase() : '', ...(toolId ? { toolId } : {}) }, delay }
}

const HARNESS_TITLE = 'soda-agent 하네스 (block/buzz 참고)'

export const MOCK_CMUX_IDS = {
  live: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b01',
  web: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b02',
  api: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b03',
  ended: '7f3c2a10-5b1e-4c7d-9a42-0d1e2f3a4b04',
  home: 'a41d9e02-6c2f-4d8e-8b53-1e2f3a4b5c06',
  /** Seeded with `trust: true`: a console-created session waiting for folder trust. */
  trust: 'c8a1f3e4-2b7d-4e6a-9c10-5d4e3f2a1b07',
} as const

/** Subagents of the live session (their transcripts open as view-only sub-sessions). */
export const MOCK_AGENT_IDS = { review: 'a1c0de0000000c01', shots: 'a1c0de0000000d01', explore: 'a1c0de0000000e01' } as const

/** Synthetic subagent transcripts, as the runner maps `subagents/agent-<id>.jsonl`. */
const AGENT_HISTORY: Record<string, Line[]> = {
  [MOCK_AGENT_IDS.review]: [
    u('web/src/components/cmux 아래 목록 화면 변경을 리뷰해 줘. 모바일 터치 영역과 다크 모드를 봐 줘.', 0),
    a('변경된 파일부터 보겠습니다.'),
    call('toolu_r01', 'Bash', 'git diff --stat HEAD~1'),
    res('toolu_r01', ' web/src/components/cmux/CmuxSessionList.tsx | 42 ++++++---\n web/src/screens/CmuxScreen.tsx | 18 ++--\n 2 files changed, 41 insertions(+), 19 deletions(-)'),
    call('toolu_r02', 'Read', 'web/src/components/cmux/CmuxSessionList.tsx'),
    res('toolu_r02', "export function CmuxSessionList({ sessions, selectedId }: Props) {\n  …\n}"),
    a('목록 행의 높이가 40px라 모바일 기준 44px에 못 미칩니다. `min-h-11`로 올리는 것을 권합니다. 다크 모드 대비는 괜찮습니다.'),
  ],
  [MOCK_AGENT_IDS.shots]: [
    u('390px과 1440px에서 cmux 화면 스크린샷을 찍고 깨진 레이아웃을 찾아 줘.', 0),
    a('Playwright로 두 너비를 찍겠습니다.'),
    call('toolu_s01', 'Bash', 'npx playwright test e2e/smoke.spec.ts -g cmux'),
  ],
  [MOCK_AGENT_IDS.explore]: [
    u('AppShell의 탭 구성을 조사해 줘. NAV 배열이 어디서 쓰이는지.', 0),
    call('toolu_e01', 'Grep', 'NAV', 300),
    res('toolu_e01', 'web/src/components/layout/AppShell.tsx:12:const NAV: NavItem[] = ['),
    a('NAV 배열 하나에서 사이드바와 하단 탭 바가 같이 만들어집니다.'),
  ],
}

const HISTORY: Record<string, Line[]> = {
  [MOCK_CMUX_IDS.live]: [
    u('web/ 콘솔에 cmux 세션 목록 화면을 추가해줘. 모바일은 하단 탭, 데스크탑은 사이드바.'),
    a('먼저 기존 레이아웃과 탭 구성을 확인하겠습니다.'),
    call('toolu_m01', 'Read', 'web/src/components/layout/AppShell.tsx'),
    res('toolu_m01', "import { Link, Outlet } from 'react-router'\n…\nconst NAV: NavItem[] = [\n  { to: '/', label: '프로젝트' },\n  …\n]"),
    call('toolu_m02', 'Bash', 'npm test -- --run src/state'),
    res('toolu_m02', ' ✓ src/state/sprintReducer.test.ts (14)\n ✓ src/state/streamHub.test.ts (9)\n\n Test Files  2 passed (2)\n      Tests  23 passed (23)'),
    call('toolu_m0e', 'Agent', 'AppShell 탭 구성 조사 (Explore, 백그라운드)'),
    { body: { kind: 'tool_result', id: 'toolu_m0e', ok: true, text: `Async agent launched successfully.\nagentId: ${MOCK_AGENT_IDS.explore}`, agentId: MOCK_AGENT_IDS.explore } },
    a('탭은 NAV 배열 하나에서 사이드바와 하단 탭 바가 같이 만들어집니다. 여기에 cmux 항목을 더하고, 목록 → 채팅 두 화면을 붙이겠습니다.'),
  ],
  [MOCK_CMUX_IDS.web]: [
    u('briefing-web 다크 모드에서 카드 테두리가 안 보여'),
    md(MOCK_MEDIA_REFS.pasted, 'image/png', null, undefined, 'user'),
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
    cm('카드 테두리 색은 디자인 토큰 #272a30으로 맞춰 주세요.', 'design-review', '5d0c1e2f-7a8b-4c9d-8e0f-1a2b3c4d5e60'),
    call('toolu_w06', 'Bash', `npx playwright screenshot --color-scheme=dark http://localhost:5173 ${MOCK_MEDIA_PATHS.card}`),
    md(MOCK_MEDIA_REFS.card, 'image/png', MOCK_MEDIA_PATHS.card, 'toolu_w06'),
    res('toolu_w06', `Capturing screenshot into ${MOCK_MEDIA_PATHS.card}`),
    md(MOCK_MEDIA_REFS.card, 'image/png', MOCK_MEDIA_PATHS.card, 'toolu_w06'),
    a(`테마 전환도 녹화했습니다: ${MOCK_MEDIA_PATHS.clip}`),
    md(MOCK_MEDIA_REFS.clip, 'video/webm', MOCK_MEDIA_PATHS.clip),
    a('고쳤습니다. 다크 모드 테두리 대비를 올리고, 타입 오류도 함께 정리했습니다.'),
  ],
  [MOCK_CMUX_IDS.api]: [
    u('users-api 테스트가 가끔 실패해. 원인 찾아줘'),
    a('실패 로그를 모아 보겠습니다.'),
    call('toolu_a01', 'Bash', 'pytest tests/test_users.py -x -q --count 20'),
    res('toolu_a01', 'FAILED tests/test_users.py::test_list_users_sorted - AssertionError\n1 failed, 19 passed', false),
    call('toolu_a02', 'Bash', `open ${MOCK_MEDIA_PATHS.gone}`),
    md(MOCK_MEDIA_REFS.gone, 'image/png', MOCK_MEDIA_PATHS.gone, 'toolu_a02'),
    res('toolu_a02', ''),
    call('toolu_a03', 'Write', MOCK_FILE_PATHS.report),
    fl(MOCK_FILE_REFS.report, MOCK_FILE_PATHS.report, 'toolu_a03'),
    res('toolu_a03', `File created successfully at: ${MOCK_FILE_PATHS.report}`),
    call('toolu_a04', 'Bash', `zip -qr ${MOCK_FILE_PATHS.logs} logs/`),
    fl(MOCK_FILE_REFS.logs, MOCK_FILE_PATHS.logs, 'toolu_a04'),
    res('toolu_a04', ''),
    a(`테스트 DB 주소는 ${MOCK_FILE_PATHS.env} 에, 운영 스냅샷은 ${MOCK_FILE_PATHS.dump} 에 있습니다.`),
    fl(MOCK_FILE_REFS.env, MOCK_FILE_PATHS.env),
    fl(MOCK_FILE_REFS.dump, MOCK_FILE_PATHS.dump),
    a('정렬 기준이 `created_at`만이라 같은 시각에 만든 사용자의 순서가 바뀝니다. `id`를 두 번째 키로 넣겠습니다.'),
    a(
      [
        '## 원인과 수정',
        '',
        '`ORDER BY created_at`만으로는 **같은 시각**에 만든 행의 순서가 정해지지 않습니다. 그래서 테스트가 가끔 실패했습니다.',
        '',
        '### 바꾼 것',
        '',
        '1. 정렬 키에 `id`를 더했습니다.',
        '2. 테스트를 20번 돌렸습니다.',
        '   - 실패 0번',
        '   - ~~재시도 플러그인~~ 필요 없음',
        '',
        '```python',
        'users = session.query(User).order_by(User.created_at.asc(), User.id.asc()).all()  # tie-break on id so equal timestamps keep a stable order',
        '```',
        '',
        '| 실행 | 전 | 후 |',
        '|---|---|---|',
        '| 20회 | 3번 실패 | 0번 실패 |',
        '| 평균 시간 | 1.9초 | 1.9초 |',
        '',
        '> 같은 문제가 `/orders` 목록에도 있을 수 있습니다.',
        '',
        '- [x] 정렬 수정',
        '- [ ] `/orders` 확인',
        '',
        '---',
        '',
        '참고: [SQLAlchemy order_by 문서](https://docs.sqlalchemy.org/en/20/orm/queryguide/select.html#order-by) · ![실패 로그 스크린샷](https://ci.example.com/run/812/screenshot.png)',
      ].join('\n'),
    ),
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

/** Background tasks of the live session, `startedAt`/`endedAt` as seconds before load. */
const LIVE_TASKS: (Omit<CmuxTask, 'startedAt' | 'endedAt'> & { startedAgo: number; endedAgo?: number })[] = [
  { id: 'toolu_m0b', kind: 'bash', description: 'npm run dev (vite, port 5173)', startedAgo: 9 * 60 + 41, status: 'running' },
  { id: 'toolu_m0c', kind: 'agent', agentId: MOCK_AGENT_IDS.review, description: 'cmux 목록 화면 코드 리뷰', subagentType: 'code-reviewer', startedAgo: 4 * 60 + 12, status: 'running' },
  { id: 'toolu_m0d', kind: 'agent', agentId: MOCK_AGENT_IDS.shots, description: '390px · 1440px 스크린샷 확인하고 깨진 레이아웃 찾기', subagentType: 'general-purpose', startedAgo: 65, status: 'running' },
  { id: 'toolu_m0e', kind: 'agent', agentId: MOCK_AGENT_IDS.explore, description: 'AppShell 탭 구성 조사', subagentType: 'Explore', startedAgo: 3 * 60, endedAgo: 8, status: 'completed' },
  { id: 'toolu_m0f', kind: 'bash', description: 'npx tsc -b --watch', startedAgo: 7 * 60, endedAgo: 3, status: 'failed' },
]
/** The live session's 2nd agent finishes this long after load (ms at speed 1). */
const LIVE_TASK_DONE_MS = 12_000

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
  /** Start with the TOTP step-up already done. */
  stepUpActive?: boolean
  /** Raise a permission ask on the live session right away. */
  ask?: boolean
  /** The Mac has `remote.disabled`. */
  remoteDisabled?: boolean
  /** Real ms before an unanswered ask is denied. Default 120 000. */
  askTimeoutMs?: number
  /** Seed a console-created session that waits for Claude Code's folder trust prompt. */
  trust?: boolean
  /** The next this many sends fail with `cmux_failed` (to show "전송 실패" and retry). */
  sendFailures?: number
  /** The transcript line shows up before the send result (a race the console must handle). */
  eventFirst?: boolean
  /** The next this many slash commands answer `busy`. */
  slashBusy?: number
  /** Streams send no catalog on subscribe; only `catalog()` does (a console that missed it). */
  noCatalog?: boolean
  /** The home session gets a long transcript (about 1 300 lines) for paging back through history. */
  longHistory?: boolean | 'sparse'
  historyDelayMs?: number
  historyDrop?: number
  /** The next this many uploads fail at their second chunk (or at the end) with `runner_error`. */
  attachFailures?: number
}

export const MOCK_ROOT = '/Users/me/projects'
const MOCK_BACKLOG_LINES = 200

/** A long session for history paging: numbered turns with tool lines in between (most lines map to no bubble). */
function longHistory(sparse = false): Line[] {
  const out: Line[] = []
  for (let i = 1; i <= 160; i++) {
    // sparse: like a tool-heavy session, most of the last 200 lines map to no bubble.
    out.push({ body: { kind: 'message', role: 'user', text: `${i}번째 요청: 회의 메모 ${i}장을 정리해 줘.` }, gap: sparse ? 60 : 3 })
    out.push({ body: { kind: 'tool_call', id: `toolu_h${i}`, name: 'Read', input: `notes/meeting-${i}.md` }, gap: 1 })
    out.push({ body: { kind: 'tool_result', id: `toolu_h${i}`, ok: true, text: `# 회의 ${i}\n- 결정 사항 ${i}` } })
    out.push({ body: { kind: 'message', role: 'assistant', text: `${i}번 회의 메모를 정리했습니다. 결정 사항 1건, 할 일 2건입니다.` }, gap: 1 })
  }
  return out
}

/** A random UUID (crypto.randomUUID needs a secure context; the e2e preview is plain http). */
function mockUuid(): string {
  const b = new Uint8Array(16)
  crypto.getRandomValues(b)
  b[6] = (b[6] & 0x0f) | 0x40
  b[8] = (b[8] & 0x3f) | 0x80
  const h = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`
}
const MOCK_HOME = '/Users/me'

/** Synthetic cmux sidebar rows (made-up content) for the workspaces mirror. */
interface MockWorkspace {
  id: string
  ref: string
  title: string
  cwd: string
  /** Program status text while Claude works. */
  program?: string
  /** Claude asked for input (hourglass + notification). */
  waiting?: boolean
  notification?: { title: string; body: string; agoMin: number }
  unread: number
  gitBranch?: string
}

export const MOCK_WS_IDS = {
  harness: 'a0000000-0000-4000-8000-000000000001',
  web: 'a0000000-0000-4000-8000-000000000002',
  api: 'a0000000-0000-4000-8000-000000000003',
  deploy: 'a0000000-0000-4000-8000-000000000004',
  notes: 'a0000000-0000-4000-8000-000000000005',
  matlab: 'a0000000-0000-4000-8000-000000000006',
  trust: 'a0000000-0000-4000-8000-000000000007',
} as const

const WORKSPACES: MockWorkspace[] = [
  {
    id: MOCK_WS_IDS.harness,
    ref: 'workspace:3',
    title: 'soda-agent 하네스 (block/buzz 참고)',
    cwd: '/Users/me/projects/SODA-agent',
    program: 'claude-code · 사이드바 상태를 읽는 중…',
    unread: 0,
    gitBranch: 'feat/web-console',
  },
  {
    id: MOCK_WS_IDS.api,
    ref: 'workspace:6',
    title: 'users-api 정렬 테스트 가끔 실패',
    cwd: '/Users/me/projects/users-api',
    waiting: true,
    notification: { title: 'Waiting', body: 'Claude is waiting for your input', agoMin: 3 },
    unread: 2,
  },
  {
    id: MOCK_WS_IDS.web,
    ref: 'workspace:5',
    title: '브리핑 웹 다크 모드 테두리',
    cwd: '/Users/me/projects/briefing-web',
    notification: {
      title: 'Completed in briefing-web',
      body: '다크 테마의 테두리 대비를 3:1 위로 올렸고, Card의 radius 타입 오류도 함께 고쳤습니다. 빌드는 1.8초에 통과했습니다.',
      agoMin: 14,
    },
    unread: 1,
  },
  { id: MOCK_WS_IDS.notes, ref: 'workspace:8', title: '회의 메모 정리', cwd: '/Users/me', unread: 0 },
  {
    id: MOCK_WS_IDS.deploy,
    ref: 'workspace:9',
    title: '배포 스크립트에 롤백 단계 넣기 — 스테이징에서 먼저 확인하고 프로덕션으로 넘기는 순서까지 정리',
    cwd: '/Users/me/work/infra/deploy-scripts-with-a-rather-long-directory-name',
    unread: 0,
  },
  {
    id: MOCK_WS_IDS.matlab,
    ref: 'workspace:10',
    title: 'MATLAB 과제 그래프',
    cwd: '/Users/me/Documents/MATLAB/course-assignments/chapter-3-plots',
    unread: 0,
  },
]

/** The code the mock step-up refuses as wrong. Any other 6 digits pass (once). */
export const MOCK_BAD_CODE = '000000'
export const STEPUP_MS = 60 * 60_000

interface MockRepo {
  name: string
  branch: string | null
  dirty: boolean
  lastCommitAgoMin: number | null
}

const REPOS: MockRepo[] = [
  { name: 'SODA-agent', branch: 'feat/web-console', dirty: true, lastCommitAgoMin: 12 },
  { name: 'briefing-web', branch: 'main', dirty: false, lastCommitAgoMin: 60 * 5 },
  { name: 'users-api', branch: 'fix/sort-order', dirty: true, lastCommitAgoMin: 60 * 26 },
  { name: 'schedule-bot', branch: 'main', dirty: false, lastCommitAgoMin: 60 * 24 * 6 },
  { name: 'android-wallet', branch: 'release/2.4', dirty: false, lastCommitAgoMin: 60 * 24 * 21 },
]

const REMOTE_REPLIES = [
  '네, 확인했습니다. 지금 작업에 반영하겠습니다.',
  '알겠습니다. 바뀐 점을 정리해서 알려 드릴게요.',
]

function uuid(): string {
  const h = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, '0')).join('')
  return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-8${h.slice(17, 20)}-${h.slice(20, 32)}`
}
const askIdOf = () => Array.from({ length: 24 }, () => Math.floor(Math.random() * 16).toString(16)).join('')

export class MockCmux {
  private readonly records = new Map<string, SessionRecord>()
  /** Subagent sub-sessions (`<id>.agent.<agentId>`): streamable, never listed. */
  private readonly agentRecs = new Map<string, SessionRecord>()
  private readonly timers = new Set<ReturnType<typeof setTimeout>>()
  private readonly opts: MockCmuxOptions
  runnerOnline: boolean
  remoteDisabled: boolean
  private downUntil = 0
  private repos: (MockRepo & { createdAt?: number })[] = REPOS.map((r) => ({ ...r }))
  private stepUpUntil = 0
  private lastCode = ''
  private readonly asks = new Map<string, { ask: CmuxAsk; timer: ReturnType<typeof setTimeout> }>()
  private readonly live = new Set<{ cb: (m: CmuxLiveMessage) => void; open: boolean; closed: boolean; onStatus?: StatusCallback }>()
  private replyCursor = 0
  private sendFailures: number
  private slashBusy: number
  /** Sessions with a mock panel (/status …) open in the terminal, and its tab. */
  private readonly panelOpen = new Map<string, number>()
  private attachFailures: number
  private historyDrop: number
  private readonly uploads = new Map<string, { sessionId: string; mime: string; size: number; received: number; next: number; fail: boolean }>()
  /** Sessions "this runner" created (trust and close work only for them), with their first prompt. */
  private readonly created = new Map<string, string>()
  private readonly workspaces: MockWorkspace[] = WORKSPACES.map((w) => ({ ...w }))

  constructor(opts: MockCmuxOptions) {
    this.opts = opts
    this.runnerOnline = opts.runnerOnline ?? true
    this.remoteDisabled = opts.remoteDisabled ?? false
    this.sendFailures = opts.sendFailures ?? 0
    this.slashBusy = opts.slashBusy ?? 0
    this.attachFailures = opts.attachFailures ?? 0
    this.historyDrop = opts.historyDrop ?? 0
    if (opts.stepUpActive) this.stepUpUntil = opts.now() + STEPUP_MS
    const now = opts.now()
    // [id, cwd, minutes ago, alive, status, workspace title, workspace ref]
    const seeds: [string, string, number, boolean, string | undefined, string, string][] = [
      [MOCK_CMUX_IDS.live, '/Users/me/projects/SODA-agent', 0.2, true, 'running', HARNESS_TITLE, 'workspace:3'],
      [MOCK_CMUX_IDS.web, '/Users/me/projects/briefing-web', 14, true, 'idle', '브리핑 웹 다크 모드 테두리', 'workspace:5'],
      [MOCK_CMUX_IDS.api, '/Users/me/projects/users-api', 95, true, 'idle', 'users-api 정렬 테스트 가끔 실패', 'workspace:6'],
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
      const lines = id === MOCK_CMUX_IDS.home && opts.longHistory ? longHistory(opts.longHistory === 'sparse') : HISTORY[id]
      let t = now - minsAgo * 60_000 - lines.length * 20_000
      for (const line of lines) this.append(rec, line, (t += 20_000))
    }
    const seedWs: Record<string, string> = {
      [MOCK_CMUX_IDS.live]: MOCK_WS_IDS.harness,
      [MOCK_CMUX_IDS.home]: MOCK_WS_IDS.harness,
      [MOCK_CMUX_IDS.web]: MOCK_WS_IDS.web,
      [MOCK_CMUX_IDS.api]: MOCK_WS_IDS.api,
      [MOCK_CMUX_IDS.ended]: MOCK_WS_IDS.deploy,
    }
    for (const [sid, wid] of Object.entries(seedWs)) {
      const rec = this.records.get(sid)
      if (rec) rec.session.workspace = wid
    }
    const liveRec = this.records.get(MOCK_CMUX_IDS.live)!
    const tasks = LIVE_TASKS.map(({ startedAgo, endedAgo, ...t }) => ({
      ...t,
      startedAt: new Date(now - startedAgo * 1000).toISOString(),
      ...(endedAgo !== undefined ? { endedAt: new Date(now - endedAgo * 1000).toISOString() } : {}),
    }))
    this.append(liveRec, { body: { kind: 'tasks', items: tasks } }, now)
    for (const [agentId, lines] of Object.entries(AGENT_HISTORY)) {
      const rec: SessionRecord = { session: { ...liveRec.session }, events: [], nextSeq: 1, subs: new Set() }
      let t = now - lines.length * 15_000
      for (const line of lines) this.append(rec, line, (t += 15_000))
      this.agentRecs.set(`${MOCK_CMUX_IDS.live}.agent.${agentId}`, rec)
    }
    if (opts.autoStart ?? true) {
      this.play(MOCK_CMUX_IDS.live, LIVE_SCRIPT)
      this.later(() => {
        const at = new Date(this.opts.now()).toISOString()
        const items = tasks.map((t) => (t.id === 'toolu_m0d' ? { ...t, status: 'completed' as const, endedAt: at } : t))
        this.push(liveRec, { body: { kind: 'tasks', items }, gap: 0 })
      }, LIVE_TASK_DONE_MS / opts.speed)
    }
    if (opts.trust) {
      const id = MOCK_CMUX_IDS.trust
      const cwd = `${MOCK_ROOT}/schedule-bot`
      this.records.set(id, {
        session: {
          id,
          agent: 'claude',
          cwd,
          title: '알림 시간대 버그 고치기',
          updated: new Date(now - 30_000).toISOString(),
          pidExists: true,
          status: 'needs_trust',
          workspaceRef: 'workspace:31',
          workspace: MOCK_WS_IDS.trust,
        },
        events: [],
        nextSeq: 1,
        subs: new Set(),
      })
      this.created.set(id, '알림이 UTC 기준으로 나가. 사용자 시간대로 보내도록 고쳐 줘.')
      this.workspaces.splice(1, 0, { id: MOCK_WS_IDS.trust, ref: 'workspace:31', title: '알림 시간대 버그 고치기', cwd, unread: 0 })
    }
    if (opts.ask) {
      this.raiseAsk(MOCK_CMUX_IDS.live, 'Bash', 'cd web && npm install --save-dev @playwright/test@1.64.1 \\\n  && npx playwright install chromium\n\n# Playwright와 Chromium 설치')
    }
  }

  async list(): Promise<CmuxSessionList> {
    await this.wait()
    const items = [...this.records.values()].map((r) => structuredClone(r.session))
    return {
      runnerOnline: this.runnerOnline,
      lastSeen: new Date(this.opts.now() - (this.runnerOnline ? 2_000 : 42 * 60_000)).toISOString(),
      items,
      remote: { disabled: this.remoteDisabled, roots: [MOCK_ROOT] },
    }
  }

  async listWorkspaces(): Promise<CmuxWorkspaceList> {
    await this.wait()
    const now = this.opts.now()
    const items: CmuxWorkspace[] = this.workspaces.map((w, index) => {
      const sessions = [...this.records.values()]
        .map((r) => r.session)
        .filter((s) => s.workspace === w.id)
        .sort((a, b) => Number(b.pidExists) - Number(a.pidExists) || b.updated.localeCompare(a.updated))
      const primary = sessions[0]
      const item: CmuxWorkspace = {
        id: w.id,
        ref: w.ref,
        title: w.title,
        index,
        selected: index === 0,
        pinned: false,
        cwd: w.cwd === MOCK_HOME ? '~' : w.cwd.startsWith(MOCK_HOME + '/') ? '~' + w.cwd.slice(MOCK_HOME.length) : w.cwd,
        statuses: statusesOf(w, primary),
        unread: w.unread,
        sessions: sessions.map((s) => ({ id: s.id, pidExists: s.pidExists, updated: s.updated })),
        ...(w.gitBranch ? { gitBranch: w.gitBranch } : {}),
        ...(primary ? { primarySessionId: primary.id } : {}),
      }
      if (w.notification) {
        item.latestNotification = {
          title: w.notification.title,
          body: w.notification.body,
          at: new Date(now - w.notification.agoMin * 60_000).toISOString(),
        }
      }
      return item
    })
    return { runnerOnline: this.runnerOnline, lastSeen: new Date(now - 2_000).toISOString(), items }
  }

  // ---- remote control -----------------------------------------------------------

  async listProjects(): Promise<RepoProjectList> {
    await this.wait()
    const now = this.opts.now()
    const items: RepoProject[] = this.repos.map((r) => {
      const path = `${MOCK_ROOT}/${r.name}`
      return {
        name: r.name,
        path,
        branch: r.branch,
        dirty: r.dirty,
        lastCommitAt: r.lastCommitAgoMin === null ? null : new Date(now - r.lastCommitAgoMin * 60_000).toISOString(),
        sessions: [...this.records.values()]
          .filter((rec) => rec.session.cwd === path || rec.session.cwd.startsWith(path + '/'))
          .map((rec) => rec.session.id),
      }
    })
    return { runnerOnline: this.runnerOnline, items, remote: { disabled: this.remoteDisabled, roots: [MOCK_ROOT] } }
  }

  async stepUpState(): Promise<StepUpState> {
    await this.wait()
    return this.stepUpSnapshot()
  }

  async verifyStepUp(code: string): Promise<StepUpState> {
    await this.wait()
    if (!/^\d{6}$/.test(code)) throw new ApiError(400, 'bad_code', 'bad_code')
    if (code === MOCK_BAD_CODE) throw new ApiError(401, 'invalid_code', 'invalid_code')
    if (code === this.lastCode) throw new ApiError(401, 'code_reused', 'code_reused')
    this.lastCode = code
    this.stepUpUntil = this.opts.now() + STEPUP_MS
    return this.stepUpSnapshot()
  }

  async lockStepUp(): Promise<void> {
    await this.wait()
    this.stepUpUntil = 0
  }

  async createSession(input: CreateCmuxSessionInput): Promise<CreatedCmuxSession> {
    await this.wait()
    this.guardWrite()
    const repo = this.repos.find((r) => `${MOCK_ROOT}/${r.name}` === input.projectPath)
    if (!repo) throw new ApiError(403, 'outside_roots', 'outside_roots')
    if (!input.prompt.trim()) throw new ApiError(400, 'bad_input', 'bad_input')
    return this.startSession(`${MOCK_ROOT}/${repo.name}`, input.prompt, input.name?.trim() || repo.name, false)
  }

  async createProject(input: CreateProjectInput): Promise<CreatedProject> {
    await this.wait()
    this.guardWrite()
    if (!PROJECT_NAME_RE.test(input.name)) throw new ApiError(400, 'bad_name', 'bad_name')
    if (this.repos.some((r) => r.name === input.name)) throw new ApiError(409, 'exists', 'exists')
    this.repos.unshift({ name: input.name, branch: 'main', dirty: false, lastCommitAgoMin: 0 })
    const path = `${MOCK_ROOT}/${input.name}`
    const out: CreatedProject = { name: input.name, path }
    // A brand-new folder: Claude Code asks whether to trust it first.
    if (input.initPrompt?.trim()) out.session = this.startSession(path, input.initPrompt, input.name, true)
    return out
  }

  async trustFolder(sessionId: string): Promise<void> {
    await this.wait()
    this.guardWrite()
    const rec = this.records.get(sessionId)
    const prompt = this.created.get(sessionId)
    if (!rec || prompt === undefined) throw new ApiError(403, 'not_runner_session', 'not_runner_session')
    if (rec.session.status !== 'needs_trust') throw new ApiError(409, 'not_trust_pending', 'not_trust_pending')
    rec.session.status = 'starting'
    this.runFirstTurn(rec, prompt)
  }

  async closeSession(sessionId: string): Promise<void> {
    await this.wait()
    this.guardWrite()
    if (!this.created.has(sessionId)) throw new ApiError(403, 'not_runner_session', 'not_runner_session')
    this.created.delete(sessionId)
    const rec = this.records.get(sessionId)
    const wsIndex = this.workspaces.findIndex((w) => w.id === rec?.session.workspace)
    if (wsIndex >= 0) this.workspaces.splice(wsIndex, 1)
    for (const [askId, a] of this.asks) if (a.ask.sessionId === sessionId) this.closeAsk(askId, 'local')
    if (rec) {
      for (const sub of rec.subs) sub.cb({ type: 'unavailable', reason: 'unknown_session' })
      this.records.delete(sessionId)
    }
  }

  async sendMessage(sessionId: string, text: string): Promise<SentCmuxMessage> {
    await this.wait()
    this.guardWrite()
    const rec = this.records.get(sessionId)
    if (!rec) throw new ApiError(404, 'unknown_session', 'unknown_session')
    if (!rec.session.pidExists) throw new ApiError(409, 'session_ended', 'session_ended')
    if (!text.trim()) throw new ApiError(400, 'bad_input', 'bad_input')
    if (new TextEncoder().encode(text).byteLength > MAX_MESSAGE_BYTES) throw new ApiError(413, 'too_large', 'too_large')
    if (this.sendFailures > 0) {
      this.sendFailures -= 1
      throw new ApiError(502, 'cmux_failed', 'cmux_failed')
    }
    // cmux answers "queued" while Claude is busy: it reads the message at its next step, later.
    const state = rec.session.status === 'running' ? 'queued' : 'delivered'
    const messageId = mockUuid()
    if (this.opts.eventFirst) {
      this.push(rec, { body: { kind: 'message', role: 'user', text, via: 'cmux', from: CONSOLE_SENDER, messageId }, gap: 3 })
      await new Promise((r) => setTimeout(r, 900 / this.opts.speed))
      return { state: 'queued', messageId }
    }
    // cmux delivers it through the agent's hooks; the transcript then shows it as a cmux user turn.
    this.later(
      () => {
        this.push(rec, { body: { kind: 'message', role: 'user', text, via: 'cmux', from: CONSOLE_SENDER, messageId }, gap: 3 })
        rec.session.status = 'running'
        this.later(() => {
          this.push(rec, { body: { kind: 'message', role: 'assistant', text: REMOTE_REPLIES[this.replyCursor++ % REMOTE_REPLIES.length] } })
          rec.session.status = 'idle'
        }, 1400 / this.opts.speed)
      },
      (state === 'queued' ? 2400 : 600) / this.opts.speed,
    )
    return { state, messageId }
  }

  async readScreen(sessionId: string): Promise<CmuxScreen> {
    await this.wait()
    this.guardWrite()
    const rec = this.records.get(sessionId)
    if (!rec) throw new ApiError(404, 'unknown_session', 'unknown_session')
    return { screen: this.panelScreen(sessionId, rec.session.cwd), screenAt: new Date(this.opts.now()).toISOString() }
  }

  async sendKey(sessionId: string, key: string): Promise<CmuxScreen> {
    await this.wait()
    this.guardWrite()
    if (!(SESSION_KEYS as readonly string[]).includes(key)) throw new ApiError(400, 'bad_key', 'bad_key')
    const rec = this.records.get(sessionId)
    if (!rec) throw new ApiError(404, 'unknown_session', 'unknown_session')
    const tab = this.panelOpen.get(sessionId)
    if (tab !== undefined) {
      // ←/→ and Tab switch the panel tab, Esc closes it; ↑/↓/Enter change nothing here.
      const n = MOCK_PANEL_TABS.length
      if (key === 'escape') this.panelOpen.delete(sessionId)
      else if (key === 'right' || key === 'tab') this.panelOpen.set(sessionId, (tab + 1) % n)
      else if (key === 'left') this.panelOpen.set(sessionId, (tab + n - 1) % n)
    }
    return { screen: this.panelScreen(sessionId, rec.session.cwd), screenAt: new Date(this.opts.now()).toISOString() }
  }

  private panelScreen(sessionId: string, cwd: string): string {
    const tab = this.panelOpen.get(sessionId)
    return tab === undefined ? mockPromptScreen() : mockStatusScreen(cwd, sessionId, tab)
  }

  /** The runner's answer to a catalog request, after a short delay. */
  catalog(sessionId: string, cb: (m: CmuxStreamMessage) => void): void {
    if (!this.records.has(sessionId)) return
    this.later(() => cb({ type: 'catalog', items: structuredClone(MOCK_CATALOG) }), Math.max(this.opts.latency, 600 / this.opts.speed))
  }

  /** Like the runner: a known `/name`, one plain line, and only while the session is not running. */
  async sendSlash(sessionId: string, text: string): Promise<SentCmuxSlash> {
    await this.wait()
    this.guardWrite()
    const rec = this.records.get(sessionId)
    if (!rec) throw new ApiError(404, 'unknown_session', 'unknown_session')
    if (!rec.session.pidExists) throw new ApiError(409, 'session_ended', 'session_ended')
    const t = text.replace(/ +$/, '')
    const m = /^\/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})(?: .*)?$/.exec(t)
    if (!m || /[\u0000-\u001f\u007f\\]/.test(t)) throw new ApiError(400, 'bad_input', 'bad_input')
    if (new TextEncoder().encode(t).byteLength > MAX_SLASH_BYTES) throw new ApiError(400, 'too_large', 'too_large')
    if (!MOCK_CATALOG.some((e) => e.name === m[1])) throw new ApiError(400, 'unknown_command', 'unknown_command')
    // Like the runner: typing works while Claude runs (it queues the input); cmux only refuses
    // over a draft or an open dialog, which `slashBusy` simulates.
    if (this.slashBusy > 0) {
      this.slashBusy = Math.max(0, this.slashBusy - 1)
      throw new ApiError(409, 'prompt_busy', 'prompt_busy')
    }
    if (MOCK_CATALOG.find((e) => e.name === m[1])?.interactive) {
      // A panel opens in the terminal; nothing reaches the transcript. The runner reads the screen.
      await new Promise((r) => setTimeout(r, 300 / this.opts.speed))
      this.panelOpen.set(sessionId, 0)
      return { command: m[1], confirmed: true, screen: mockStatusScreen(rec.session.cwd, sessionId), screenAt: new Date(this.opts.now()).toISOString() }
    }
    this.later(() => {
      this.push(rec, { body: { kind: 'message', role: 'user', text: t }, gap: 2 })
      this.later(() => this.push(rec, { body: { kind: 'message', role: 'assistant', text: mockSlashReply(m[1]) } }), 900 / this.opts.speed)
    }, 500 / this.opts.speed)
    return { command: m[1], confirmed: true }
  }

  // ---- attachments: same checks as the runner, files are not kept ----------------------

  async beginAttachment(sessionId: string, meta: AttachmentBegin): Promise<void> {
    await this.wait()
    this.guardWrite()
    if (!this.records.has(sessionId)) throw new ApiError(404, 'unknown_session', 'unknown_session')
    if (!(ATTACH_MIMES as readonly string[]).includes(meta.mime)) throw new ApiError(415, 'bad_type', 'bad_type')
    const cap = meta.mime.startsWith('video/') ? ATTACH_VIDEO_MAX_BYTES : ATTACH_IMAGE_MAX_BYTES
    if (meta.size <= 0 || meta.size > cap) throw new ApiError(413, 'too_large', 'too_large')
    const fail = this.attachFailures > 0
    if (fail) this.attachFailures -= 1
    this.uploads.set(meta.uploadId, { sessionId, mime: meta.mime, size: meta.size, received: 0, next: 0, fail })
  }

  async attachmentChunk(uploadId: string, index: number, data: string): Promise<void> {
    // A chunk takes a moment, so the progress bar moves.
    await new Promise((r) => setTimeout(r, Math.max(this.opts.latency, 220 / this.opts.speed)))
    this.guardWrite()
    const up = this.uploads.get(uploadId)
    if (!up) throw new ApiError(404, 'unknown_upload', 'unknown_upload')
    if (index < up.next) return
    if (index > up.next) throw new ApiError(409, 'out_of_order', 'out_of_order')
    if (up.fail && index >= 1) {
      this.uploads.delete(uploadId)
      throw new ApiError(502, 'runner_error', 'runner_error')
    }
    up.received += Math.floor((data.length * 3) / 4)
    up.next += 1
  }

  async endAttachment(uploadId: string): Promise<AttachmentStored> {
    await this.wait()
    this.guardWrite()
    const up = this.uploads.get(uploadId)
    if (!up) throw new ApiError(404, 'unknown_upload', 'unknown_upload')
    this.uploads.delete(uploadId)
    if (up.fail) throw new ApiError(502, 'runner_error', 'runner_error')
    const d = new Date(this.opts.now())
    const pad = (n: number) => String(n).padStart(2, '0')
    const stem = `${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}-${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}-${uploadId.slice(0, 6)}`
    if (up.mime.startsWith('video/')) {
      const ext = up.mime === 'video/quicktime' ? 'mov' : 'mp4'
      return { kind: 'video', files: [1, 2, 3, 4].map((i) => `.soda-attachments/${stem}-f${i}.jpg`), original: `.soda-attachments/${stem}.${ext}` }
    }
    const ext = { 'image/png': 'png', 'image/webp': 'webp', 'image/gif': 'gif' }[up.mime] ?? 'jpg'
    return { kind: 'image', files: [`.soda-attachments/${stem}.${ext}`] }
  }

  async abortAttachment(uploadId: string): Promise<void> {
    this.uploads.delete(uploadId)
  }

  async decide(askId: string, decision: Decision): Promise<void> {
    await this.wait()
    this.guardWrite()
    const entry = this.asks.get(askId)
    if (!entry) throw new ApiError(409, 'ask_closed', 'ask_closed')
    this.closeAsk(askId, 'console')
    const rec = this.records.get(entry.ask.sessionId)
    if (rec && decision === 'allow') {
      const id = `toolu_r${askId.slice(0, 6)}`
      this.push(rec, { body: { kind: 'tool_call', id, name: entry.ask.tool, input: entry.ask.input.split('\n')[0] } })
      this.later(() => this.push(rec, { body: { kind: 'tool_result', id, ok: true, text: 'added 12 packages in 3s' } }), 900 / this.opts.speed)
    } else if (rec) {
      this.push(rec, { body: { kind: 'message', role: 'assistant', text: '권한이 거부되어 다른 방법을 찾겠습니다.' } })
    }
  }

  subscribeLive(cb: (m: CmuxLiveMessage) => void, onStatus?: StatusCallback): () => void {
    const sub = { cb, open: false, closed: false, onStatus }
    onStatus?.('connecting')
    this.later(() => {
      if (sub.closed) return
      if (this.downUntil > this.opts.now()) {
        sub.closed = true
        onStatus?.('closed')
        return
      }
      sub.open = true
      this.live.add(sub)
      onStatus?.('open')
      cb({ type: 'runner', online: this.runnerOnline, remote: { disabled: this.remoteDisabled } })
      cb({ type: 'asks', items: [...this.asks.values()].map((a) => structuredClone(a.ask)) })
    }, this.opts.latency)
    return () => {
      sub.closed = true
      this.live.delete(sub)
    }
  }

  /** A permission prompt from a session (mock: raised a few seconds after a remote session starts). */
  raiseAsk(sessionId: string, tool: string, input: string): CmuxAsk {
    const rec = this.records.get(sessionId)
    const ask: CmuxAsk = {
      askId: askIdOf(),
      sessionId,
      cwd: rec?.session.cwd ?? '',
      tool,
      input,
      reason: `Claude Code가 ${tool} 도구를 쓰려고 승인을 요청합니다.`,
      ts: new Date(this.opts.now()).toISOString(),
      ...(rec?.session.title ? { title: rec.session.title } : {}),
    }
    const t = setTimeout(() => this.closeAsk(ask.askId, 'timeout'), this.opts.askTimeoutMs ?? PERMISSION_TIMEOUT_MS)
    this.timers.add(t)
    this.asks.set(ask.askId, { ask, timer: t })
    for (const s of this.live) if (s.open && !s.closed) s.cb({ type: 'ask', ask: structuredClone(ask) })
    return ask
  }

  private closeAsk(askId: string, by: string): void {
    const entry = this.asks.get(askId)
    if (!entry) return
    clearTimeout(entry.timer)
    this.timers.delete(entry.timer)
    this.asks.delete(askId)
    for (const s of this.live) if (s.open && !s.closed) s.cb({ type: 'ask_closed', askId, by })
  }

  private stepUpSnapshot(): StepUpState {
    const active = this.stepUpUntil > this.opts.now()
    return { configured: true, active, expiresAt: active ? new Date(this.stepUpUntil).toISOString() : null }
  }

  private guardWrite(): void {
    if (this.stepUpUntil <= this.opts.now()) throw new ApiError(401, 'stepup_required', 'stepup_required')
    if (!this.runnerOnline) throw new ApiError(503, 'runner_offline', 'runner_offline')
    if (this.remoteDisabled) throw new ApiError(403, 'remote_disabled', 'remote_disabled')
  }

  private startSession(cwd: string, prompt: string, title: string, needsTrust: boolean): CreatedCmuxSession {
    const id = uuid()
    const now = this.opts.now()
    const rec: SessionRecord = {
      session: {
        id,
        agent: 'claude',
        cwd,
        title,
        updated: new Date(now).toISOString(),
        pidExists: true,
        status: needsTrust ? 'needs_trust' : 'starting',
        workspace: `b0000000-0000-4000-8000-${String(this.workspaces.length).padStart(12, '0')}`,
      },
      events: [],
      nextSeq: 1,
      subs: new Set(),
    }
    this.records.set(id, rec)
    this.created.set(id, prompt)
    this.workspaces.push({ id: rec.session.workspace!, ref: `workspace:${20 + this.records.size}`, title, cwd, unread: 0 })
    if (!needsTrust) this.runFirstTurn(rec, prompt)
    return { sessionId: id, cwd, title, workspaceRef: `workspace:${20 + this.records.size}` }
  }

  /** The prompt was a launch argument: Claude runs it as soon as it starts (after trust). */
  private runFirstTurn(rec: SessionRecord, prompt: string): void {
    const id = rec.session.id
    this.later(() => {
      rec.session.status = 'running'
      this.push(rec, { body: { kind: 'message', role: 'user', text: prompt }, gap: 3 })
      this.later(() => {
        this.push(rec, { body: { kind: 'message', role: 'assistant', text: '먼저 프로젝트 구조를 살펴보겠습니다.' } })
        this.later(() => this.raiseAsk(id, 'Bash', 'npm install\n\n# 의존성 설치'), 1500 / this.opts.speed)
      }, 1200 / this.opts.speed)
    }, 900 / this.opts.speed)
  }

  /** Appends one line now and sends it to the session's viewers. */
  private push(rec: SessionRecord, line: Line): void {
    const now = this.opts.now()
    const event = this.append(rec, line, now)
    rec.session.updated = new Date(now).toISOString()
    for (const sub of rec.subs) if (sub.open && !sub.closed) sub.cb({ type: 'events', events: [structuredClone(event)] })
  }

  subscribe(id: string, since: number, cb: (m: CmuxStreamMessage) => void, onStatus?: StatusCallback): () => void {
    const rec = this.records.get(id) ?? this.agentRecs.get(id)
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
      if (!this.opts.noCatalog) cb({ type: 'catalog', items: structuredClone(MOCK_CATALOG) })
      rec.subs.add(sub)
      // Like the runner: no `since` → the last 200 lines only; older ones come with history().
      // Like the hub: the newest tasks snapshot goes along whatever `since` is.
      const from = since > 0 ? since : Math.max(0, rec.nextSeq - MOCK_BACKLOG_LINES)
      const tasks = rec.events.findLast((e) => e.kind === 'tasks')
      const events = rec.events.filter((e) => e.seq > from && e.kind !== 'tasks')
      if (tasks) events.push(tasks)
      if (events.length) cb({ type: 'events', events: structuredClone(events) })
    }, this.opts.latency)
    return () => {
      sub.closed = true
      rec?.subs.delete(sub)
    }
  }

  private mediaContext() {
    return {
      online: () => this.runnerOnline && this.downUntil <= this.opts.now(),
      chunkDelay: (pace: string) => (pace.startsWith('video/') || pace === 'file' ? 160 : 25) / this.opts.speed,
      sleep: (ms: number) => (ms > 0 ? new Promise<void>((r) => this.later(() => r(), ms)) : Promise.resolve()),
    }
  }

  /** Media bytes, as the runner would stream them (see ./media.ts). */
  fetchMedia(_sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob> {
    return mockFetchMedia(this.mediaContext(), ref, opts)
  }

  /** A download: the step-up first (like the worker route), then the original bytes. */
  async downloadFile(_sessionId: string, ref: string, opts?: FetchMediaOptions): Promise<CmuxMediaBlob> {
    await this.wait()
    if (this.stepUpUntil <= this.opts.now()) throw new ApiError(401, 'stepup_required', 'stepup_required')
    return mockDownload(this.mediaContext(), ref, opts)
  }

  /** An older page for one open stream (the runner's `history`): lines before `beforeSeq`. */
  history(id: string, beforeSeq: number, limit: number, cb: (m: CmuxStreamMessage) => void): void {
    const rec = this.records.get(id) ?? this.agentRecs.get(id)
    if (this.historyDrop > 0) {
      this.historyDrop -= 1 // the reply is lost (hub evicted, runner reconnected …)
      return
    }
    this.later(() => {
      if (!rec) {
        cb({ type: 'history', events: [], fromSeq: 1, toSeq: 0, hasMore: false, final: true, error: 'no_transcript' })
        return
      }
      const last = Math.min(beforeSeq - 1, rec.nextSeq)
      const first = Math.max(1, last - Math.min(limit, 200) + 1)
      const events = rec.events.filter((e) => e.seq >= first && e.seq <= last && e.kind !== 'tasks') // history, not state
      cb({ type: 'history', events: structuredClone(events), fromSeq: first, toSeq: last, hasMore: first > 1, final: true })
    }, (this.opts.historyDelayMs ?? 0) + Math.max(this.opts.latency, 350 / this.opts.speed))
  }

  /** Drops every open cmux stream for `ms`. */
  disconnect(ms: number): void {
    this.downUntil = this.opts.now() + ms
    for (const s of this.live) {
      s.closed = true
      s.onStatus?.('closed')
    }
    this.live.clear()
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
      this.push(rec, line)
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

/** Sidebar status lines the way cmux shows them for a Claude Code workspace. */
function statusesOf(w: MockWorkspace, s: CmuxSession | undefined): CmuxWorkspace['statuses'] {
  if (!s) return []
  if (s.status === 'needs_trust') {
    return [{ key: 'claude_code', text: 'claude-code · trust this folder', icon: 'bell.fill', color: '#FF9F0A', work: 'needs_trust' }]
  }
  if (!s.pidExists) return [{ key: 'program_status', text: 'claude-code · 완료', icon: 'checkmark.circle.fill', color: '#34C759', work: 'done' }]
  if (w.waiting) return [{ key: 'claude_code', text: 'Waiting', icon: 'hourglass', color: '#8E8E93', work: 'waiting' }]
  if (s.status === 'running' || s.status === 'starting') {
    return [
      { key: 'program_status', text: w.program ?? 'claude-code · 작업 중', icon: 'bolt.fill' },
      { key: 'claude_code', text: s.status === 'starting' ? 'Starting' : 'Running', icon: 'bolt.fill', color: '#4C8DFF', work: 'running' },
    ]
  }
  return [{ key: 'claude_code', text: 'Idle', icon: 'pause.circle.fill', color: '#8E8E93', work: 'idle' }]
}
