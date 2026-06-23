"""Tests for core.harness."""
import sys
sys.path.insert(0, '/Users/leekijung/Documents/git/SODA-agent')

from core.harness import HarnessState, SprintResult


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
