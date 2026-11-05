"""jobs/improvement/daily_improve.call_claude_cli — 구독 한도 판정.

⚠️ 회귀 테스트의 핵심: "session limit" 이라는 **문자열 리터럴이 이 저장소
   소스코드 안에 들어 있다.** 그래서 코딩 단계가 daily_improve.py 나
   reviewer.py 를 통째로 다시 써서 성공적으로 돌려주면, 그 응답 본문에
   마커가 섞여 있다. 예전엔 stdout+stderr 를 returncode 와 무관하게 검사해서
   멀쩡한 Sonnet 결과가 SubscriptionExhausted 로 분류돼 버려지고, 기본 모델
   재시도까지 건너뛴 채 Gemini/Qwen 으로 떨어졌다 — 피하려고 만든 저품질
   폴백으로 정확히 떨어지는 셈이었다.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "jobs" / "improvement"))

import daily_improve as di  # noqa: E402

MARKER = "session limit"


@pytest.fixture
def fake_claude(monkeypatch):
    """subprocess.run 을 가로채 claude CLI 응답을 흉내낸다."""

    def install(returncode: int, stdout: str = "", stderr: str = ""):
        def _run(*args, **kwargs):
            return subprocess.CompletedProcess(
                args[0] if args else [], returncode, stdout, stderr
            )

        monkeypatch.setattr(di.subprocess, "run", _run)

    return install


def test_successful_response_quoting_the_marker_is_not_quota_exhaustion(fake_claude):
    # 코딩 단계가 이 코드를 인용해 돌려준 **성공** 응답.
    body = f'if "{MARKER}" in stderr_text:\n    raise SubscriptionExhausted(...)'
    fake_claude(0, stdout=body)

    assert di.call_claude_cli("sys", "usr", "sonnet") == body


def test_real_quota_exhaustion_still_raises(fake_claude):
    fake_claude(1, stderr=f"Claude usage limit reached: {MARKER}")

    with pytest.raises(di.SubscriptionExhausted):
        di.call_claude_cli("sys", "usr", "sonnet")


def test_other_failures_raise_runtime_error_not_quota(fake_claude):
    fake_claude(2, stderr="command not found: claude")

    with pytest.raises(RuntimeError) as excinfo:
        di.call_claude_cli("sys", "usr", "sonnet")
    assert not isinstance(excinfo.value, di.SubscriptionExhausted)


def test_empty_success_response_is_an_error(fake_claude):
    fake_claude(0, stdout="   ")

    with pytest.raises(RuntimeError):
        di.call_claude_cli("sys", "usr", "sonnet")


def test_api_key_is_stripped_from_claude_env(monkeypatch):
    """종량 과금 키가 남아 있으면 구독 호출이 청구서가 된다."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-should-be-removed")
    seen = {}

    def _run(*args, **kwargs):
        seen.update(kwargs.get("env") or {})
        return subprocess.CompletedProcess(args[0] if args else [], 0, "ok", "")

    monkeypatch.setattr(di.subprocess, "run", _run)
    di.call_claude_cli("sys", "usr", "sonnet")

    assert "ANTHROPIC_API_KEY" not in seen
