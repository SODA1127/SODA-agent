"""Tests for core.reviewer — 리뷰 판정(merge gate) 로직."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from core.reviewer import GemmaReviewer, Qwen38Reviewer


def test_legacy_alias_points_to_qwen_reviewer():
    assert GemmaReviewer is Qwen38Reviewer


def test_default_backend_is_qwen38():
    reviewer = Qwen38Reviewer(Path("."))
    assert reviewer.model == "mtplx-qwen38-27b-optimized-speed"
    assert "8008" in reviewer.api_url


@pytest.mark.parametrize(
    "review",
    [
        "APPROVED",
        "  APPROVED  ",
        "**APPROVED**",
        "APPROVED.",
        "approved",
    ],
)
def test_approved_verdicts(review):
    assert Qwen38Reviewer.is_approved(review) is True


@pytest.mark.parametrize(
    "review",
    [
        "NOT APPROVED",
        "NOT APPROVED: missing tests",
        "CONDITIONALLY NOT APPROVED",
        "BLOCKER\n- File & Line/Range: x.py:1\n- Problem: NameError",
        "- File & Line/Range: x.py:1\n- Problem: style nit",
        "",
    ],
)
def test_rejected_verdicts(review):
    assert Qwen38Reviewer.is_approved(review) is False


def test_blocker_anywhere_rejects_even_after_approved_line():
    # 승인 줄이 먼저 나와도 BLOCKER 가 선언됐으면 반려한다.
    review = "APPROVED\n\nBLOCKER\n- Problem: actually this crashes"
    assert Qwen38Reviewer.is_approved(review) is False


def test_trailing_approved_does_not_count():
    # 첫 줄이 아닌 곳의 APPROVED 는 승인이 아니다 (모델의 장황한 총평 방지).
    assert Qwen38Reviewer.is_approved("Looks fine overall.\nAPPROVED") is False


@pytest.mark.parametrize(
    "review",
    [
        "[Review 불가] 센서 실행이 실패했습니다: boom",
        "[Feedback Fallback — Qwen 3.8 불가]\n- Test suite failed",
    ],
)
def test_fallback_strings_are_fail_closed(review):
    # ⚠️ BLOCKER 라는 단어가 없다고 통과시키면 리뷰가 안 됐는데 승인이 된다.
    assert Qwen38Reviewer.is_approved(review) is False


def test_empty_diff_short_circuits_to_approved():
    reviewer = Qwen38Reviewer(Path("."))
    assert reviewer.review_code("") == "APPROVED"


def test_system_prompt_declares_blocker_only_gate():
    import inspect

    source = inspect.getsource(Qwen38Reviewer.review_code)
    assert "BLOCKER" in source
    assert "When in doubt, approve" in source
