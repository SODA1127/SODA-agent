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

## cmux 세션 보기 (2026-11-26 추가)

Mac에서 cmux로 띄운 Claude Code 세션을 콘솔에서 채팅 형태로 본다. 1단계는 보기 전용(a). 검증 후 2단계에서 메시지 보내기(b)를 TOTP 2차 인증과 함께 붙인다.

### 소스 (Mac)
- 세션 목록: `cmux sessions list` (agent, session id, workspace, surface, cwd, active, updated, pid_exists).
- 대화 기록: `~/.claude/projects/*/<session-id>.jsonl` (세션 id로 검색). 줄 단위 JSON.
- 2단계 보내기: `cmux agent message <surface> -` (stdin). 1단계에서는 구현하지 않는다.

### 구성
```
콘솔 ──cookie──▶ Worker ──▶ DO RunnerHub(단일 인스턴스) ◀──WS Bearer RUNNER_TOKEN── Mac soda-runner
```
- `soda-runner` (Python, `runner/`): DO에 밖으로 나가는 WebSocket 유지, 끊기면 지수 backoff 재연결(최대 60초), 30초 ping.
- 실행기 → DO: `hello{version}`, `sessions{items}`(5초마다 변화가 있을 때), `transcript{sessionId, events, cursor, reset?}`.
- DO → 실행기: `subscribe{sessionId, since?}`, `unsubscribe{sessionId}`. 구독자가 0이 되면 unsubscribe.
- 콘솔 ↔ Worker: `GET /api/cmux/sessions`(DO 메모리 스냅샷 + 실행기 online 여부), `WS /api/cmux/sessions/:id/stream`(쿠키 인증, 접속 시 최근 이벤트부터 이어 받기).
- DO는 기록을 **메모리에만** 둔다(세션당 최근 500개). storage에 쓰지 않는다. 실행기가 끊기면 콘솔에 offline 표시.
- 실행기 인증: Worker secret `RUNNER_TOKEN`(32바이트 이상), 상수 시간 비교. 로컬 원본 `~/.config/soda-console/runner.json`(600).

### JSONL → 채팅 이벤트
- `user` 텍스트 → `{role:'user', text}`; `assistant` text 블록 → `{role:'assistant', text}`; `tool_use` → `{kind:'tool_call', id, name, input(요약 2 KiB)}`; `tool_result` → `{kind:'tool_result', id, ok, text(앞뒤 4 KiB)}`.
- thinking, system/meta, 이미지 바이트는 보내지 않는다. 이미지·영상·파일은 `ref`만 가진 `media`/`file` 이벤트로 보낸다(아래 "Claude → 콘솔 미디어·파일").
- 모든 텍스트는 실행기에서 **보내기 전에** redaction(하네스와 같은 패턴: `sk-`, `sk-ant-`, `ghp_`, `github_pat_`, `xox[bp]-`, `AKIA…`, `Bearer`, `token=/password=/secret=/api_key=`, URL userinfo). 비밀이 Mac 밖으로 나가지 않게 한다.
- 이벤트에 `seq`(파일 줄 번호 기반)를 붙여 중복 무시·이어 받기.

### 콘솔 화면
- 탭 추가: `cmux`. 세션 목록(작업 디렉토리 basename, 경로, 살아 있음 배지, 마지막 활동 상대시간, 정렬: 최근 활동순) → 채팅 화면(사용자/어시스턴트 버블, 접히는 도구 카드, 자동 스크롤 + "새 메시지" 버튼, offline 배너).
- 1단계에는 입력창 없음. 하단에 "보기 전용" 표시.
- MockApi에 cmux 목업 데이터 추가(실행기 없이 화면 개발).

### 실행기 실행
- `runner/soda_runner.py`, 설정 `~/.config/soda-console/runner.json`(`url`, `token`).
- launchd 에이전트 `com.soda.runner`(로그인 시 시작, 죽으면 재시작). 설치 스크립트 `runner/install.sh`, 제거 `runner/uninstall.sh`.

## 원격 제어: 메시지 보내기 · 세션 생성 · 프로젝트 생성 · 원격 승인 (2026-11-26 추가)

cmux 보기(a) 위에 쓰기 기능을 얹는다. 모두 Mac에서 코드를 실행할 수 있는 기능이므로 같은 보호 계층을 쓴다.

### 보호 계층
1. 비밀번호 세션(기존).
2. **TOTP step-up**: 쓰기 API는 `soda_stepup` 쿠키(HMAC, 1시간, HttpOnly/Secure/SameSite=Strict)가 있어야 한다. `POST /api/stepup {code}`: RFC 6238(SHA-1, 30초, 6자리, ±1 step), Worker secret `TOTP_SECRET`(base32). 같은 time-step 재사용 거부(DO에 마지막 사용 step 저장). 시도 제한은 로그인과 같은 rate limiter.
3. **실행기 측 강제**(Worker를 믿지 않는다):
   - 경로 화이트리스트: `runner.json`의 `roots`(기본 `["~/Documents/git"]`). realpath가 root 안이어야 한다. 심볼릭 링크 탈출 거부.
   - 원격 제어 스위치: `~/.config/soda-console/remote.disabled` 파일이 있으면 모든 쓰기 명령 거부(보기는 유지).
   - 감사 로그: `~/Library/Logs/soda-runner-audit.jsonl`(시각, 명령, 대상, 결과).
4. 콘솔 설정 화면: "원격 제어 상태", step-up 남은 시간, 즉시 잠금(step-up 쿠키 삭제) 버튼.

### 기능
- **메시지 보내기(b)**: 채팅 화면 입력창 → `send_message{sessionId, text}` → 실행기가 세션의 surface를 찾아 `cmux agent message <surface> -`(stdin으로 텍스트). 텍스트 최대 16 KiB.
- **프로젝트 목록(실데이터)**: 실행기가 roots 아래 1단계 디렉토리 중 git 레포를 `projects{items:[{name, path, branch, dirty, lastCommitAt, sessions}]}`로 보낸다(30초 주기 + 요청 시). 콘솔 프로젝트 탭이 이것을 쓴다(스프린트 데이터는 계속 mock).
- **프로젝트 생성**: `create_project{name, description?, initPrompt?}`. 이름 `^[a-z0-9][a-z0-9._-]{0,63}$`, 이미 있으면 거부. 실행기가 `~/Documents/git/<name>` 생성 → `git init -b main` → README.md(설명) → 첫 커밋. `initPrompt`가 있으면 바로 세션 생성으로 이어진다. GitHub 원격 생성은 하지 않는다.
- **세션 생성**: `create_session{projectPath, prompt, name?}`. 실행기가 `cmux new-workspace --name <name> --cwd <path> --command <cmd>`로 연다. `cmd`는 실행기가 만든 래퍼 스크립트 경로 하나뿐이고, 프롬프트는 파일(600)로 넘긴다. 셸 문자열에 사용자 입력을 이어 붙이지 않는다. 래퍼는 `claude --settings <원격 세션용 settings.json> "$(cat prompt)"`를 실행하고 프롬프트 파일을 지운다.
- **원격 승인**: 원격 세션용 settings.json에 Claude Code 권한 hook을 건다(정확한 hook 이름·입출력은 Claude Code 문서로 확인: PermissionRequest 또는 PreToolUse). hook 스크립트(`soda-hook`)는 실행기의 유닉스 소켓(`~/.config/soda-console/runner.sock`, 600)에 요청을 보내고 결정을 기다린다. 실행기 → DO → 콘솔 `PermissionSheet`(하네스와 같은 컴포넌트) → 결정 → 역방향. 120초 무응답·실행기 끊김·소켓 오류 → 거부. 사용자 전역 설정(`~/.claude/settings.json`)은 건드리지 않는다. 원격으로 만든 세션에만 적용.
- 승인 시트에는 전체 명령을 보여준다(redaction 없음). 이벤트·감사 로그에는 redaction 적용.

### 프로토콜 추가
- DO → 실행기: `send_message`, `create_project`, `create_session`, `list_projects`, `permission_decision{askId, allow}`. 모든 명령에 `reqId`.
- 실행기 → DO: `projects{items}`, `command_result{reqId, ok, error?, data?}`, `permission_ask{askId, sessionId, cwd, tool, input, reason}`, `permission_closed{askId, by}`.
- 콘솔 API: `GET /api/projects`(실데이터), `POST /api/projects`, `POST /api/cmux/sessions`, `POST /api/cmux/sessions/:id/messages`, `POST /api/cmux/permissions/:askId`, `GET/POST /api/stepup`. 쓰기 API는 모두 step-up 필요 + same-origin 검사.

### 구현 메모 (2026-11-26)
- 권한 hook: `PermissionRequest`(exec form, `timeout` 135초, `onFailure: "block"`). 출력 `hookSpecificOutput.decision.behavior` = `allow`/`deny`. cmux 래퍼가 우리 `--settings`를 자기 hook 설정과 합친다(둘 다 남음).
- 세션 id: 실행기가 UUID를 만들어 `claude --session-id <uuid>`로 넘긴다. 콘솔은 만들자마자 `/cmux/<uuid>`를 연다. cmux가 목록에 올리기 전까지 실행기가 `status: starting`으로 끼워 보낸다.
- 열린 승인 요청은 콘솔 전역 `WS /api/cmux/live`로 받는다(접속할 때마다 열린 것 전부 재전송). 승인 요청은 닫힐 때까지 DO storage(`ask:<id>`)에 둔다.
- 즉시 잠금은 `POST /api/stepup {lock:true}`. 로그아웃도 step-up 쿠키를 지운다.
- 처음 여는 폴더(새 프로젝트 포함)는 Claude Code의 폴더 신뢰 창이 먼저 뜬다. Mac에서만 답할 수 있다. 실행기가 `cmux read-screen`으로 감지해 `needs_trust`로 알리고, `~/.claude.json`은 건드리지 않는다.

## Claude → 콘솔 미디어·파일 (2026-11-26 추가)

- 이벤트에는 바이트가 없다. `media{ref, mime, source, role, name?, toolId?}`(인라인 base64 이미지 `<줄>:<순번>`, 이미지·영상 경로 `p:<sha1(path)[:16]>`), `file{ref, name, ext}`(그 밖의 파일 경로). 실행기는 세션마다 `ref → (줄, 순번) | 경로` 지도를 transcript 전체로 만든다(구독할 때). 지도에 없는 ref는 실제 파일이어도 거부한다.
- 보기(비밀번호 세션): 채팅 소켓의 `fetch_media` → DO가 자기 reqId로 바꿔 전달 → `media_begin/chunk/end|error`를 요청한 소켓에만 돌려준다. 512 KiB 조각, 콘솔 ack, 최대 4조각 앞서감. 큰 이미지·HEIC는 `sips`로 1600px JPEG, 영상 포스터는 `ffmpeg`.
- 받기(TOTP step-up): `POST /api/cmux/sessions/:id/downloads {ref}` → 1회용 티켓 → `fetch_file{…, ticket}`. 실행기에는 DO만 `stepUp: true`를 붙인다. 100MB 이하, 시간당 500MB. 뷰어의 저장도 받기와 같다.
- 실행기 검사(2026-11-26 보안 리뷰 반영): 허용 목록 방식. 받기는 `runner.json`의 roots 안만, 미리보기는 roots + Claude 스크래치(`/private/tmp/claude-<uid>`)·`~/Desktop`·`~/Pictures/Screenshots`. `/`·홈·홈의 상위 폴더는 어떤 경우에도 root가 아니고, 세션 cwd는 아무것도 더하지 않는다. `O_NOFOLLOW_ANY`로 열고 fd의 실제 경로(`F_GETPATH`)로 모든 검사를 다시 한다. 민감 이름 목록(대소문자 무시, 경로의 모든 부분)은 2차 방어, 하드링크(`st_nlink > 1`) 거부, 미리보기는 매직 바이트와 20/100MB. ack는 보낸 조각을 넘을 수 없다(실행기·DO 둘 다). 티켓은 로그인(세션 쿠키 해시)·세션·ref·step-up에 묶인다. DO 전체 동시 6개·분당 120개. ffmpeg은 검사한 fd(`/dev/fd/N`)를 읽고, 도구 stderr는 로그에 남기지 않는다.
- DO는 저장하지 않는다(티켓만 storage). 진행 중 전송은 소켓의 serializeAttachment에 두어 hibernation 뒤에도 응답이 소켓을 찾는다. DO 25초, 콘솔 30초 무응답이면 오류로 끝낸다.
