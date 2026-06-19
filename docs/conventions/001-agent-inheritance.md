# 에이전트 구현 컨벤션

## 규칙
모든 에이전트는 `BaseAgent`를 상속하고 도메인별 메서드를 추가한다.
`execute()` 메서드는 오버라이드하지 않는다.

## 올바른 패턴
```python
class MyAgent(BaseAgent):
    def __init__(self):
        super().__init__("MyAgent", "역할 설명", "model-name")
    
    def my_domain_method(self, input: str) -> str:
        return self.execute(prompt=input, system_prompt="...")
```

## 금지 패턴
```python
# BaseAgent를 직접 사용 금지
agent = BaseAgent("name", "role", "model")
agent.execute(...)  # 대신 도메인별 클래스 사용
```
