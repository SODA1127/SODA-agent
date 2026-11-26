import type { DiffFile, Evaluation, SprintContract, SprintEventBody } from '../types'

/** One scripted step. `delay` is milliseconds before the step runs (at speed 1). */
export type Step =
  | { delay: number; event: SprintEventBody }
  | {
      delay: number
      ask: { tool: string; argsPreview: string; reason: string }
      onAllow: Step[]
      onDeny: Step[]
    }

export type ScenarioId = 'success' | 'retry' | 'permission' | 'cancel' | 'handoff'

export const SCENARIO_IDS: readonly ScenarioId[] = ['success', 'retry', 'permission', 'cancel', 'handoff']

export const SCENARIO_LABELS: Record<ScenarioId, string> = {
  success: '성공',
  retry: '테스트 실패 → 재시도 → 성공',
  permission: '권한 ASK 대기',
  cancel: '취소',
  handoff: 'handoff',
}

export interface Scenario {
  id: ScenarioId
  contract: SprintContract
  steps: Step[]
  diff: DiffFile[]
  evaluation: Evaluation
}

const ev = (delay: number, event: SprintEventBody): Step => ({ delay, event })
const phase = (delay: number, p: 'planning' | 'guiding' | 'generating' | 'evaluating', attempt: number) =>
  ev(delay, { type: 'phase', phase: p, attempt })
const msg = (delay: number, text: string) => ev(delay, { type: 'message', text })
const call = (delay: number, callId: string, tool: string, argsPreview: string) =>
  ev(delay, { type: 'tool_call', callId, tool, argsPreview })
const ok = (delay: number, callId: string, output?: string) =>
  ev(delay, { type: 'tool_update', callId, status: 'completed', output })
const fail = (delay: number, callId: string, output?: string) =>
  ev(delay, { type: 'tool_update', callId, status: 'failed', output })
const sensor = (delay: number, name: string, passed: boolean, evidence?: string) =>
  ev(delay, { type: 'sensor', name, passed, evidence })

const PATCH_TOGGLE = `@@ -12,9 +12,18 @@ export function PasswordField({ value, onChange }: Props) {
-  return (
-    <input type="password" value={value} onChange={onChange} />
-  )
+  const [visible, setVisible] = useState(false)
+  return (
+    <div className="field">
+      <input type={visible ? 'text' : 'password'} value={value} onChange={onChange} />
+      <button type="button" aria-pressed={visible} onClick={() => setVisible((v) => !v)}>
+        {visible ? '숨기기' : '표시'}
+      </button>
+    </div>
+  )
 }`

const PATCH_TOGGLE_TEST = `@@ -0,0 +1,14 @@
+import { render, screen } from '@testing-library/react'
+import userEvent from '@testing-library/user-event'
+import { PasswordField } from './PasswordField'
+
+test('toggles visibility', async () => {
+  render(<PasswordField value="secret" onChange={() => {}} />)
+  const input = screen.getByDisplayValue('secret')
+  expect(input).toHaveAttribute('type', 'password')
+  await userEvent.click(screen.getByRole('button', { name: '표시' }))
+  expect(input).toHaveAttribute('type', 'text')
+})`

const PATCH_RETRY = `@@ -40,7 +40,12 @@ def parse_schedule(raw: str) -> list[Slot]:
-    parts = raw.split(",")
-    return [Slot.from_text(p) for p in parts]
+    parts = [p.strip() for p in raw.split(",") if p.strip()]
+    slots = [Slot.from_text(p) for p in parts]
+    # 겹치는 시간대는 시작 시각 기준으로 합친다.
+    slots.sort(key=lambda s: s.start)
+    return merge_overlapping(slots)


 def merge_overlapping(slots: list[Slot]) -> list[Slot]:`

const PATCH_RETRY_TEST = `@@ -18,3 +18,11 @@ def test_parse_single():
     assert parse_schedule("09:00-10:00") == [Slot(9, 10)]
+
+
+def test_parse_trailing_comma():
+    assert parse_schedule("09:00-10:00,") == [Slot(9, 10)]
+
+
+def test_parse_overlap_merged():
+    assert parse_schedule("09:00-11:00, 10:00-12:00") == [Slot(9, 12)]`

const PATCH_SCHEMA = `@@ -1,8 +1,21 @@
-export function parseBody(body: unknown) {
-  return body as CreateUserInput
-}
+import { z } from 'zod'
+
+const CreateUser = z.object({
+  email: z.string().email(),
+  name: z.string().min(1).max(80),
+})
+
+export function parseBody(body: unknown): CreateUserInput {
+  const result = CreateUser.safeParse(body)
+  if (!result.success) {
+    throw new HttpError(400, result.error.issues[0]?.message ?? 'invalid body')
+  }
+  return result.data
+}`

const PATCH_PKG = `@@ -14,6 +14,7 @@
   "dependencies": {
     "hono": "4.9.2",
+    "zod": "3.25.76",
     "drizzle-orm": "0.44.5"
   }`

const PATCH_HANDOFF_A = `@@ -1,6 +1,6 @@
-import { formatDate } from '../legacy/date'
+import { formatDate } from '@/lib/date'
 import { Card } from '@/components/Card'

 export function BriefingCard({ item }: Props) {`

const PATCH_HANDOFF_B = `@@ -1,31 +0,0 @@
-// legacy date helpers, replaced by src/lib/date.ts
-export function formatDate(d: Date): string {
-  const y = d.getFullYear()
-  const m = String(d.getMonth() + 1).padStart(2, '0')
-  const day = String(d.getDate()).padStart(2, '0')
-  return \`\${y}.\${m}.\${day}\`
-}`

const PATCH_HANDOFF_C = `@@ -0,0 +1,9 @@
+const fmt = new Intl.DateTimeFormat('ko-KR', { dateStyle: 'medium' })
+
+export function formatDate(d: Date): string {
+  return fmt.format(d)
+}
+
+export function isSameDay(a: Date, b: Date): boolean {
+  return a.toDateString() === b.toDateString()
+}`

function planning(goalNote: string): Step[] {
  return [
    phase(400, 'planning', 1),
    msg(1400, goalNote),
    phase(1200, 'guiding', 1),
    msg(900, '기존 테스트 구조와 컨벤션을 확인하고 작업 범위를 좁혔습니다.'),
  ]
}

export function successScenario(): Scenario {
  return {
    id: 'success',
    contract: {
      steps: ['PasswordField 구조 확인', '표시/숨기기 토글 추가', '컴포넌트 테스트 추가'],
      successCriteria: ['토글로 type이 password ↔ text로 바뀐다', '기존 테스트가 모두 통과한다'],
      verifyCommands: ['npm test -- PasswordField'],
    },
    steps: [
      ...planning('계획: PasswordField에 표시/숨기기 버튼을 추가하고 테스트 1개를 작성합니다.'),
      phase(800, 'generating', 1),
      call(700, 'c1', 'rg', 'rg -n "type=\\"password\\"" src'),
      ok(600, 'c1', 'src/components/PasswordField.tsx:14:    <input type="password" value={value} onChange={onChange} />'),
      call(500, 'c2', 'read_file', 'src/components/PasswordField.tsx'),
      ok(500, 'c2', '22 lines'),
      call(900, 'c3', 'edit_file', 'src/components/PasswordField.tsx (+9 −3)'),
      ok(700, 'c3'),
      call(600, 'c4', 'write_file', 'src/components/PasswordField.test.tsx (+14)'),
      ok(500, 'c4'),
      call(700, 'c5', 'shell', 'npm test -- PasswordField'),
      ok(2200, 'c5', ' ✓ src/components/PasswordField.test.tsx (1 test) 41ms\n\n Test Files  1 passed (1)\n      Tests  1 passed (1)'),
      phase(800, 'evaluating', 1),
      sensor(700, 'verify: npm test -- PasswordField', true, 'exit 0'),
      sensor(300, 'diff not empty', true, '2 files, +23 −3'),
      sensor(300, 'forbidden patterns', true),
      msg(1200, '평가 통과: 성공 기준 2개를 모두 만족합니다.'),
      ev(500, { type: 'done', state: 'done', stopReason: 'evaluator_passed' }),
    ],
    diff: [
      { path: 'src/components/PasswordField.tsx', status: 'modified', additions: 9, deletions: 3, patch: PATCH_TOGGLE },
      { path: 'src/components/PasswordField.test.tsx', status: 'added', additions: 14, deletions: 0, patch: PATCH_TOGGLE_TEST },
    ],
    evaluation: { passed: true, score: 0.92, issues: ['aria-label 대신 aria-pressed만 사용함 (경미)'] },
  }
}

/** Test fails on attempt 1, passes on attempt 2. `finalPass: false` keeps failing (history only). */
export function retryScenario(opts: { finalPass?: boolean } = {}): Scenario {
  const finalPass = opts.finalPass ?? true
  const failingRun = (attempt: number, id: string): Step[] => [
    phase(800, 'generating', attempt),
    call(700, `${id}a`, 'read_file', 'soda/schedule.py'),
    ok(500, `${id}a`, '88 lines'),
    call(900, `${id}b`, 'edit_file', 'soda/schedule.py (+5 −2)'),
    ok(600, `${id}b`),
    call(700, `${id}c`, 'shell', 'python -m pytest tests/test_schedule.py -q'),
    fail(
      2000,
      `${id}c`,
      'F..\n_____ test_parse_trailing_comma _____\n>       assert parse_schedule("09:00-10:00,") == [Slot(9, 10)]\nE       ValueError: empty slot text\n1 failed, 2 passed in 0.31s',
    ),
    phase(700, 'evaluating', attempt),
    sensor(600, 'verify: python -m pytest tests/test_schedule.py -q', false, 'exit 1 — ValueError: empty slot text'),
    msg(900, `시도 ${attempt} 실패: 끝에 붙은 쉼표가 빈 슬롯을 만듭니다. 실패 증거를 다음 시도에 넘깁니다.`),
  ]
  const passingRun: Step[] = [
    phase(800, 'guiding', 2),
    msg(900, '이전 시도 요약 + 실패 증거를 반영했습니다: 빈 조각을 버리고 겹치는 구간을 합칩니다.'),
    phase(700, 'generating', 2),
    call(700, 'r2a', 'edit_file', 'soda/schedule.py (+5 −2)'),
    ok(600, 'r2a'),
    call(700, 'r2b', 'edit_file', 'tests/test_schedule.py (+8)'),
    ok(500, 'r2b'),
    call(700, 'r2c', 'shell', 'python -m pytest tests/test_schedule.py -q'),
    ok(1800, 'r2c', '.....\n5 passed in 0.29s'),
    phase(700, 'evaluating', 2),
    sensor(600, 'verify: python -m pytest tests/test_schedule.py -q', true, 'exit 0'),
    sensor(300, 'diff not empty', true, '2 files, +13 −2'),
    msg(1000, '평가 통과: 두 번째 시도에서 성공 기준을 만족합니다.'),
    ev(500, { type: 'done', state: 'done', stopReason: 'evaluator_passed' }),
  ]
  const exhausted: Step[] = [
    phase(800, 'guiding', 2),
    ...failingRun(2, 'r2'),
    phase(800, 'guiding', 3),
    ...failingRun(3, 'r3'),
    ev(500, { type: 'done', state: 'failed', stopReason: 'max_attempts' }),
  ]
  return {
    id: 'retry',
    contract: {
      steps: ['parse_schedule 입력 정리', '겹치는 구간 병합', '경계 테스트 추가'],
      successCriteria: ['끝 쉼표·공백 입력을 허용한다', '겹치는 시간대가 하나로 합쳐진다'],
      verifyCommands: ['python -m pytest tests/test_schedule.py -q'],
    },
    steps: [
      ...planning('계획: parse_schedule의 빈 조각 처리와 구간 병합을 고칩니다.'),
      ...failingRun(1, 'r1'),
      ...(finalPass ? passingRun : exhausted),
    ],
    diff: finalPass
      ? [
          { path: 'soda/schedule.py', status: 'modified', additions: 5, deletions: 2, patch: PATCH_RETRY },
          { path: 'tests/test_schedule.py', status: 'modified', additions: 8, deletions: 0, patch: PATCH_RETRY_TEST },
        ]
      : [],
    evaluation: finalPass
      ? { passed: true, score: 0.84, issues: ['merge_overlapping의 입력 정렬을 호출자에 의존함'] }
      : { passed: false, score: 0.31, issues: ['3회 시도 모두 verify 실패', 'ValueError: empty slot text'] },
  }
}

export function permissionScenario(): Scenario {
  const tail = (attempt: number): Step[] => [
    call(700, 'p4', 'shell', 'npm test -- users'),
    ok(1800, 'p4', ' ✓ test/users.test.ts (6 tests) 88ms\n\n Tests  6 passed (6)'),
    phase(700, 'evaluating', attempt),
    sensor(600, 'verify: npm test -- users', true, 'exit 0'),
    sensor(300, 'diff not empty', true),
    msg(900, '평가 통과: 잘못된 요청 본문은 400을 반환합니다.'),
    ev(500, { type: 'done', state: 'done', stopReason: 'evaluator_passed' }),
  ]
  return {
    id: 'permission',
    contract: {
      steps: ['요청 본문 스키마 정의', 'parseBody에 검증 적용', '400 응답 테스트'],
      successCriteria: ['잘못된 email이면 400', '기존 users 테스트 통과'],
      verifyCommands: ['npm test -- users'],
    },
    steps: [
      ...planning('계획: POST /users 본문을 스키마로 검증합니다. zod 설치가 필요할 수 있습니다.'),
      phase(800, 'generating', 1),
      call(700, 'p1', 'read_file', 'src/routes/users.ts'),
      ok(500, 'p1', '64 lines'),
      call(800, 'p2', 'shell', 'npm install zod@3.25.76'),
      {
        delay: 600,
        ask: {
          tool: 'shell',
          argsPreview: 'npm install zod@3.25.76',
          reason: '패키지 설치는 workspace-write 프로필에서 승인이 필요합니다.',
        },
        onAllow: [
          ok(2400, 'p2', 'added 1 package, audited 214 packages in 2s'),
          call(700, 'p3', 'edit_file', 'src/routes/users.ts (+13 −3)'),
          ok(600, 'p3'),
          ...tail(1),
        ],
        onDeny: [
          fail(300, 'p2', 'permission denied: npm install zod@3.25.76'),
          msg(900, '설치가 거부되어 의존성 없이 직접 검증 함수를 작성합니다.'),
          call(700, 'p3', 'edit_file', 'src/routes/users.ts (+18 −3)'),
          ok(600, 'p3'),
          ...tail(1),
        ],
      },
    ],
    diff: [
      { path: 'src/routes/users.ts', status: 'modified', additions: 13, deletions: 3, patch: PATCH_SCHEMA },
      { path: 'package.json', status: 'modified', additions: 1, deletions: 0, patch: PATCH_PKG },
    ],
    evaluation: { passed: true, score: 0.88, issues: [] },
  }
}

/** A long run that ends cancelled (cancel requested from another device). Cancel earlier to cut it short. */
export function cancelScenario(): Scenario {
  const loop: Step[] = []
  const files = ['src/feed/api.ts', 'src/feed/cache.ts', 'src/feed/store.ts', 'src/feed/view.tsx']
  files.forEach((f, i) => {
    loop.push(call(900, `k${i}a`, 'read_file', f))
    loop.push(ok(600, `k${i}a`, `${40 + i * 13} lines`))
    loop.push(call(1100, `k${i}b`, 'edit_file', `${f} (+${6 + i} −${2 + i})`))
    loop.push(ok(800, `k${i}b`))
  })
  return {
    id: 'cancel',
    contract: {
      steps: ['피드 캐시 계층 분리', 'stale-while-revalidate 적용', '스토어 정리'],
      successCriteria: ['오프라인에서도 마지막 피드가 보인다', 'npm test 통과'],
      verifyCommands: ['npm test'],
    },
    steps: [
      ...planning('계획: 피드 모듈 4개를 순서대로 고칩니다. 오래 걸릴 수 있습니다.'),
      phase(800, 'generating', 1),
      ...loop,
      call(900, 'k9', 'shell', 'npm test'),
      msg(2600, '다른 기기에서 취소 요청을 받았습니다. 작업 트리를 정리합니다.'),
      fail(300, 'k9', 'cancelled'),
      ev(500, { type: 'done', state: 'cancelled', stopReason: 'user_cancelled' }),
    ],
    diff: [],
    evaluation: { passed: false, score: 0, issues: [] },
  }
}

export function handoffScenario(): Scenario {
  const batch = (n: number, from: number): Step[] => {
    const out: Step[] = []
    for (let i = 0; i < n; i++) {
      const id = `h${from + i}`
      out.push(call(600, id, i % 2 ? 'edit_file' : 'read_file', `src/briefing/card-${from + i}.tsx`))
      out.push(ok(450, id, i % 2 ? undefined : `${30 + i * 7} lines`))
    }
    return out
  }
  return {
    id: 'handoff',
    contract: {
      steps: ['legacy/date 사용처 전부 교체', 'legacy/date.ts 삭제', '타입 검사'],
      successCriteria: ['legacy 경로 import 0건', 'tsc --noEmit 통과'],
      verifyCommands: ['npx tsc --noEmit', 'rg -c "legacy/date" src || true'],
    },
    steps: [
      ...planning('계획: legacy/date import 41곳을 @/lib/date로 바꿉니다. 파일이 많아 컨텍스트가 클 것입니다.'),
      phase(800, 'generating', 1),
      call(600, 'h0', 'rg', 'rg -l "legacy/date" src'),
      ok(600, 'h0', '41 files'),
      ...batch(6, 1),
      msg(700, '컨텍스트 사용량 91% — 지금까지 한 일과 남은 일을 요약하고 이어서 진행합니다.'),
      ev(900, { type: 'handoff', count: 1 }),
      ...batch(6, 7),
      msg(700, '컨텍스트 사용량 90% — 다시 요약합니다.'),
      ev(900, { type: 'handoff', count: 2 }),
      ...batch(4, 13),
      call(600, 'h90', 'shell', 'npx tsc --noEmit'),
      ok(2000, 'h90', '(no output)'),
      phase(700, 'evaluating', 1),
      sensor(600, 'verify: npx tsc --noEmit', true, 'exit 0'),
      sensor(300, 'verify: rg -c "legacy/date" src', true, '0 matches'),
      msg(900, '평가 통과: handoff 2회 후 모든 사용처를 교체했습니다.'),
      ev(500, { type: 'done', state: 'done', stopReason: 'evaluator_passed' }),
    ],
    diff: [
      { path: 'src/briefing/BriefingCard.tsx', status: 'modified', additions: 1, deletions: 1, patch: PATCH_HANDOFF_A },
      { path: 'src/legacy/date.ts', status: 'deleted', additions: 0, deletions: 31, patch: PATCH_HANDOFF_B },
      { path: 'src/lib/date.ts', status: 'added', additions: 9, deletions: 0, patch: PATCH_HANDOFF_C },
    ],
    evaluation: { passed: true, score: 0.9, issues: ['src/lib/date.ts에 단위 테스트 없음'] },
  }
}

export function buildScenario(id: ScenarioId): Scenario {
  switch (id) {
    case 'success':
      return successScenario()
    case 'retry':
      return retryScenario()
    case 'permission':
      return permissionScenario()
    case 'cancel':
      return cancelScenario()
    case 'handoff':
      return handoffScenario()
  }
}
