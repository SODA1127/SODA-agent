# buzz 하네스 이식 설계 (2026-11-26)

참고: [block/buzz](https://github.com/block/buzz) — `buzz-agent`, `buzz-dev-mcp`, `buzz-persona`, `buzz-workflow`, `buzz-acp`.
방식: buzz의 설계 원칙(최소, 모든 것에 상한, 프로토콜 분리)만 가져와 Python으로 단계별 이식.

## 문제

- `GeneratorAgent.generate()`는 LLM 1회 호출로 텍스트만 낸다. 파일 수정·셸 실행이 없다.
- `EvaluatorAgent.sense()`는 그 텍스트를 채점한다. 실제 테스트 결과를 보지 않는다.
- 스킬 `config.yaml`은 검증되지 않는다. `jobs/config.yaml`은 cron 목록일 뿐이다.

## 제약

- `core/agents/base.py` 수정 금지 → 상속으로 확장.
- AGENTS.md 규칙 갱신: "외부 LLM은 `BaseAgent.execute` 또는 `ToolLoopAgent.provider`로만 호출".
- `daily_improve.py`, `reviewer.py`는 이번 범위에서 수정하지 않는다.
- 공사 중에는 자동 개선 잡이 새 모듈(`core/tools/`, `core/agents/tool_loop.py`, `core/workflow/`)을 건드리지 않게 제외한다.

## 1단계 — 도구 계층 `core/tools/` (buzz-dev-mcp)

파일: `base.py`(Tool, ToolResult), `registry.py`, `paths.py`, `shell.py`, `read_file.py`, `str_replace.py`, `rg.py`, `tree.py`, `todo.py`.

| 상한 | 값 |
|---|---|
| 도구 결과 텍스트 | 16 KiB, 앞뒤 유지 + `[...N bytes elided...]` |
| shell 타임아웃 | 기본 120초, 최대 600초 |
| read_file 기본 줄 | 2000 |
| 파일 크기 | 10 MiB |
| todo | 50개 / 항목당 200자 |

규칙:
- shell은 `start_new_session=True`. 타임아웃·예외 시 `os.killpg(SIGKILL)`.
- 자식 env는 화이트리스트(`PATH`, `HOME`, `LANG`, `LC_ALL`, `TERM`, `TMPDIR`)만.
- 파일 도구는 작업 디렉토리 밖 접근 차단(심볼릭 링크 포함).
- 도구는 예외를 던지지 않는다. 항상 `ToolResult(ok, text)`.

테스트: 손자 프로세스 kill, 출력 절단, 경로 탈출 거부, str_replace 다중 매칭 실패.

## 2단계 — 도구 루프 에이전트 `core/agents/tool_loop.py` (buzz-agent)

- `ToolLoopAgent(BaseAgent)` + `LLMProvider` 두 종류:
  - `OpenAICompatProvider`: LM Studio, Gemini(OpenAI 호환 엔드포인트)
  - `AnthropicProvider`: Claude `tool_use`/`tool_result`
- 공통 타입: `Message`, `ToolCall(id, name, args)`, `ToolResult(call_id, text, ok)`.
- 루프: 취소 확인 → 라운드 상한 → LLM 호출 → `finish=length`면 "계속"으로 복구(최대 3회) → tool call 없으면 종료 → 순차 실행.
- 상한: 라운드 30, 턴당 tool call 16, LLM 무응답 240초.
- 모든 ToolCall에 ToolResult 짝 보장(예외·취소 시 에러 결과).
- 동일 `(name, args)` 3연속이면 결과에 "다른 접근" 경고 부착.
- 결과: `LoopResult(stop_reason, final_text, rounds, tool_calls, transcript)`.
- 이벤트: `AgentEvent`(`message`, `tool_call`, `tool_update`, `permission_ask`, `done`) 콜백. ACP·웹 콘솔이 구독.

테스트: `ScriptedProvider`로 짝 보장, 라운드 상한, length 복구, 취소, 반복 감지.

## 3단계 — 안전장치

### 컨텍스트 handoff `core/agents/handoff.py`
- 매 라운드 전 `estimate_tokens()`로 추정. `max_context_tokens`의 90% 초과 시 요약.
- 요약: tool 없이 1회 호출, 원래 과제·한 일·결정·남은 일·다음 단계. 출력 1,500토큰.
- 새 history: system + 원래 과제(≤4 KiB) + 요약 + todo 목록 + "이어서 진행".
- 컨텍스트 초과 오류 시 강제 handoff 후 재시도.
- run당 최대 5회. 소진 시 오래된 턴 절단 → 그래도 안 되면 `context_exhausted`.
- 기본 컨텍스트: LM Studio 32k, Claude 200k.

### 권한 `core/tools/permission.py`
- `PermissionGate.check(call) -> ALLOW | DENY | ASK`. 에이전트는 정책을 모른다.
- 프로필: `read-only`, `workspace-write`(기본), `full`.
- shell 항상 거부: `sudo`, `rm -rf /`, `rm -rf ~`, `curl … | sh`, `git push`, `git reset --hard`, 작업 디렉토리 밖 리다이렉트.
- shell ASK: 패키지 설치, `curl`/`wget`.
- 보안 리뷰 후(2026-11-26): `workspace-write` shell은 allowlist 우선. 1층 거부 목록(모든 프로필) 다음 2층에서 `shlex`로 단순 명령을 나눠, 허용 목록(`SAFE_COMMANDS`, `RUNNERS`, git 하위 명령 일부)만 ALLOW, 작업 디렉토리 밖 쓰기는 DENY, 나머지는 ASK. `full`은 거부 목록 외 ALLOW. `allow` 덮어쓰기는 `workspace-write`에서만, `ask`는 `full`에서 효과 없음. 가드레일이지 샌드박스가 아니다 (테스트 러너는 작업 디렉토리 코드를 실행). OS 격리(`sandbox-exec`)는 이후 과제.
- 덮어쓰기: `config/permissions.yaml`.
- ASK 처리: 대화형 CLI는 y/n, 무인(cron/workflow)은 DENY, ACP는 `session/request_permission`.
- 거부 시 `ToolResult(ok=False, "permission denied: …")`, 루프 계속.
- 감사 로그: `logs/permissions.jsonl`.

## 4단계 — 하네스 연결

- 격리: 스프린트마다 `대상레포/.soda-worktrees/<sprint-id>`, 브랜치 `soda/<sprint-id>`.
  통과 → 브랜치 유지 + diff stat. 실패 → worktree·브랜치 삭제. 대상은 git 레포여야 한다.
- `SprintContract.verify_commands: list[str]`. 비면 스킬 `verify:` 기본값.
- Generator: 내부를 `ToolLoopAgent`(worktree, `workspace-write`)로 교체. `generate()` 시그니처 유지. 재시도 시 worktree 유지 + "이전 시도 요약 + 실패 증거" 주입.
- Evaluator `sense()` 두 겹:
  1. 실측 센서: verify 명령 종료 코드, 빈 diff, 추가 줄의 forbidden 패턴, `FeedbackLoop.run_sensors()`. 실패 시 LLM 없이 FAIL, 출력 끝 8 KiB를 피드백으로.
  2. LLM 판정: 실측 통과 시에만. 입력은 실제 diff + 테스트 출력. 기존 형식·파서 유지.
- Journal: `stop_reason`, 라운드, tool call 수, handoff 횟수, diff stat, 브랜치 추가.
- CLI: `python cli.py run --skill X --goal Y [--repo PATH] [--profile P] [--backend B]`.

테스트: 임시 git 레포 + 가짜 provider로 성공 경로(브랜치 남음)·실패 경로(정리됨), 센서 단위 테스트.

## 5단계 A — 스킬 manifest (buzz-persona)

```yaml
id: android/code-review
version: 1.0.0
extends: android
profile: read-only
tools: [read_file, rg, tree, todo]
verify: ["./gradlew test"]
backend: lm_studio
mcp_servers: []
```

- 병합: SKILL.md는 부모 + 자식, 설정은 자식 우선, `tools`는 부모와 교집합(권한 확대 불가).
- `python cli.py skills validate`: SKILL.md 누락, 없는 도구, 잘못된 프로필, `extends` 순환. pytest에도 포함.
- 기존 스킬 8개 이전.

## 5단계 B — YAML 워크플로 `core/workflow/` (buzz-workflow)

```yaml
id: daily-improve
trigger: manual
steps:
  - id: plan
    sprint: { skill: general, goal: "...", repo: . }
  - id: notify
    if: "steps.plan.status == 'done'"
    notify: { channel: telegram, text: "{{steps.plan.summary}}" }
```

- step: `sprint`, `shell`(무인 권한 게이트), `notify`(기존 텔레그램 코드).
- `if:`는 `eval` 없이 작은 파서(`==`, `!=`, `<`, `>`, `and`, `or`). `{{…}}` 템플릿.
- 기록: `logs/workflows/<run-id>.jsonl`.
- 스케줄러 없음. openclaw cron이 `cli.py workflow run <id>` 호출. 기존 잡 4개는 `shell` step 하나짜리로 이전.

## 5단계 C — MCP / ACP (buzz-acp)

- `soda-mcp`: 1단계 도구를 공식 `mcp` SDK로 stdio 노출.
- MCP 클라이언트: 스킬 `mcp_servers:`를 띄움. 이름 `server__tool`, env 화이트리스트, 프로세스 그룹 kill, 타임아웃 서버는 dead 표시 후 지연 재시작, 세션당 서버 16·도구 128.
- `soda-acp`: `initialize`, `session/new`, `session/prompt`, `session/cancel`, `session/update` 알림, `session/request_permission`. stdout writer 스레드 1개, 로그는 stderr, 입력 프레임 4 MiB.

테스트: 실제 subprocess로 handshake → prompt → tool_call → end_turn 재생.

## 구현 순서

1 → 2 → 3 → 4 → 5A → 5B → 5C. 단계마다 `python3 -m pytest tests/ -v` 통과 후 다음 단계.

## 후속

- 웹 콘솔(React + Cloudflare): 폰에서 프로젝트 관리·구축. 2단계 `AgentEvent` 스트림과 5C ACP 위에 올린다. 별도 설계.
