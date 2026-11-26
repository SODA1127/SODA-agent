# buzz 하네스 이식 Implementation Plan

> **For Claude:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or subagent-driven-development) to implement this plan task-by-task.

**Goal:** SODA-agent의 Generator가 실제로 도구(셸·파일 편집)를 실행하고, Evaluator가 실측 결과로 채점하게 만든다. buzz의 하네스 원칙(최소, 상한, 프로토콜 분리)을 Python으로 이식한다.

**Architecture:** `core/tools/`(buzz-dev-mcp) → `core/llm/` provider + `core/agents/tool_loop.py`(buzz-agent) → 권한·handoff → 하네스가 git worktree에서 루프 실행 + 실측 센서 → 스킬 manifest, YAML 워크플로, MCP/ACP.

**Design:** `docs/plans/2026-11-26-buzz-harness-design.md` (모든 상한값·규칙의 출처. 충돌 시 설계 문서가 우선).

**Tech Stack:** Python 3.11+ (로컬 3.15), pydantic 2, pyyaml, requests, pytest. 5C에서 `mcp` SDK 추가. `anthropic` SDK는 선택(없으면 AnthropicProvider가 requests로 직접 호출).

---

## 공통 규칙 (모든 태스크)

- 새 파일 첫 줄: `from __future__ import annotations`.
- `print()` 금지 → `logging`. (CLI 출력부만 예외: 기존 `cli.py`가 print를 씀)
- `core/agents/base.py` 수정 금지.
- `temp_`, `_new`, `_old`, `_backup`, `_fix` 파일명 금지.
- TDD: 실패 테스트 → 실행해 실패 확인 → 최소 구현 → 통과 → 커밋.
- 테스트는 네트워크를 쓰지 않는다. LLM은 `tests/fakes.py`의 `ScriptedProvider`로 대체.
- 각 태스크 끝: `python3 -m pytest tests/ -q` 전체 통과 후 커밋. 커밋 메시지 끝에 `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

---

## Phase 1 — 도구 계층 `core/tools/`

### Task 1: Tool 기본 타입과 절단 헬퍼

**Files:** Create `core/tools/__init__.py`, `core/tools/base.py`. Test `tests/tools/__init__.py`, `tests/tools/test_base.py`.

```python
# core/tools/base.py
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

MAX_RESULT_BYTES = 16 * 1024

@dataclass
class ToolResult:
    ok: bool
    text: str

@dataclass
class ToolContext:
    cwd: Path                     # 작업 디렉토리(절대경로, resolve 완료)
    max_result_bytes: int = MAX_RESULT_BYTES
    state: dict[str, Any] = field(default_factory=dict)   # todo 등 세션 상태

class Tool(ABC):
    name: str
    description: str
    input_schema: dict            # JSON Schema (type: object)
    read_only: bool = False

    @abstractmethod
    def _run(self, args: dict, ctx: ToolContext) -> ToolResult: ...

    def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        """절대 예외를 던지지 않는다. 결과 텍스트는 ctx.max_result_bytes로 절단."""
        try:
            r = self._run(args or {}, ctx)
        except Exception as e:  # noqa: BLE001 — 도구 경계
            r = ToolResult(False, f"{self.name} error: {type(e).__name__}: {e}")
        return ToolResult(r.ok, truncate_middle(r.text, ctx.max_result_bytes))

def truncate_middle(text: str, max_bytes: int) -> str:
    """UTF-8 바이트 기준. 넘으면 앞 절반 + `\n[...N bytes elided...]\n` + 뒤 절반. 멀티바이트 경계 안전."""
```

Tests: 한도 이하 그대로 / 초과 시 앞·뒤 보존 + 마커에 생략 바이트 수 / 한글 멀티바이트 경계에서 깨진 문자 없음(`.encode()` 성공) / `_run`이 예외를 던져도 `run`은 `ok=False` 반환.

### Task 2: 작업 디렉토리 경로 가드

**Files:** Create `core/tools/paths.py`. Test `tests/tools/test_paths.py`.

```python
class PathEscapeError(ValueError): ...
MAX_FILE_BYTES = 10 * 1024 * 1024
def resolve_in_workspace(path: str, cwd: Path) -> Path:
    """상대경로는 cwd 기준. Path.resolve()(심볼릭 링크 해제) 후 cwd 밖이면 PathEscapeError."""
```

Tests: `a/b.txt` OK / `../x` 거부 / 절대경로 `/etc/passwd` 거부 / cwd 내부 심볼릭 링크가 밖을 가리키면 거부 / 존재하지 않는 파일 경로도 (부모 기준) 판정.

### Task 3: read_file, tree

**Files:** Create `core/tools/read_file.py`, `core/tools/tree.py`. Tests `tests/tools/test_read_file.py`, `tests/tools/test_tree.py`.

- `read_file(path, offset=1, limit=2000)`: 줄 번호 붙여 반환(`{n}\t{line}`). 10 MiB 초과·바이너리(NUL 포함)·경로 탈출은 `ok=False`. 끝에 더 남았으면 `[... more lines; use offset=N]`. `read_only=True`.
- `tree(path=".", depth=3)`: `.git`, `node_modules`, `__pycache__`, `.soda-worktrees` 제외. 최대 깊이 50, 2000줄. `read_only=True`.

Tests: offset/limit 경계, 바이너리 거부, 탈출 거부, tree 제외 디렉토리, 깊이 제한.

### Task 4: str_replace

**Files:** Create `core/tools/str_replace.py`. Test `tests/tools/test_str_replace.py`.

- `str_replace(path, old_str, new_str)`: `old_str` 정확히 1회일 때만 치환. 0회 → `ok=False` + 공백 무시 근사 매칭 줄 번호 힌트(앞 200줄 스캔). 2회 이상 → `ok=False` + 매칭 줄 번호들. `old_str == ""` + 파일 없음 → 새 파일 생성(부모 디렉토리 생성). 입력 1 MiB 상한. 성공 시 unified diff(64 KiB 상한) 반환.

Tests: 단일 치환 성공+diff / 0회 실패+힌트 / 2회 실패+줄 번호 / 새 파일 생성 / 기존 파일에 `old_str==""`는 실패 / 탈출 거부.

### Task 5: rg

**Files:** Create `core/tools/rg.py`. Test `tests/tools/test_rg.py`.

- `rg(pattern, path=".", glob=None, context=0, ignore_case=False)`: `rg --line-number --no-heading --color never` subprocess, cwd=ctx.cwd, 타임아웃 30초. 결과 50 KiB/2000줄 상한. 종료코드 1(매칭 없음) → `ok=True, "no matches"`. `rg` 미설치 → `ok=False` 안내. context ≤ 100. `read_only=True`.

Tests (rg 없으면 `pytest.skip`): 매칭, 매칭 없음, glob 필터, 탈출 경로 거부.

### Task 6: shell

**Files:** Create `core/tools/shell.py`. Test `tests/tools/test_shell.py`.

```python
ENV_WHITELIST = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")
DEFAULT_TIMEOUT_S = 120; MAX_TIMEOUT_S = 600; MAX_COMMAND_BYTES = 1_000_000
```

- `shell(command, timeout_s=120)`: `subprocess.Popen(["/bin/bash", "-c", command], cwd=ctx.cwd, env={화이트리스트}, start_new_session=True, stdout=PIPE, stderr=STDOUT)`. `communicate(timeout)`; `TimeoutExpired`/`KeyboardInterrupt`/기타 예외 시 `os.killpg(proc.pid, SIGKILL)` 후 `communicate()`로 회수. 결과: `exit_code: N\n<output>`; ok = exit_code == 0. 타임아웃이면 `ok=False, "timed out after Ns"` + 부분 출력. 출력 캡처는 10 MiB에서 중단.

Tests: echo 성공 / 비0 종료 → ok=False·코드 표기 / `sleep 30 & sleep 30; ` + timeout 1 → 1.x초 내 반환, 손자 프로세스(`pgrep -f` 고유 토큰)가 남지 않음 / env에 `ANTHROPIC_API_KEY` 전달 안 됨 / cwd가 ctx.cwd.

### Task 7: todo와 레지스트리

**Files:** Create `core/tools/todo.py`, `core/tools/registry.py`. Tests `tests/tools/test_todo.py`, `tests/tools/test_registry.py`.

- `todo(action: "add"|"done"|"list"|"clear", text?, id?)`: `ctx.state["todos"]` 사용. 50개·200자 상한. 출력은 `[x] 1. ...` 목록. `read_only=True`(파일 안 건드림).
- `ToolRegistry`: `register(tool)`, `get(name)`, `names()`, `subset(names)`, `openai_schemas()` → `[{"type":"function","function":{name,description,parameters}}]`, `anthropic_schemas()` → `[{name,description,input_schema}]`. 설명 1 KiB, 스키마 4 KiB 초과 시 스키마를 `{"type":"object"}`로 대체(buzz 규칙). `default_registry()`가 6개 도구 등록.

Tests: 상한, 스키마 두 형식, 중복 이름 거부, subset.

---

## Phase 2 — 도구 루프

### Task 8: LLM 공통 타입과 provider

**Files:** Create `core/llm/__init__.py`, `core/llm/types.py`, `core/llm/openai_compat.py`, `core/llm/anthropic.py`, `tests/fakes.py`. Tests `tests/llm/test_openai_compat.py`, `tests/llm/test_anthropic.py`.

```python
# core/llm/types.py
@dataclass
class ToolCall: id: str; name: str; args: dict
@dataclass
class Message:
    role: str                     # "system" | "user" | "assistant" | "tool"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)   # assistant
    tool_call_id: str | None = None                            # tool
    ok: bool = True                                            # tool
@dataclass
class Completion:
    text: str; tool_calls: list[ToolCall]; finish: str   # "stop"|"tool_calls"|"length"
    usage: dict = field(default_factory=dict)
class ContextOverflowError(RuntimeError): ...
class LLMProvider(Protocol):
    max_context_tokens: int
    def complete(self, messages: list[Message], tools: list[dict], max_output_tokens: int = 4096) -> Completion: ...
    def tool_schemas(self, registry) -> list[dict]: ...
```

- `OpenAICompatProvider(base_url, model, api_key=None, timeout_s=240, max_context_tokens=32_000)`: `POST {base_url}/chat/completions`. Message ↔ OpenAI 변환(assistant `tool_calls[].function.arguments`는 JSON 문자열; 파싱 실패 시 `{"_raw": ...}`). `finish_reason` 매핑. 400 응답 본문에 `context`/`maximum context`/`too many tokens` → `ContextOverflowError`. 응답 16 MiB 상한. 팩토리 `for_backend("lm_studio"|"gemini", model)`: LM Studio `http://localhost:1234/v1`, Gemini `https://generativelanguage.googleapis.com/v1beta/openai` + `GEMINI_API_KEY`.
- `AnthropicProvider(model, api_key=env ANTHROPIC_API_KEY, max_context_tokens=200_000)`: `requests`로 `POST https://api.anthropic.com/v1/messages` (`anthropic-version: 2023-06-01`). system은 최상위 필드. 연속된 tool 메시지는 하나의 user 메시지 안 `tool_result` 블록들로 묶음(`is_error = not ok`). `stop_reason`: `tool_use`→tool_calls, `max_tokens`→length, 그 외 stop. 400 + `prompt is too long` → `ContextOverflowError`.
- `tests/fakes.py`: `ScriptedProvider(completions: list[Completion], max_context_tokens=32_000)` — 호출마다 다음 Completion 반환, 받은 messages를 `self.calls`에 기록. 리스트가 비면 `AssertionError`.

Tests: `requests.post`를 monkeypatch해 요청 본문 형태 검증(두 provider 모두), 응답 파싱, finish 매핑, overflow 감지. 네트워크 없음.

### Task 9: ToolLoopAgent

**Files:** Create `core/agents/tool_loop.py`, `core/agents/events.py`. Modify `core/agents/__init__.py`(export). Test `tests/agents/test_tool_loop.py`.

```python
# events.py
@dataclass
class AgentEvent:
    kind: str     # "message"|"tool_call"|"tool_update"|"permission_ask"|"handoff"|"done"
    data: dict

# tool_loop.py
@dataclass
class LoopConfig:
    max_rounds: int = 30
    max_tool_calls_per_turn: int = 16
    max_length_recoveries: int = 3
    repeat_warn_after: int = 3
    max_output_tokens: int = 4096
@dataclass
class LoopResult:
    stop_reason: str   # end_turn|max_rounds|cancelled|context_exhausted|error
    final_text: str; rounds: int
    tool_calls: list[ToolCall]; transcript: list[Message]
    handoffs: int = 0; error: str = ""

class ToolLoopAgent(BaseAgent):
    def __init__(self, provider, registry, ctx: ToolContext, *, gate=None, config=LoopConfig(),
                 on_event=None, cancel: threading.Event | None = None, name="ToolLoop"): ...
    def run(self, task: str, system_prompt: str) -> LoopResult: ...
```

루프(설계 2단계):
1. `cancel.is_set()` → `cancelled`. `rounds >= max_rounds` → `max_rounds`.
2. (Task 11에서 handoff 훅 삽입 지점: `self._maybe_handoff()`)
3. `provider.complete(...)`. 예외 `ContextOverflowError` → (Task 11 전까지) `context_exhausted`. 기타 예외 → `error`.
4. assistant Message 추가. `finish=="length"` 이고 tool call 없음 → 복구 횟수 내면 user `"Continue exactly where you stopped."` 추가 후 다음 라운드.
5. tool call 없음 → `end_turn`, `final_text = completion.text`.
6. tool call은 `max_tool_calls_per_turn`까지만 실행; 초과분은 `ok=False, "skipped: too many tool calls in one turn"` 결과로 짝 채움.
7. 각 call: 취소됐으면 `ok=False,"cancelled"` 결과로 남은 짝 모두 채우고 종료. 레지스트리에 없으면 `unknown tool`. (Task 10에서 gate 검사 삽입.) 실행 → tool Message(tool_call_id=call.id). 이벤트 `tool_call`(pending) → `tool_update`(completed/failed).
8. 반복 감지: 직전 N개 call의 `(name, json.dumps(args, sort_keys=True))`가 같으면 결과 텍스트 앞에 `"[warning] Same call repeated {N} times. Try a different approach.\n"`.

불변식: 반환 시점 transcript의 모든 assistant tool call id에 대응하는 tool 메시지가 존재.

Tests (ScriptedProvider + 가짜 Tool): 도구 1회 호출 후 end_turn / 짝 보장(예외 도구, 미등록 도구, 초과 call, 취소 중간) / max_rounds / length 복구 후 성공, 복구 초과 시 종료 / 반복 경고 / 이벤트 순서.

---

## Phase 3 — 안전장치

### Task 10: 권한 게이트

**Files:** Create `core/tools/permission.py`, `config/permissions.yaml`(빈 덮어쓰기 예시). Modify `core/agents/tool_loop.py`. Test `tests/tools/test_permission.py`, `tests/agents/test_tool_loop_permission.py`.

```python
class Decision(Enum): ALLOW="allow"; DENY="deny"; ASK="ask"
class PermissionGate:
    def __init__(self, profile="workspace-write", overrides_path=None, interactive=False,
                 asker=None, audit_path=None): ...
    def check(self, call: ToolCall, tool: Tool) -> Decision     # 정책 판정만
    def authorize(self, call, tool) -> tuple[bool, str]         # ASK 처리 포함 최종 결과 + 감사 로그
```

- 프로필 표·shell 규칙은 설계 문서 3단계 그대로. 거부 패턴은 정규식 리스트(`\bsudo\b`, `rm\s+-rf\s+(/|~)(\s|$)`, `curl[^|]*\|\s*(ba)?sh`, `git\s+push`, `git\s+reset\s+--hard`, `>\s*/(?!dev/null)` 등). ASK: `pip3? install`, `npm (i|install)`, `pnpm add`, `brew install`, `\bcurl\b`, `\bwget\b`.
- overrides YAML: `{deny: [regex], ask: [regex], allow: [regex]}` — deny > ask > allow > 프로필 기본.
- ASK: `interactive=True`면 `asker(call) -> bool`(기본 `input()` y/n), 아니면 DENY. `asker`는 ACP에서 교체.
- 감사 로그 JSONL: `{ts, tool, args_preview(200자), decision, final}`.
- 루프: 실행 전 `gate.authorize`; 거부 시 `ok=False, "permission denied: <reason>"`, 이벤트 `permission_ask`(ASK일 때).

Tests: 프로필×도구 판정표, shell 패턴 표(parametrize), overrides 우선순위, 무인 ASK→DENY, 감사 로그 기록, 루프에서 거부 후 계속.

구현 메모 (Phase 3 완료):
- `authorize(call, tool) -> AuthResult(allowed, reason, decision)`. `decision`은 ASK 해소 전 정책 판정이다. 루프는 `decision is ASK`면 asker 응답 뒤 `permission_ask`(`id, name, args, reason, allowed`)를 낸다. 튜플을 돌려주는 게이트는 거부로 처리한다.
- `asker(call, reason) -> bool`. 예외는 거부다. 기본은 `console_asker`이고, 5C ACP가 `session/request_permission` asker로 바꾼다.
- 프로필: read-only는 `read_only` 도구만 허용한다. workspace-write는 `str_replace`와 shell 규칙을 따르고, 그 밖의 쓰기 도구는 ASK다. full은 모두 허용하지만 shell 거부 규칙은 남는다.
- shell 거부 규칙은 모든 프로필에 적용되고 overrides로 풀 수 없다. `rm`은 작업 디렉토리 밖 대상(절대경로, `~`, `$HOME`, `..`)을 모두 거부한다. overrides는 shell에만 적용되고, `allow`는 단순 명령(`; & | ` $( < >`·줄바꿈 없음)에만 쓰인다.
- `overrides_path`, `audit_path`의 기본값은 저장소의 `config/permissions.yaml`, `logs/permissions.jsonl`이다. `None`을 주면 끈다.

### Task 11: 컨텍스트 handoff

**Files:** Create `core/agents/handoff.py`. Modify `core/agents/tool_loop.py`. Test `tests/agents/test_handoff.py`.

```python
HANDOFF_THRESHOLD = 0.9; MAX_HANDOFFS = 5; SUMMARY_MAX_TOKENS = 1500; ORIGINAL_TASK_MAX_BYTES = 4096
def history_tokens(messages) -> int            # base.estimate_tokens 합 + tool_calls args 포함
def should_handoff(messages, max_context_tokens) -> bool
def summarize(provider, messages) -> str        # tools=[] 로 1회 호출, buzz HANDOFF_SYSTEM_PROMPT 번역본
def rebuild(system, original_task, summary, todos) -> list[Message]
def truncate_oldest(messages, max_context_tokens) -> list[Message]  # system+첫 user 유지, assistant/tool 짝 단위로 앞에서 제거
```

루프 연결: 매 라운드 전 `should_handoff`면 요약→rebuild, `handoffs+=1`, 이벤트 `handoff`. `ContextOverflowError` → 강제 handoff 후 같은 라운드 재시도. `handoffs >= MAX_HANDOFFS` → `truncate_oldest`; 그래도 overflow면 `context_exhausted`. 요약 호출 자체가 overflow면 `truncate_oldest` 후 재시도 1회.

Tests: 임계 판정 / rebuild 구조(원래 과제 4 KiB 절단, todo 포함) / truncate가 짝을 깨지 않음 / 루프에서 선제 handoff 발생 / overflow 후 복구 / 상한 소진 → context_exhausted.

구현 메모 (Phase 3 완료):
- 훅은 `ContextOutcome = "handoff" | "truncated" | None`을 돌려준다. `handoffs`에는 요약만 센다. 절단 횟수는 `LoopResult.truncations`에 따로 센다. 이벤트는 둘 다 `handoff`이고 `mode`가 `summary` 또는 `truncated`다.
- `should_handoff(messages, max_ctx, reserve_tokens)`: 예약분은 `max_output_tokens`와 도구 스키마다.
- overflow가 나면 `max_handoffs`(기본 5, `LoopConfig`)까지 강제 handoff를 한다. 그 뒤에는 라운드당 절단을 1회 한다(추정치가 틀렸으므로 절반 이하로 줄인다). 같은 라운드에 또 overflow가 나면 `context_exhausted`다. 요약 실패는 절단으로 대체한다.

---

## Phase 4 — 하네스 연결

### Task 12: SprintContract.verify_commands

**Files:** Modify `core/agents/planner.py`. Test `tests/test_planner.py`(추가).

- `verify_commands: List[str] = field(default_factory=list)`.
- 시스템 프롬프트에 `VERIFY:\n- <shell command that exits 0 when done>` 섹션 추가, `_parse`가 읽음(백틱 제거).

### Task 13: Worktree 관리

**Files:** Create `core/workspace.py`. Test `tests/test_workspace.py`.

```python
class NotAGitRepoError(ValueError): ...
@dataclass
class SprintWorkspace: repo: Path; path: Path; branch: str; base_sha: str
def create_workspace(repo: Path, sprint_id: str) -> SprintWorkspace   # repo/.soda-worktrees/<id>, branch soda/<id>; .soda-worktrees를 repo의 .git/info/exclude에 추가
def diff(ws) -> str             # worktree 안: git add -A -N 후 git diff base_sha (미추적 포함)
def diff_stat(ws) -> str
def commit_all(ws, message) -> str | None   # 통과 시 브랜치에 커밋
def discard(ws) -> None          # git worktree remove --force + git branch -D
```

Tests: 임시 git 레포(fixture)에서 생성/diff(신규 파일 포함)/commit/discard 후 브랜치·디렉토리 없음/git 아닌 경로 거부/원본 작업트리 불변.

### Task 14: 실측 센서 + diff 기반 판정

**Files:** Create `core/sensors.py`. Modify `core/agents/evaluator.py`. Tests `tests/test_sensors.py`, `tests/test_evaluator.py`(추가).

```python
@dataclass
class RealSensorReport: passed: bool; checks: list[tuple[str, bool, str]]   # (이름, 통과, 증거)
    def feedback(self, max_bytes=8192) -> str   # 실패 항목 증거, 끝부분 우선
def run_real_sensors(ws, contract, verify_commands, gate_shell_timeout=600) -> RealSensorReport
```

- 검사: (1) diff 비었으면 실패 (2) 각 verify 명령을 `ShellTool`로 worktree에서 실행 (3) diff의 `+` 줄에서 `contract.forbidden` 항목을 문자열 포함 검사(대소문자 무시, 5자 미만 항목은 건너뜀) (4) `FeedbackLoop(ws.path).run_sensors()` 중 `_check_python_syntax`만(다른 레포 구조 드리프트는 SODA 전용이므로 제외).
- `EvaluatorAgent.judge(contract, diff_text, sensor_report) -> TypedResult[EvaluationResult]`: 기존 프롬프트 형식, 입력을 diff(24k자 절단) + 센서 증거로. 기존 `sense()`는 유지(호환).

### Task 15: Generator·Harness 통합

**Files:** Modify `core/agents/generator.py`, `core/harness.py`, `core/config.py`, `core/journal.py`. Tests `tests/test_harness_loop.py`(신규), 기존 테스트 유지.

- `HarnessConfig` 추가 필드: `repo: Optional[str]=None`, `profile: str="workspace-write"`(검증), `max_rounds: int=30`, `interactive: bool=False`.
- `GeneratorAgent.generate_in(ws, contract, skill_md, guide, feedback, provider, gate, on_event) -> LoopResult`: 기존 프롬프트를 task로, 시스템 프롬프트에 "도구로 실제 파일을 수정하고 verify 명령을 직접 돌려 확인하라" 추가. 기존 `generate()` 유지.
- `Harness.run_sprint`: `config.repo`가 있으면 신규 경로 — `create_workspace` → Plan → Guide → [generate_in → run_real_sensors → (통과 시) judge] × retries → 통과면 `commit_all` 후 브랜치 유지, 실패면 `discard`. `repo`가 없으면 기존 경로 그대로(기존 테스트 보존). provider는 `core/llm`의 `provider_for(backend, model)` 팩토리.
- `SprintResult`에 `branch`, `diff_stat`, `loop: Optional[LoopResult]` 추가. Journal `record`에 선택 인자 `extra: dict | None`.
- 테스트: 임시 git 레포 + ScriptedProvider(Planner/Evaluator는 monkeypatch로 고정 응답)로 성공·실패 경로.

### Task 16: CLI·문서

**Files:** Modify `cli.py`, `AGENTS.md`, `README.md`. Test `tests/test_cli.py`.

- `run`에 `--repo`, `--profile`, `--backend`, `--model`, `--max-rounds`, `--interactive`. 결과 출력에 브랜치·diff stat·stop_reason.
- AGENTS.md: 디렉토리 구조에 `core/tools/`, `core/llm/`, `core/workspace.py`, `core/sensors.py`; LLM 호출 규칙 갱신; 하네스 4요소 표 갱신.

---

## Phase 5A — 스킬 manifest

### Task 17

**Files:** Create `core/skill_manifest.py`. Modify `core/skill_manager.py`, `cli.py`, 모든 `skills/**/config.yaml`. Tests `tests/test_skill_manifest.py`.

- pydantic `SkillManifest(id, name, version="1.0.0", category, description="", extends=None, profile="workspace-write", tools=None, verify=[], backend="lm_studio", mcp_servers=[])`, `extra="forbid"`(단 `author`는 허용 필드로 추가).
- `resolve(skill_id, index) -> ResolvedSkill(manifest, skill_md)`: extends 체인 병합(SKILL.md 부모→자식 연결, 스칼라 자식 우선, tools 교집합, 순환 감지).
- `cli.py skills validate`: 모든 스킬 검증, 오류 시 exit 1. pytest에서도 실제 `skills/` 전체 검증.
- 기존 스킬 8개 config.yaml에 id/profile/tools/verify 채움(android/code-review → read-only 등).

## Phase 5B — 워크플로

### Task 18

**Files:** Create `core/workflow/__init__.py`, `schema.py`, `expr.py`, `executor.py`, `workflows/*.yaml`. Modify `cli.py`, `jobs/config.yaml`(주석으로 이전 안내). Tests `tests/workflow/test_expr.py`, `test_executor.py`.

- `expr.py`: 토크나이저 + 재귀하강 파서. 리터럴(문자열·숫자·true/false), 경로(`steps.x.status`), `== != < > <= >=`, `and or not`, 괄호. 그 외 토큰은 `ExprError`. `eval` 금지.
- 템플릿 `{{ path }}` 치환(없으면 빈 문자열 + 경고).
- step 종류: `sprint`(Harness, 무인), `shell`(ShellTool + 무인 PermissionGate `full` 프로필, cwd=레포 루트), `notify`(텔레그램: `jobs/.env`의 토큰으로 requests POST; 테스트는 monkeypatch).
- 각 step 결과 `{status: done|failed|skipped, summary, output}`; 실패 시 이후 step은 `if:`가 없으면 skipped. 기록 `logs/workflows/<run-id>.jsonl`.
- `cli.py workflow run <id>` / `workflow list`. 기존 잡 4개를 `workflows/`로 이전(shell step 1개).

## Phase 5C — MCP / ACP

### Task 19: soda-mcp 서버

**Files:** Modify `requirements.txt`(`mcp>=1.0`). Create `core/protocols/__init__.py`, `core/protocols/mcp_server.py`, `bin/soda-mcp`. Test `tests/protocols/test_mcp_server.py`.

- `mcp` SDK의 저수준 `Server`로 `default_registry()` 도구 노출(list_tools/call_tool). cwd는 실행 디렉토리, 권한 프로필은 env `SODA_PROFILE`(기본 workspace-write, 무인).
- 테스트: `mcp` 클라이언트 stdio로 subprocess 띄워 list_tools·read_file 호출.

### Task 20: MCP 클라이언트

**Files:** Create `core/protocols/mcp_client.py`. Modify `core/agents/tool_loop.py`(레지스트리에 원격 도구 병합), `core/harness.py`. Test `tests/protocols/test_mcp_client.py`.

- `McpToolset(servers: list[{name, command, args, env}])`: 백그라운드 asyncio 스레드에서 stdio 세션 유지, 동기 `call(name, args, timeout)` 제공. 도구 이름 `server__tool`. env는 화이트리스트 + 명시값. 서버 프로세스 그룹 kill(종료·타임아웃). 타임아웃 서버는 dead 표시, 다음 호출 때 지연 재시작(지수 backoff, 최대 3회). 서버 16·도구 128 상한.
- `RemoteTool(Tool)` 어댑터로 레지스트리에 등록(권한: read_only=False → 프로필 규칙 적용).
- 테스트: Task 19의 soda-mcp를 원격 서버로 띄워 왕복.

### Task 21: soda-acp 서버

**Files:** Create `core/protocols/acp_server.py`, `bin/soda-acp`. Test `tests/protocols/test_acp_server.py`.

- JSON-RPC 2.0 줄 단위 stdio. reader 스레드 1, writer 스레드 1(큐), 세션당 prompt 스레드 1.
- `initialize` → `{protocolVersion:1, agentCapabilities:{loadSession:false, promptCapabilities:{image:false,audio:false,embeddedContext:false}, mcpCapabilities:{http:false,sse:false}}, agentInfo:{name:"soda-agent",version}}`.
- `session/new{cwd, mcpServers}` → `{sessionId}`. `session/prompt{sessionId, prompt:[{type:text}]}` → ToolLoopAgent 실행, `AgentEvent`를 `session/update`(`agent_message_chunk`, `tool_call`, `tool_call_update`)로 변환, 완료 시 `{stopReason: end_turn|max_turn_requests|cancelled|refusal}`. `session/cancel` → 해당 세션 cancel Event. 권한 ASK → `session/request_permission` 요청 후 응답 대기(타임아웃 120초 → DENY).
- 4 MiB 초과 프레임 → 연결 종료. 로그는 stderr. provider는 env `SODA_BACKEND`/`SODA_MODEL`; 테스트용 `SODA_SCRIPTED_PROVIDER=<json 파일>`로 ScriptedProvider 주입.
- 테스트: subprocess로 handshake → session/new → prompt(스크립트: read_file 1회 후 종료) → tool_call/tool_call_update/end_turn 순서 검증, cancel 검증.

---

## 마무리

- 전체 `python3 -m pytest tests/ -q` 통과.
- `python cli.py skills validate` 통과.
- LM Studio가 켜져 있으면 수동 스모크: 임시 레포에 "add() 함수와 테스트 추가" 스프린트.
- superpowers:finishing-a-development-branch.
