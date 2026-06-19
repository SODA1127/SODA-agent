# 001. LLM 백엔드: LM Studio (로컬)

## 결정
외부 클라우드 LLM API 대신 LM Studio 로컬 서버를 사용합니다.

## 이유
- 개인 코드/데이터의 외부 전송 없음 (프라이버시)
- API 비용 없음
- 오프라인 환경에서도 동작

## 포기한 대안
- OpenAI API: 비용 및 데이터 프라이버시 이슈
- Anthropic API: 동일한 이유

## 에이전트 지침
BaseAgent.api_base는 항상 http://localhost:1234/v1 을 사용한다.
