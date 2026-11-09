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


@pytest.mark.parametrize(
    "review",
    [
        # ⚠️ 2026-11-09 실측: 리뷰어가 "없다" 고 말한 문장이 선언으로 읽혀
        #    멀쩡한 변경이 반려됐다. 구현+리뷰 한 사이클을 헛쓴다.
        "I've checked the diff and found no blocker.",
        "No blockers found.",
        "There are no remaining blockers.",
        "The diff is free of blockers.",
        "I didn't find any blockers.",
        "Zero blockers.",
        "This is not a blocker.",
        "I see no critical blockers here.",
    ],
)
def test_negated_blocker_mention_is_not_a_declaration(review):
    from core.reviewer import _has_unnegated_blocker

    assert _has_unnegated_blocker(review) is False


@pytest.mark.parametrize(
    "review",
    [
        "BLOCKER",
        "BLOCKER\n- Problem: NameError",
        "**BLOCKER**",
        "This is a BLOCKER: the file is truncated.",
        "I found a blocker in get_git_diff.",
        "There are 2 blockers.",
        # 한 문장에서 없다고 해도 **다른 문장에 선언이 있으면** 반려다.
        "No blockers in file A. BLOCKER in file B.",
    ],
)
def test_unnegated_blocker_still_rejects(review):
    from core.reviewer import _has_unnegated_blocker

    assert _has_unnegated_blocker(review) is True


def test_blocker_anywhere_rejects_even_after_approved_line():
    # 승인 줄이 먼저 나와도 BLOCKER 가 선언됐으면 반려한다.
    review = "APPROVED\n\nBLOCKER\n- Problem: actually this crashes"
    assert Qwen38Reviewer.is_approved(review) is False


@pytest.mark.parametrize(
    "review",
    [
        # 판정만 있는 경우
        "APPROVED",
        # 판정 먼저, 설명 나중 — 예전에도 통과했다. 깨지면 안 된다.
        "APPROVED\n\nNo blockers found.",
        # 서두 먼저, 판정 나중 — 2026-11-09 실측 형태. 예전엔 반려됐다.
        "I've checked the diff and found no blocker.\n\nAPPROVED",
        "Looks fine overall.\nAPPROVED",
    ],
)
def test_standalone_approved_line_counts_regardless_of_position(review):
    """승인 줄의 **위치**는 따지지 않는다.

    ⚠️ 예전 규칙은 "첫 비어 있지 않은 줄이 APPROVED" 였다. 리뷰 모델이 판정 앞에
       서두를 붙이는 습관이 있어서 멀쩡한 변경이 반려되고 사이클을 헛썼다.
       반대로 "마지막 줄" 로 바꾸면 판정을 먼저 쓰는 형태가 깨진다. 그래서
       위치를 보지 않는다.
    """
    assert Qwen38Reviewer.is_approved(review) is True


@pytest.mark.parametrize(
    "review",
    [
        # 문장 안에 묻힌 APPROVED 는 승인이 아니다 — 독립된 줄이어야 한다.
        "I would say APPROVED but there is a problem.",
        "Not sure. Maybe APPROVED later.",
        "The author marked it APPROVED in the PR description.",
        # 승인 줄이 있어도 BLOCKER 가 선언됐으면 반려 (앞단 검사가 막는다).
        "APPROVED\n\nBLOCKER\n- Problem: actually this crashes",
        # NOT APPROVED 는 APPROVED 줄과 함께 와도 반려다.
        "NOT APPROVED\n\nAPPROVED",
    ],
)
def test_approved_must_be_its_own_line_and_unopposed(review):
    """위치를 안 보는 게 **느슨해진 것은 아니다**는 걸 고정한다."""
    assert Qwen38Reviewer.is_approved(review) is False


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


# --- get_git_diff: 머지 게이트가 볼 변경을 제대로 모으는지 -------------------


def _scratch_repo(tmp_path: Path) -> Path:
    import subprocess

    def git(*args):
        subprocess.run(
            ["git", *args], cwd=str(tmp_path),
            check=True, capture_output=True, text=True,
        )

    git("init", "-q", ".")
    git("config", "user.email", "test@example.com")
    git("config", "user.name", "test")
    (tmp_path / "tracked.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")
    return tmp_path


def test_untracked_new_file_appears_in_diff(tmp_path):
    """⚠️ 머지 게이트 우회 회귀 테스트.

    `git diff HEAD` 는 untracked 파일을 안 보여준다. 신규 파일을 만드는 개선
    항목은 diff 가 비어서 _improve_loop 가 '이미 깨끗함' 으로 True 를 리턴하고,
    리뷰를 한 번도 안 거친 채 커밋·푸시됐다.
    """
    repo = _scratch_repo(tmp_path)
    (repo / "brand_new.py").write_text("def added(): pass\n")

    diff = Qwen38Reviewer(repo).get_git_diff()
    assert "brand_new.py" in diff
    assert "def added()" in diff


def test_diff_scoped_to_path_excludes_unrelated_wip(tmp_path):
    repo = _scratch_repo(tmp_path)
    (repo / "target.py").write_text("def target(): pass\n")
    (repo / "unrelated_wip.py").write_text("half_finished = True\n")
    (repo / "tracked.py").write_text("x = 1\ny = 2\n")

    diff = Qwen38Reviewer(repo).get_git_diff("target.py")
    assert "def target()" in diff
    assert "unrelated_wip" not in diff
    assert "tracked.py" not in diff


def test_scoped_diff_is_empty_when_target_untouched(tmp_path):
    """구현이 대상 파일을 안 바꿨으면 빈 diff 여야 한다.

    예전엔 남아 있던 WIP 가 리뷰를 통과해 이번 변경인 것처럼 승인됐다.
    """
    repo = _scratch_repo(tmp_path)
    (repo / "unrelated_wip.py").write_text("half_finished = True\n")

    assert Qwen38Reviewer(repo).get_git_diff("never_touched.py") == ""
