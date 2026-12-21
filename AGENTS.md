# AGENTS.md — SODA-agent 지시 문서

## 프로젝트 개요
SODA-agent는 하네스 엔지니어링 기반의 멀티 에이전트 프레임워크입니다.
LM Studio(로컬 LLM)를 백엔드로 사용하며, 스킬 시스템으로 도메인별 전문 에이전트를 지원합니다.

## 디렉토리 구조
```
soda-agent/
├── AGENTS.md              ← 지시 문서 (이 파일)
├── claude/
│   └── CLAUDE.md          ← Claude Code 전역 지침 (각 기기 ~/.claude/CLAUDE.md가 @import)
├── core/
│   ├── agents/
│   │   ├── base.py        ← BaseAgent (수정 금지 — 상속만 사용)
│   │   ├── planner.py     ← PlannerAgent + SprintContract (verify_commands 포함)
│   │   ├── generator.py   ← GeneratorAgent (generate: 텍스트, generate_in: 워크트리 도구 루프)
│   │   ├── evaluator.py   ← EvaluatorAgent + EvaluationResult (sense / judge)
│   │   ├── tool_loop.py   ← ToolLoopAgent — LLM ↔ 도구 루프, 상한·짝 보장
│   │   ├── handoff.py     ← 컨텍스트 handoff (요약·절단)
│   │   └── events.py      ← AgentEvent (UI·ACP 구독용)
│   ├── llm/               ← 도구 호출 provider (openai_compat, anthropic, provider_for)
│   ├── tools/             ← 도구 계층: shell, read_file, str_replace, rg, tree, todo
│   │   ├── permission.py  ← PermissionGate (프로필, allowlist, 감사 로그)
│   │   └── sandbox.py     ← macOS sandbox-exec 프로필 (네트워크·외부 쓰기 차단)
│   ├── workspace.py       ← 스프린트별 git worktree (생성·diff·commit·discard)
│   ├── sensors.py         ← 실측 센서 (diff, verify 명령, forbidden, 문법)
│   ├── harness.py         ← Harness 상태 머신 (HarnessState, SprintResult, 이벤트)
│   ├── config.py          ← HarnessConfig (repo, profile, sandbox, max_rounds …)
│   ├── feedback.py        ← FeedbackLoop — Guide + Sensor
│   ├── journal.py         ← 작업 일지
│   ├── knowledge.py       ← KnowledgeRepository
│   ├── workflow/          ← YAML 워크플로: expr.py(if·템플릿, eval 없음), schema.py, executor.py
│   ├── protocols/         ← stdio 프로토콜: jsonrpc.py(프레임·Peer), mcp_server.py(soda-mcp), mcp_client.py(스킬 mcp_servers), acp_server.py(soda-acp)
│   ├── skill_manifest.py  ← 스킬 config.yaml 스키마 (SkillManifest), extends 병합, 검증
│   └── skill_manager.py   ← SkillManager + Skill (id = skills/ 아래 경로)
├── skills/                ← 도메인별 스킬 (SKILL.md + config.yaml)
│   ├── android/
│   ├── ios/
│   ├── web/
│   ├── devops/
│   ├── general/
│   └── tools/
├── bin/                   ← soda-mcp, soda-acp 실행 파일 (python3 -I)
├── workflows/             ← 워크플로 정의 (<id>.yaml). `cli.py workflow list|run <id>`
├── jobs/                  ← cron 잡 스크립트 (openclaw cron이 직접 호출; workflows/에 같은 잡이 있다)
├── tools/                 ← 실행 가능한 독립 스크립트
│   ├── ajou_downloader.py ← Ajou 강의 다운로드 + Gemini 요약
│   └── file_utils.py
├── docs/                  ← 지식 저장소
│   ├── decisions/         ← ADR (Architecture Decision Records)
│   ├── failures/          ← 실패 기록 (재발 방지)
│   ├── conventions/       ← 코딩 컨벤션 상세
│   └── domain/            ← 도메인 지식/용어
└── cli.py                 ← CLI 진입점
```

## 코드 규칙
- Python 3.11+ 사용, 타입 힌트 필수
- 클래스명: `PascalCase`, 함수/변수명: `snake_case`
- 에이전트는 반드시 `BaseAgent` 상속
- 새 스킬: `skills/<category>/<name>/SKILL.md` + `config.yaml` 필수. `config.yaml`은 `core/skill_manifest.py` 스키마(`id`=경로, `profile`, `output`, `tools`, `verify`, `sandbox_writes`, `extends` …)를 따르고 `python cli.py skills validate`를 통과해야 한다
- 스킬 `profile`은 상한이다. `--profile`로 좁힐 수는 있어도 넓힐 수 없다. `read-only` 스킬은 쓰기 도구를 받지 않는다
- `sandbox_writes`는 데이터만 담는 빌드 캐시(`core/skill_manifest.py` `CACHE_DIRS`)와 그 하위 폴더만: `~/.gradle/caches`, `~/.gradle/wrapper/dists`, `~/.m2/repository`, `~/.cargo/registry`, `~/.cargo/git`, `~/.npm/_cacache`, `~/.cache/pip`, `~/.konan/cache`, `~/.pnpm-store`. 나중에 sandbox 밖에서 실행되는 코드를 담는 곳(`~/.gradle` 자체·`init.d`, `~/.cargo/bin`, `~/.npm/_npx`, `~/.cache/pre-commit`, `~/.konan/dependencies`)과 그 밖의 모든 경로는 거부. 비교는 대소문자 무시·유니코드 NFC 정규화(APFS·Seatbelt와 같게)
- 자식 스킬의 `tools`가 없거나 `null`이면 부모 것을 물려받는다. 목록이면 부모와의 교집합
- 새 도구 스크립트: `tools/` 에 배치

## 절대 금지
- `core/agents/base.py` 직접 수정 금지 — 상속으로 확장할 것
- `temp_`, `_new`, `_old`, `_backup`, `_fix` 접두/접미사 파일 생성 금지
- `print()` 대신 `self._log_print()` 또는 Python `logging` 사용
- 외부 LLM은 `BaseAgent.execute` 또는 `core/llm` provider로만 호출 (도구 루프는 `ToolLoopAgent.provider`)

## 하네스 4요소 매핑

| 요소 | 구현 위치 |
|------|-----------|
| 지시 문서 | `AGENTS.md`, `skills/*/SKILL.md`, 스킬 `config.yaml`의 `verify:` |
| 아키텍처 제약 | `core/tools/permission.py` (권한 프로필), `core/tools/sandbox.py`, `core/workspace.py` (worktree 격리), `core/feedback.py` → `_check_structure_drift`, `_check_doc_drift` |
| 피드백 루프 (Guide) | `core/agents/evaluator.py` → `EvaluatorAgent.guide()` |
| 피드백 루프 (Sensor) | `core/sensors.py` → `run_real_sensors()` (실측), `EvaluatorAgent.judge()` (diff 기반 LLM 판정), `core/feedback.py` → `FeedbackLoop.run_sensors()` (텍스트 경로) |
| 지식 저장소 | `core/knowledge.py`, `docs/` |

## 안전 계층
레포 스프린트(`cli.py run --repo`)의 도구 호출은 세 겹을 지난다.
1. **허용 목록 게이트** (`core/tools/permission.py`): 명령 텍스트를 보고 ALLOW / ASK / DENY. 무인 실행에서 ASK는 DENY. Planner가 쓴 verify 명령도 이 게이트를 지난다 (스킬 `verify:` 기본값만 예외).
2. **sandbox-exec** (`core/tools/sandbox.py`): 허용된 러너가 에이전트가 쓴 코드를 실행해도 네트워크 없음, 쓰기는 worktree와 스프린트 전용 임시 폴더(`mkdtemp`, TMPDIR로 지정)만. 공용 `/tmp`·사용자 TMPDIR은 막는다. `read-only`·`workspace-write`는 항상 켬, `full`은 기본 끔(`--no-sandbox`는 `full`에서만). macOS가 아니면 경고 후 게이트만 적용.
   쓰기 루트(worktree·임시 폴더·`sandbox_writes`)는 스프린트/세션 시작 때 한 번만 resolve한다(`SandboxRoots`). 프로필은 그 문자열로만 만들고, 루트 자체는 `(deny file-write* (literal 루트))`로 지우기·바꾸기를 막는다. 명령마다 루트의 dev/inode를 확인하고 바뀌었으면 실행하지 않는다(fail closed).
3. **worktree 격리** (`core/workspace.py`): 스프린트마다 `.soda-worktrees/<id>` + 브랜치 `soda/<id>`. 사용자 작업 트리는 건드리지 않는다. 통과하면 커밋한 브랜치만 남기고, 실패하면 worktree와 브랜치를 지운다.

### 워크플로 (`core/workflow/`, `workflows/*.yaml`)
- step 종류: `shell`, `notify`(텔레그램), `sprint`(하네스, 무인). 결과는 `{status: done|failed|skipped, summary, output}`. 실패 뒤 `if:` 없는 step은 skipped. 기록은 `logs/workflows/<run-id>.jsonl`.
- **`shell` step은 sandbox 없이 돈다.** 사람이 쓴 워크플로 파일이고, 옮겨 온 잡이 네트워크(텔레그램·뉴스·Gemini)와 레포 밖 쓰기가 필요하다. 대신 무인 `full` 게이트를 지난다(1층 거부 목록·`config/permissions.yaml` deny 적용, ASK=DENY). cwd는 레포 루트, 타임아웃 최대 4시간. env는 shell 화이트리스트 + step의 `env_file`(`jobs/.env`), 그 값은 출력·로그에서 가린다.
- 명령에는 템플릿을 넣지 않는다(step 출력이 셸 코드가 되면 안 된다). `{{ }}`는 `notify.text`와 `sprint.goal`에서만.
- `notify`는 `TELEGRAM_BOT_TOKEN`/`TELEGRAM_CHAT_ID`(환경 변수, 없으면 `jobs/.env`). 토큰은 결과·로그·오류에 남기지 않는다.
- 스케줄러는 없다. openclaw cron이 부른다. 지금 cron은 `jobs/` 스크립트를 직접 부르고, `workflows/`는 같은 잡의 대체 경로다.

### MCP 서버 (스킬 `mcp_servers:`, `core/protocols/mcp_client.py`)
- **MCP 서버는 sandbox 밖에서 돈다**(사람이 설정한 명령). 그래서 스킬 `mcp_servers`는 `full` 프로필 스프린트에서만 띄운다(`read-only`·`workspace-write`는 띄우지 않음). 도구는 `<server>__<tool>` 이름으로 레지스트리에 더하고, 스프린트가 끝나면(`finally`) 프로세스 그룹째 SIGKILL.
- cwd는 worktree가 아니라 중립 경로 `/`. 명령은 시작 때 한 번 절대경로로 resolve한다(상대 경로 명령·`PATH`의 상대 항목 거부). 재시작도 같은 파일을 실행한다. 에이전트가 worktree에 쓴 코드(`./server`, 로컬 `node_modules` …)가 sandbox 밖에서 실행되지 않게 하려는 것.
- 원격 도구는 read-only가 아니다: `read-only` → DENY, `workspace-write` → ASK(무인이면 DENY), `full` → ALLOW. ACP 클라이언트가 준 `mcpServers`도 같은 규칙(cwd `/`, 절대경로)으로 띄운다. 스킬 `tools:` 목록은 내장 도구에만 적용된다. env는 `PATH HOME TERM LANG LC_ALL TMPDIR` + spec의 `env`만. API 키는 넘어가지 않는다.
- 상한: 서버 16, 도구 128, 설명 1 KiB, 스키마 4 KiB, 프레임 4 MiB. 타임아웃·연결 끊김 → dead 표시, 다음 호출 때 지수 backoff로 재시작(최대 3회).

### soda-acp / soda-mcp (`core/protocols/`, `bin/`)
- 둘 다 stdio JSON-RPC 2.0, 한 줄에 프레임 하나. **stdout에는 프로토콜 프레임만** — 쓰는 곳은 writer 스레드 하나, 로그는 stderr, `sys.stdout`은 stderr로 돌려 둔다. 들어오는 프레임 4 MiB 초과 → 연결 종료(exit 1). 파서가 못 읽는 프레임(잘못된 JSON, `RecursionError`가 나는 깊은 중첩) → `-32700`(id null) 응답 후 계속 동작. 그 밖의 reader 오류 → 연결 종료(`on_close`는 항상 호출). 보낼 큐가 1000 프레임으로 차면(상대가 안 읽음) 연결 종료. bool id는 id로 보지 않는다.
- MCP·ACP 부분집합은 손으로 구현했다(`jsonrpc.py`). `mcp` SDK 2.x는 1.x와 API가 다르고 프로세스 생성을 직접 쥐어서 그룹 kill·env 화이트리스트를 못 건다. SDK는 상호운용 테스트에만 쓴다(없으면 skip).
- soda-mcp: cwd = 실행 디렉토리, `SODA_PROFILE`(기본 workspace-write), 무인(ASK=DENY), sandbox 기본 켬(`SODA_SANDBOX=0`은 full에서만). read-only면 read-only 도구만 목록에 낸다.
- soda-acp: `initialize`, `session/new{cwd, mcpServers}`(cwd는 존재하는 절대경로 디렉토리), `session/prompt`, `session/cancel`(알림) → `session/update`(`agent_message_chunk`, `tool_call`, `tool_call_update`), ASK → `session/request_permission`(allow_once/reject_once, 120초 무응답·취소·오류 = DENY). stopReason: `end_turn | max_turn_requests | max_tokens | cancelled`, 루프 오류는 JSON-RPC 오류. 세션 = 그 cwd에서 도는 ToolLoopAgent(worktree·planner·judge 없음, 대화는 세션 안에서 이어짐), 세션당 prompt 1개. 보내는 페이로드는 `redact_args` + 길이 절단.
- `SODA_ACP_ROOTS`: 콜론으로 나눈 절대경로 목록. 설정되면 `session/new`의 cwd(resolve 후)가 그 안이어야 한다. 기본은 미설정(존재하는 절대경로 디렉토리면 허용). 에디터용으로 띄우는 runner가 설정한다.
- `run()`은 `finally`에서 정리한다: EOF·연결 끊김·예외·SIGINT·SIGTERM 모두 세션 취소, MCP 프로세스 그룹 kill, 세션 임시 폴더 삭제. 답을 보내기 전에 세션의 `running`을 내린다. 보내는 텍스트는 자르기 전에 가린다(redact → compact).
- 테스트 훅: `SODA_TEST_MODE=1` + `SODA_SCRIPTED_PROVIDER=<json>` → ScriptedProvider. `SODA_ACP_PERMISSION_TIMEOUT`로 대기 시간 조정.

### 출력 모드 (스킬 `output:`)
- `diff` (쓰기 프로필 기본): 빈 diff면 실패, 통과하면 브랜치에 커밋.
- `report` (`read-only` 기본, `read-only`면 항상): 파일을 바꾸면 실패(`unchanged` 센서), verify는 그대로 실행, forbidden·문법 검사는 생략. Judge는 diff 대신 에이전트의 최종 보고서와 센서 증거를 본다. 통과해도 커밋하지 않고 worktree를 지운다. 보고서는 `SprintResult.report`와 일지에 남는다. `read-only`에서는 Planner verify 명령을 버린다(게이트가 모두 거부하므로). 스킬 `verify:`만 돈다.

## 참고 문서
작업 전 반드시 확인하세요:
- 기술 결정: `docs/decisions/` — 왜 이 구조인지 이유
- 실패 기록: `docs/failures/` — 시도하면 안 되는 방법
- 컨벤션: `docs/conventions/` — 코딩 규칙 상세

## 테스트
- 테스트 파일: `tests/` 디렉토리
- 실행: `python3 -m pytest tests/ -v`
- 새 기능에는 반드시 테스트 추가
