# Runtime Token Budget Convention

## 규칙
OpenClaw direct chat, Telegram gateway, cron-triggered agent 실행처럼 매 턴 runtime context가 자동 주입되는 경로는 토큰 예산을 명시적으로 관리한다.

## 목표
- 전체 `conversation_context`를 매 턴 그대로 주입하지 않는다.
- 최근 핵심 발화, 현재 요청, 관련 memory/docs 검색 결과만 조합한다.
- RTK 또는 동등한 retrieval/token-kit 압축 경로를 우선 검토한다.
- 변경 전후 입력 토큰량과 실패율을 함께 기록한다.

## SODA-agent Daily Improvement 후보
자동 개선 분석은 다음 항목을 반복 후보로 고려한다.

- OpenClaw direct chat context 압축
- `conversation_context` 요약/검색 기반 주입
- memory/docs retrieval 품질 측정
- Telegram 대화 기준 token budget 회귀 측정
