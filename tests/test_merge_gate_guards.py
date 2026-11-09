"""2026-11-09 에 파이프라인이 적용한 5건의 회귀 테스트.

⚠️ 파이프라인은 `git_commit_push(title, item['file'])` 로 **대상 파일 하나만**
   커밋하므로 테스트 파일을 구조적으로 같이 올릴 수 없다. 적용된 항목의 핵심
   동작은 사람이 테스트로 묶어 둬야 다음 재작성에서 조용히 사라지지 않는다.

여기 있는 다섯 개는 전부 **조용한 실패**를 막는 장치다. 깨져도 에러가 안 나고
"정상 동작"처럼 보이기 때문에, 테스트가 유일한 경보기다.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "jobs" / "improvement"))

from core.reviewer import Qwen38Reviewer  # noqa: E402


def _git(cwd, *args):
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True)


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", ".")
    _git(tmp_path, "config", "user.email", "t@example.com")
    _git(tmp_path, "config", "user.name", "t")
    (tmp_path / "tracked.py").write_text("x = 1\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-qm", "init")
    return tmp_path


# ── 3번: git diff 실패를 '변경 없음' 으로 읽지 않는다 ─────────────────────────


def test_git_diff_failure_returns_none_not_empty(tmp_path):
    """git 이 실패하면 '' 이 아니라 None 이어야 한다.

    '' 로 돌려주면 _improve_loop 가 "이번 시도가 아무것도 안 바꿨다" 로 읽고
    승인(True)한다 — 무엇이 바뀌었는지 모르는 채 커밋·푸시까지 간다.
    """
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()

    assert Qwen38Reviewer(not_a_repo).get_git_diff() is None


def test_real_no_change_still_returns_empty_string(repo):
    """진짜로 차이가 없을 때는 None 이 아니라 '' 여야 한다 — 둘을 섞으면 안 된다."""
    assert Qwen38Reviewer(repo).get_git_diff("never_touched.py") == ""


def test_improve_loop_does_not_approve_when_git_diff_fails(tmp_path, monkeypatch):
    """git diff 가 실패하면 승인되지 않아야 한다(= 롤백 경로로 간다)."""
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    reviewer = Qwen38Reviewer(not_a_repo)
    # 리뷰 자체는 통과시켜 둔다 — 그래도 diff 실패만으로 반려돼야 한다.
    monkeypatch.setattr(reviewer, "review_code", lambda diff: "APPROVED")

    approved = reviewer.recursive_improve(
        {"title": "t", "file": "x.py", "description": "d"},
        "snapshot",
        lambda item, snap: True,
        max_attempts=1,
    )

    assert approved is False


# ── 1번: 리뷰 없이 커밋하지 않는다 ───────────────────────────────────────────


def test_carry_out_does_not_commit_when_reviewer_raises(monkeypatch):
    """recursive_improve 가 예외를 던지면 커밋·푸시가 일어나선 안 된다.

    예전엔 모든 예외를 '로더 오류' 로 잡아 implement_improvement 를 다시 돌리고
    곧장 커밋했다. call_claude 는 모든 백엔드가 실패하면 RuntimeError 를 던지므로,
    **시스템이 가장 불안정할 때** 리뷰 없는 결과가 origin/main 으로 갔다.
    """
    import daily_improve as di

    pushed = []
    monkeypatch.setattr(di, "git_commit_push", lambda t, f: pushed.append((t, f)) or True)
    monkeypatch.setattr(di, "write_journal", lambda *a, **k: None)
    monkeypatch.setattr(di, "send_telegram", lambda *a, **k: None)
    monkeypatch.setattr(di, "ledger_record", lambda *a, **k: None)

    class Boom:
        def __init__(self, *a, **k):
            pass

        def recursive_improve(self, *a, **k):
            raise RuntimeError("모든 백엔드 실패")

    import core.reviewer as rv
    monkeypatch.setattr(rv, "Qwen38Reviewer", Boom)

    ok = di._carry_out({"title": "t", "file": "x.py", "description": "d"}, [], "snap")

    assert ok is False
    assert pushed == [], f"리뷰 없이 커밋됐다: {pushed}"


# ── 5번: 개선한 파일만 커밋한다 ──────────────────────────────────────────────


def test_commit_is_scoped_to_the_target_path(monkeypatch):
    """`git commit` 이 인덱스 전체가 아니라 대상 경로만 커밋해야 한다.

    이 저장소에는 늘 다른 작업의 변경이 깔려 있다. 누가 staged 해 둔 게 있으면
    'improve:' 커밋에 같이 쓸려 들어가 리뷰어가 본 적 없는 코드가 푸시된다.
    """
    import daily_improve as di

    seen = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(di.subprocess, "run", fake_run)
    di.git_commit_push("improve: something", "core/target.py")

    commit = next(c for c in seen if "commit" in c)
    assert "--" in commit, f"경로 제한(--)이 없다: {commit}"
    assert commit[commit.index("--") + 1:] == ["core/target.py"]


def test_push_has_a_timeout(monkeypatch):
    """push 에 타임아웃이 있어야 한다. 없으면 크론 상한까지 붙잡혀 있는다."""
    import daily_improve as di

    pushes = []

    def fake_run(cmd, **kwargs):
        if "push" in cmd:
            pushes.append(kwargs.get("timeout"))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(di.subprocess, "run", fake_run)
    di.git_commit_push("improve: something", "core/target.py")

    assert pushes and pushes[0] is not None, "git push 에 timeout 이 없다"


# ── 2번: Harness.project_root 가 저장소 루트여야 한다 ────────────────────────


def test_harness_project_root_is_repo_root_for_nested_skill(tmp_path):
    """중첩 스킬(skills/android/code-review)에서도 project_root 가 저장소 루트.

    예전엔 skill.path.parent.parent 라서 중첩 스킬의 기준 경로가 skills/<cat>/
    으로 잡혔다. KnowledgeRepository·FeedbackLoop·Journal 이 전부 거길 보니
    planner 가 ADR·실패기록·컨벤션을 하나도 못 받는데 **에러는 안 났다.**
    """
    from core.harness import Harness, HarnessConfig

    nested = tmp_path / "skills" / "android" / "code-review"
    nested.mkdir(parents=True)
    skill = SimpleNamespace(path=str(nested / "SKILL.md"), skill_md="#", name="x")

    harness = Harness(skill, config=HarnessConfig(backend="claude"))

    assert harness.project_root == ROOT


# ── 4번: 평가 응답에 RESULT 가 없으면 실패로 ─────────────────────────────────


def test_sense_fails_when_response_has_no_result_line(monkeypatch):
    """백엔드 장애를 'Score 0 / Passed False' 라는 정상 평가로 읽으면 안 된다."""
    from core.agents.evaluator import EvaluatorAgent
    from core.agents.planner import SprintContract

    agent = EvaluatorAgent(backend="lm_studio")
    contract = SprintContract(goal="g", success_criteria=["c"])
    # BaseAgent.execute 는 예외를 던지지 않고 **에러 문자열을 돌려준다.**
    # 그래서 백엔드 장애가 평가 결과처럼 보인다 — 그게 이 가드의 존재 이유다.
    monkeypatch.setattr(
        agent, "execute", lambda *a, **k: "[Evaluator] lm_studio error: Connection refused"
    )

    result = agent.sense(contract, "code")

    assert result.is_ok() is False
