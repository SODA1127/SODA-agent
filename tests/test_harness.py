"""Tests for core.harness."""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

from core.harness import Harness, HarnessConfig, HarnessState, SprintResult


def test_sprint_result_defaults():
    r = SprintResult(goal="test", state=HarnessState.INIT)
    assert r.goal == "test"
    assert r.state == HarnessState.INIT


def test_sprint_result_full():
    r = SprintResult(goal="Build", state=HarnessState.DONE, implementation="x", attempts=2, log=["a"])
    assert r.goal == "Build"
    assert r.attempts == 2


def test_harness_state_enum():
    states = list(HarnessState)
    assert len(states) == 7


def test_harness_init():
    from core.skill_manager import SkillManager
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("android")
    if skill:
        harness = Harness(skill)
        assert harness.state == HarnessState.INIT


@pytest.fixture
def fake_skill(tmp_path):
    """Harness 는 skill.path 로 project_root 만 잡는다 — 그만 흉내낸다."""
    skill_md = tmp_path / "skills" / "fake" / "SKILL.md"
    skill_md.parent.mkdir(parents=True)
    skill_md.write_text("# fake skill\n")
    return SimpleNamespace(path=str(skill_md), skill_md="# fake skill\n", name="fake")


def test_config_backend_reaches_every_agent(fake_skill):
    """⚠️ config 로 지정한 백엔드가 세 에이전트에 실제로 꽂히는지.

    예전엔 self.backend 만 config 를 반영하고, 세 에이전트는 생성자 기본값
    'lm_studio' 를 받았다. Claude/Gemini 로 설정한 스프린트가 조용히
    localhost:1234 로 가고, LM Studio 가 꺼져 있으면 모든 단계가 에러 문자열을
    돌려주는데 로그에는 '설정된 백엔드를 무시했다' 는 말이 한 줄도 안 나왔다.
    """
    harness = Harness(fake_skill, config=HarnessConfig(backend="claude"))

    assert harness.backend == "claude"
    assert harness.planner.backend == "claude"
    assert harness.generator.backend == "claude"
    assert harness.evaluator.backend == "claude"


def test_backend_keyword_still_works_without_config(fake_skill):
    """config 를 안 주면 backend= 인자가 그대로 쓰여야 한다 (회귀 방지)."""
    harness = Harness(fake_skill, backend="gemini")

    assert harness.backend == "gemini"
    assert harness.planner.backend == "gemini"
    assert harness.generator.backend == "gemini"
    assert harness.evaluator.backend == "gemini"


def test_config_wins_over_backend_keyword(fake_skill):
    """둘 다 주면 config 가 이긴다 — self.backend 와 에이전트가 갈리지 않게."""
    harness = Harness(
        fake_skill, config=HarnessConfig(backend="claude"), backend="lm_studio"
    )

    assert harness.backend == "claude"
    assert harness.planner.backend == "claude"


if __name__ == "__main__":
    import traceback
    passed = 0
    failed = 0
    for name, obj in list(globals().items()):
        if name.startswith("test_") and callable(obj):
            try:
                obj()
                print(f"  OK {name}")
                passed += 1
            except Exception as e:
                print(f"  FAIL {name}: {e}")
                traceback.print_exc()
                failed += 1
    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
