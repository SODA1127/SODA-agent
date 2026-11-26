"""Tests for core.skill_manager."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from pathlib import Path

from core.skill_manager import SkillManager, Skill


def test_skill_manager_discover():
    sm = SkillManager()
    sm.discover_skills()
    skills = sm.list_skills()
    assert len(skills) > 0  # Should find at least one skill


def test_skill_manager_get_android_code_review():
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("code-review")
    assert skill is not None
    assert skill.name == "code-review"
    assert isinstance(skill.path, Path)


def test_skill_manager_get_web_frontend():
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("frontend")
    assert skill is not None
    assert skill.name == "frontend"


def test_skill_manager_get_unknown():
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("nonexistent")
    assert skill is None


def test_skill_loads_config():
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("code-review")
    if skill:
        assert isinstance(skill.config, dict)


def test_skill_loads_skill_md():
    sm = SkillManager()
    sm.discover_skills()
    skill = sm.get_skill("code-review")
    if skill:
        assert isinstance(skill.skill_md, str)
        assert len(skill.skill_md) > 0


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
