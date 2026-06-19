# AGENTS.md — SODA-agent 지시 문서

## 프로젝트 개요
SODA-agent는 하네스 엔지니어링 기반의 멀티 에이전트 프레임워크입니다.
LM Studio(로컬 LLM)를 백엔드로 사용하며, 스킬 시스템으로 도메인별 전문 에이전트를 지원합니다.

## 디렉토리 구조
```
soda-agent/
├── AGENTS.md              ← 지시 문서 (이 파일)
├── core/
│   ├── agents/
│   │   ├── base.py        ← BaseAgent (수정 금지 — 상속만 사용)
│   │   ├── planner.py     ← PlannerAgent + SprintContract
│   │   ├── generator.py   ← GeneratorAgent
│   │   └── evaluator.py   ← EvaluatorAgent + EvaluationResult
│   ├── harness.py         ← Harness 상태 머신 (HarnessState, SprintResult)
│   ├── feedback.py        ← FeedbackLoop — Guide + Sensor
│   ├── knowledge.py       ← KnowledgeRepository
│   └── skill_manager.py   ← SkillManager + Skill
├── skills/                ← 도메인별 스킬 (SKILL.md + config.yaml)
│   ├── android/
│   ├── ios/
│   ├── web/
│   ├── devops/
│   ├── general/
│   └── tools/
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
- 새 스킬: `skills/<category>/<name>/SKILL.md` + `config.yaml` 필수
- 새 도구 스크립트: `tools/` 에 배치

## 절대 금지
- `core/agents/base.py` 직접 수정 금지 — 상속으로 확장할 것
- `temp_`, `_new`, `_old`, `_backup`, `_fix` 접두/접미사 파일 생성 금지
- `print()` 대신 `self._log_print()` 또는 Python `logging` 사용
- LM Studio API 외 외부 LLM 직접 호출 금지 (BaseAgent.execute 사용)

## 하네스 4요소 매핑

| 요소 | 구현 위치 |
|------|-----------|
| 지시 문서 | `AGENTS.md`, `skills/*/SKILL.md` |
| 아키텍처 제약 | `core/feedback.py` → `_check_structure_drift`, `_check_doc_drift` |
| 피드백 루프 (Guide) | `core/agents/evaluator.py` → `EvaluatorAgent.guide()` |
| 피드백 루프 (Sensor) | `core/feedback.py` → `FeedbackLoop.run_sensors()` |
| 지식 저장소 | `core/knowledge.py`, `docs/` |

## 참고 문서
작업 전 반드시 확인하세요:
- 기술 결정: `docs/decisions/` — 왜 이 구조인지 이유
- 실패 기록: `docs/failures/` — 시도하면 안 되는 방법
- 컨벤션: `docs/conventions/` — 코딩 규칙 상세

## 테스트
- 테스트 파일: `tests/` 디렉토리
- 실행: `python3 -m pytest tests/ -v`
- 새 기능에는 반드시 테스트 추가
