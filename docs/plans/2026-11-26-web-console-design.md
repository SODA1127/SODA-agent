# SODA 웹 콘솔 설계 (2026-11-26)

폰과 데스크탑에서 SODA-agent 프로젝트를 관리하고 스프린트를 실행하는 웹 콘솔.
하네스 설계: `docs/plans/2026-11-26-buzz-harness-design.md` (feat/buzz-harness 브랜치).

## 범위

지금: mock 데이터로 5개 화면을 구현하고(데스크탑·모바일), 비밀번호 로그인을 붙여 Cloudflare에 배포한다.
나중(하네스 5C 이후): Durable Object + Mac 실행기(`soda-runner`)를 붙이고 `HttpApi`로 교체한다.

## 스택

- `web/`: Vite + React 18 + TypeScript, Tailwind CSS, React Router, TanStack Query.
- Cloudflare Worker 1개: static assets + `/api/*`. `run_worker_first = true`로 모든 요청을 Worker가 먼저 본다.
- 테스트: Vitest + Testing Library(로직·구성요소), Playwright(390px·1440px 스크린샷 스모크).

## 레이아웃 (기준점 1024px)

| | 모바일 (< 1024px) | 데스크탑 (≥ 1024px) |
|---|---|---|
| 내비게이션 | 하단 탭 바: 프로젝트 · 새 스프린트 · 세션 · 설정 | 왼쪽 사이드바 |
| 프로젝트 → 세션 | 화면 전환(push) | 3단: 프로젝트 \| 세션 목록 \| 세션 상세 |
| 실시간 세션 | 전체 화면 스트림 + 하단 고정 취소 버튼 | 가운데 스트림 + 오른쪽 패널(계약, 라운드, diff stat) |
| 권한 승인 | 하단 시트, 큰 승인/거부 버튼 | 스트림 위 고정 카드 + 단축키 `A`/`D` |
| diff | 파일별 접기, 줄바꿈, 가로 스크롤 없음 | 파일 트리 + unified diff |

공통: 시스템 설정을 따르는 다크/라이트, 터치 대상 44px 이상, 폰 가로 스크롤 없음, 연결 끊김 배너와 자동 재연결.

## 데이터 계약 (`web/src/api/types.ts`)

```ts
Project        { id, name, repoPath, defaultSkill?, lastSprint?: SprintSummary }
Skill          { id, name, profile }
SprintSummary  { id, projectId, goal, skill, state: 'running'|'done'|'failed'|'cancelled',
                 attempts, branch?, startedAt, endedAt? }
SprintDetail   = SprintSummary & { contract?: { steps, successCriteria, verifyCommands },
                 result?: { stopReason, diffStat, evaluation?: { passed, score, issues } } }
DiffFile       { path, status: 'added'|'modified'|'deleted', additions, deletions, patch }

SprintEvent    { seq, ts, sprintId } &
  | { type:'phase', phase:'planning'|'guiding'|'generating'|'evaluating', attempt }
  | { type:'message', text }
  | { type:'tool_call', callId, tool, argsPreview }
  | { type:'tool_update', callId, status:'in_progress'|'completed'|'failed', output? }
  | { type:'permission_ask', askId, tool, argsPreview, reason }
  | { type:'permission_resolved', askId, decision:'allow'|'deny', by:'user'|'policy'|'timeout' }
  | { type:'handoff', count }
  | { type:'sensor', name, passed, evidence? }
  | { type:'done', state, stopReason }
```

API (`ConsoleApi` 인터페이스, 구현체 `MockApi` / `HttpApi`):
- `GET /api/projects`, `GET /api/skills`
- `GET /api/projects/:id/sprints`, `GET /api/sprints/:id`, `GET /api/sprints/:id/diff`
- `POST /api/sprints` `{projectId, skill, goal, profile, backend}` → `{sprintId}`
- `POST /api/sprints/:id/cancel`
- `POST /api/permissions/:askId` `{decision}`
- `WS /api/sprints/:id/events?since=<seq>`

`MockApi`는 시나리오 5개를 시간차로 재생한다: 성공 / 테스트 실패→재시도→성공 / 권한 ASK 대기 / 취소 / handoff.
`VITE_API=mock`(기본) 또는 `?mock=1`로 선택.

## 화면

1. 프로젝트 목록 `/`: `ProjectCard`(이름, 경로, 상태 배지, 브랜치, 진행 중 pulse).
2. 새 스프린트 `/new`: 프로젝트, 스킬(기본 프로필 자동 채움), 목표, 프로필 segmented, 백엔드. 원격 상한은 `workspace-write`이므로 `full`은 비활성 + 설명.
3. 실시간 세션 `/sprints/:id`: `PhaseStepper`, `EventStream`(메시지 버블, 접히는 `ToolCallCard`), `SensorList`, `HandoffMarker`, 확인 단계가 있는 취소.
4. 권한 승인: 전역 `PermissionSheet`, 대기 큐, 탭 바 배지. 120초 카운트다운 표시.
5. 결과 `/sprints/:id/result`: 평가 점수·이슈, `DiffViewer`, 브랜치 이름 복사.

이벤트 → 화면 상태는 순수 reducer(`applyEvent(state, event)`)로 처리하고 단위 테스트한다. 같은 seq 재수신은 무시한다.

## 로그인 (비밀번호, 단일 사용자)

- 비밀번호 원문은 저장하지 않는다. PBKDF2-SHA256(100,000회, 16바이트 salt) 해시를 Worker secret `CONSOLE_PASSWORD_HASH`(JSON: alg, iter, salt, hash)로 둔다. 로컬 원본: `~/.config/soda-console/password.json`(600).
- `POST /api/login {password}`: WebCrypto로 PBKDF2 계산 후 상수 시간 비교. 성공 시 세션 쿠키 발급.
- 세션 쿠키 `soda_session`: `base64url(payload{exp, iat}).base64url(HMAC-SHA256)`, secret `SESSION_SECRET`. `HttpOnly; Secure; SameSite=Strict; Path=/; Max-Age=30일`.
- `POST /api/logout`: 쿠키 삭제. `GET /api/session`: 로그인 여부.
- 시도 제한: Workers Rate Limiting 바인딩, IP당 1분 5회. 초과 시 429.
- 인증 없는 요청: `/api/*`는 401, 그 외 경로는 로그인 페이지(`/login`)만 제공. 정적 자산 중 로그인 화면에 필요한 것만 허용.
- `SESSION_SECRET`을 바꾸면 모든 세션이 무효가 된다(비상 로그아웃).

## 실제 실행 구조 (나중, A안 확정)

```
폰/데스크탑 ──HTTPS/WS──▶ Worker ──▶ Durable Object(SprintHub) ◀──WS(밖으로 나가는 연결)── Mac soda-runner
```

- Mac에 열리는 포트 없음. `soda-runner`가 DO에 WebSocket을 유지한다.
- 실행기 인증: 별도 토큰 `RUNNER_TOKEN`(Worker secret, 사람 로그인과 분리).
- 실행기가 받는 명령: `start_sprint`, `cancel`, `permission_decision`만. 임의 셸 명령 없음.
- 레포는 실행기 설정 파일의 화이트리스트 경로만.
- 원격 스프린트 프로필 상한 `workspace-write`. `full`은 Mac 로컬 실행만.
- 권한 ASK 120초 무응답 → 거부.
- DO가 이벤트를 보관(최근 N개 스프린트), `since=seq`로 이어 받기. 실행기 오프라인이면 콘솔에 표시, 기록은 계속 조회 가능.
