"""core.reviewer 롤백 — 반려된 개선이 저장소에 아무것도 남기지 않는지.

⚠️ 어제(2026-11-05, 0a7e0cb) 머지 게이트가 untracked 파일을 세도록 고치면서
   **비대칭**이 생겼다. 리뷰는 신규 파일을 보는데 롤백은 못 봤다
   (`_rollback_worktree` 도 `git diff HEAD` 만 쓴다). 그래서 신규 파일을 만든
   항목이 반려되면 "롤백했다" 고 보고하면서 파일이 작업트리에 남았다 —
   리뷰가 거부한 코드가 저장소에 눌러앉는 것으로, 어제 닫은 우회의 거울상이다.
"""
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.reviewer import Qwen38Reviewer  # noqa: E402


@pytest.fixture
def repo(tmp_path):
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


@pytest.fixture
def rejecting_reviewer(repo, monkeypatch):
    """리뷰가 무조건 BLOCKER 를 내는 리뷰어 — 네트워크는 타지 않는다."""
    reviewer = Qwen38Reviewer(repo)
    monkeypatch.setattr(
        reviewer, "review_code",
        lambda diff: "BLOCKER\n- Problem: 테스트가 의도적으로 반려한다",
    )
    return reviewer


def test_rejected_new_file_is_removed(rejecting_reviewer, repo):
    item = {"title": "신규 파일 생성", "file": "brand_new.py", "description": "d"}
    created = repo / "brand_new.py"

    def implement(_item, _snapshot):
        created.write_text("def added(): pass\n")
        return True

    approved = rejecting_reviewer.recursive_improve(
        item, "snapshot", implement, max_attempts=1
    )

    assert approved is False
    assert not created.exists(), "반려된 신규 파일이 작업트리에 남았다"


def test_rejected_edit_to_existing_file_is_restored(rejecting_reviewer, repo):
    item = {"title": "기존 파일 수정", "file": "tracked.py", "description": "d"}
    tracked = repo / "tracked.py"

    def implement(_item, _snapshot):
        tracked.write_text("x = 1\ny = 999\n")
        return True

    approved = rejecting_reviewer.recursive_improve(
        item, "snapshot", implement, max_attempts=1
    )

    assert approved is False
    # 있던 파일은 지우지 말고 원래 내용으로 되돌려야 한다.
    assert tracked.exists()
    assert tracked.read_text() == "x = 1\n"


def test_approved_new_file_is_kept(rejecting_reviewer, repo, monkeypatch):
    """승인되면 신규 파일은 남아야 한다 — 롤백이 과하게 돌지 않는지."""
    monkeypatch.setattr(rejecting_reviewer, "review_code", lambda diff: "APPROVED")
    item = {"title": "신규 파일 생성", "file": "keep_me.py", "description": "d"}
    created = repo / "keep_me.py"

    def implement(_item, _snapshot):
        created.write_text("def added(): pass\n")
        return True

    approved = rejecting_reviewer.recursive_improve(
        item, "snapshot", implement, max_attempts=1
    )

    assert approved is True
    assert created.exists()


def test_unrelated_untracked_file_survives_rollback(rejecting_reviewer, repo):
    """일지(docs/journal/*.md) 같은 무관한 untracked 파일은 건드리지 않는다."""
    journal = repo / "docs" / "journal" / "2026-11-06.md"
    journal.parent.mkdir(parents=True)
    journal.write_text("# 일지\n")

    item = {"title": "신규 파일 생성", "file": "brand_new.py", "description": "d"}

    def implement(_item, _snapshot):
        (repo / "brand_new.py").write_text("def added(): pass\n")
        return True

    rejecting_reviewer.recursive_improve(item, "snapshot", implement, max_attempts=1)

    assert journal.exists(), "무관한 untracked 파일이 롤백에 휩쓸렸다"


def test_rollback_patch_is_not_left_in_tmp(rejecting_reviewer, repo):
    """`NamedTemporaryFile(delete=False)` 로 쓴 복원 패치를 지우는지."""
    import tempfile

    tracked = repo / "tracked.py"
    tracked.write_text("x = 1\nwip = True\n")  # 실행 전부터 더러운 작업트리

    created = []
    real = tempfile.NamedTemporaryFile

    def spy(*args, **kwargs):
        fh = real(*args, **kwargs)
        if kwargs.get("suffix") == ".patch":
            created.append(fh.name)
        return fh

    item = {"title": "기존 파일 수정", "file": "tracked.py", "description": "d"}

    def implement(_item, _snapshot):
        tracked.write_text("x = 1\nwip = True\nmore = 1\n")
        return True

    # reviewer 는 함수 안에서 `import tempfile` 하므로 stdlib 모듈을 직접 바꾼다.
    orig = tempfile.NamedTemporaryFile
    tempfile.NamedTemporaryFile = spy
    try:
        rejecting_reviewer.recursive_improve(
            item, "snapshot", implement, max_attempts=1
        )
    finally:
        tempfile.NamedTemporaryFile = orig

    assert created, "복원 패치가 아예 안 만들어졌다 — 테스트 전제가 깨졌다"
    for name in created:
        assert not Path(name).exists(), f"/tmp 에 패치가 남았다: {name}"
