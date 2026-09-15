"""core/utils/timeout.py 회귀 테스트.

2026-09-15 에 고친 두 버그를 박아 둔다. 둘 다 조용히 되돌아가기 쉬운 종류다.
"""

import logging
import time

import pytest

from core.utils.timeout import (
    Deadline,
    ToolTimeoutError,
    execution_timeout,
    with_timeout,
)


# ── execution_timeout ────────────────────────────────────────────────────────

def test_예산을_넘기면_예외를_던진다():
    with pytest.raises(ToolTimeoutError) as exc:
        with execution_timeout(1, label="테스트 작업"):
            time.sleep(1.2)
    assert "테스트 작업" in str(exc.value)


def test_예산_안에_끝나면_조용하다():
    with execution_timeout(5):
        time.sleep(0.01)


def test_원래_예외를_덮어쓰지_않는다():
    """⚠️ 예전 버그: finally 에서 무조건 던져 진짜 원인이 사라졌다.

    블록이 ValueError 로 죽고 마감도 넘겼을 때, 올라와야 하는 건 ValueError 다.
    타임아웃으로 둔갑하면 디버깅이 불가능해진다.
    """
    with pytest.raises(ValueError, match="진짜 원인"):
        with execution_timeout(1):
            time.sleep(1.2)
            raise ValueError("진짜 원인")


def test_마감_초과시_경고를_실시간으로_남긴다(caplog):
    """⚠️ 예전 버그: 감시 스레드가 만료돼도 아무것도 안 했다.

    초과 사실이 블록이 끝난 뒤에야 드러나면 진행 중에는 알 길이 없다.
    """
    with caplog.at_level(logging.WARNING):
        with pytest.raises(ToolTimeoutError):
            with execution_timeout(1, label="감시대상"):
                time.sleep(1.4)
    assert any("감시대상" in r.getMessage() for r in caplog.records)


def test_0이하_예산은_무제한():
    with execution_timeout(0) as deadline:
        time.sleep(0.05)
        assert not deadline.expired


# ── Deadline (협조적 취소) ───────────────────────────────────────────────────

def test_deadline_으로_루프를_스스로_끊는다():
    """파이썬은 선점이 안 되므로, 실제로 멈추려면 안에서 물어봐야 한다.

    빠져나온 뒤에도 ToolTimeoutError 는 올라온다 — 예산을 넘긴 건 사실이므로
    호출부가 그걸 알아야 한다. 협조적 취소의 이득은 **남은 일을 안 하는 것**이지
    예외를 없애는 게 아니다.
    """
    처리 = 0
    with pytest.raises(ToolTimeoutError):
        with execution_timeout(1, label="루프") as deadline:
            for _ in range(100):
                if deadline.expired:
                    break
                time.sleep(0.05)
                처리 += 1
    assert 처리 < 100, "마감을 보고 중간에 빠져나왔어야 한다"
    assert 처리 > 5, "너무 일찍 끊겼다 — 예산만큼은 돌았어야 한다"


def test_deadline_check_는_초과시_즉시_던진다():
    d = Deadline(seconds=0.05, label="x")
    d.check()          # 아직 여유 있음 — 조용해야 한다
    time.sleep(0.1)
    with pytest.raises(ToolTimeoutError):
        d.check()


def test_deadline_remaining_은_음수가_안_된다():
    d = Deadline(seconds=0.01, label="x")
    time.sleep(0.05)
    assert d.remaining == 0.0


# ── with_timeout (진짜 강제 중단) ────────────────────────────────────────────

def test_with_timeout_은_실제로_끊는다():
    @with_timeout(1)
    def 느린작업():
        time.sleep(5)
        return "끝"

    t0 = time.monotonic()
    with pytest.raises(ToolTimeoutError):
        느린작업()
    # execution_timeout 과 달리 5초를 기다리지 않는다.
    assert time.monotonic() - t0 < 3


def test_with_timeout_은_정상_반환값을_보존한다():
    @with_timeout(5)
    def 빠른작업():
        return 42

    assert 빠른작업() == 42
