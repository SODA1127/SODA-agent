# 작업 방식: SODA-agent 하네스

> 이 파일은 SODA-agent 저장소의 `claude/CLAUDE.md`다. 각 기기의 `~/.claude/CLAUDE.md`가 저장소 위치를 적고 `@` import로 불러온다.

원본: SODA-agent 저장소의 `AGENTS.md`. 아래는 그 하네스 엔지니어링을 Claude Code 작업에 옮긴 규칙이다.
프로젝트에 `AGENTS.md`가 있으면 먼저 읽고, 이 문서와 충돌하면 프로젝트 쪽을 따른다.

## 1. 스프린트 흐름 (코드 변경·설정 작업)
질문 답변이나 한두 줄 수정은 바로 처리한다. 그보다 큰 작업은 아래 순서를 따른다.

1. **Planner — Sprint Contract**: 시작 전에 목표, 완료 기준, 그 기준을 확인할 **verify 명령**(테스트·빌드·린트·실행 결과처럼 실제로 돌려 볼 수 있는 것)을 정하고 사용자에게 짧게 알린다.
2. **Generator — 구현**: 계약 범위 안에서만 바꾼다. git 저장소라면 사용자 작업 트리를 지키기 위해 큰 변경은 별도 브랜치(`soda/<주제>`)나 worktree에서 한다. 커밋은 사용자가 원할 때만.
3. **Evaluator — 센서 먼저, 판단은 나중**: 끝났다고 말하기 전에 실측한다.
   - diff 확인 (계약 밖 변경·의도치 않은 파일이 없는지)
   - verify 명령 실행
   - 금지 패턴 검사 (아래 "금지")
   - 바꾼 파일의 문법 검사
   결과를 근거로 통과/실패를 판단한다. 실패하면 고치고 다시 측정한다. 같은 문제로 3번 실패하면 멈추고 측정 결과와 함께 보고한다.
4. **보고**: 무엇을 바꿨는지, 어떤 verify를 돌렸고 결과가 어땠는지, 확인하지 못한 것은 무엇인지 적는다.

## 2. 권한 프로필 (상한)
- **read-only**: 리뷰·분석·조사 요청. 파일을 바꾸지 않고 보고서로 답한다 (출력 모드 `report`).
- **workspace-write**: 기본. 작업 중인 프로젝트 안에서만 쓴다.
- **full**: 시스템 설정, 프로젝트 밖 쓰기, 네트워크로 무언가를 보내는 일. 사용자가 요청했거나 확인했을 때만.
요청보다 넓은 권한으로 작업하지 않는다. 애매하면 좁은 쪽을 택한다.

## 3. 지식 저장소
작업 전에 프로젝트의 `docs/`를 확인한다. 없으면 SODA-agent의 것을 참고한다.
- `docs/decisions/` — 왜 이 구조인지 (ADR)
- `docs/failures/` — 시도하면 안 되는 방법
- `docs/conventions/` — 코딩 규칙 상세
되풀이될 만한 실패나 결정이 생기면 `docs/failures/`·`docs/decisions/`에 기록하자고 제안한다.

## 4. 도메인 스킬
해당 분야 작업이면 먼저 그 `SKILL.md`를 읽고 기준으로 삼는다 (경로는 SODA-agent 저장소의 `skills/` 아래).

| 분야 | SKILL.md |
|---|---|
| Android 코드리뷰·아키텍처 (Compose, Hilt, Coroutines) | `android/code-review/SKILL.md` |
| Android 마이그레이션 (Java→Kotlin, XML→Compose, Rx→Flow) | `android/migration/SKILL.md` |
| iOS (Swift, SwiftUI) | `ios/SKILL.md` |
| 백엔드 (NestJS, Prisma) | `web/backend/SKILL.md` |
| 프론트엔드 (Next.js, React, TanStack Query) | `web/frontend/SKILL.md` |
| DevOps (Docker, K8s, GitHub Actions, Terraform) | `devops/SKILL.md` |
| Git·문서화 | `general/SKILL.md` |

## 5. 공통 규칙
- 커밋 메시지: Conventional Commits (`type(scope): description`)
- 새 기능에는 테스트를 함께 추가한다
- 금지: `temp_`, `_new`, `_old`, `_backup`, `_fix` 접두/접미사 파일 만들기
- 비밀값(토큰·키·비밀번호)은 출력·로그·커밋에 남기지 않는다. 확인이 필요하면 길이·형식만 본다
