"""Tests for core.agents.planner."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agents.planner import SprintContract


def test_contract_defaults():
    c = SprintContract(goal="test goal")
    assert c.goal == "test goal"
    assert c.status == "draft"


def test_contract_full():
    c = SprintContract(goal="X", steps=["a", "b"], success_criteria=["C1"], forbidden=["F1"])
    assert c.goal == "X"
    assert c.steps == ["a", "b"]


def test_contract_status_change():
    c = SprintContract(goal="test")
    assert c.status == "draft"
    c.status = "active"
    assert c.status == "active"



def test_contract_verify_commands_default_empty():
    assert SprintContract(goal="x").verify_commands == []


def test_parse_verify_section_strips_backticks():
    from core.agents.planner import PlannerAgent
    text = (
        "STEPS:\n1. edit add()\n\n"
        "SUCCESS_CRITERIA:\n- tests pass\n\n"
        "FORBIDDEN:\n- skip tests\n\n"
        "VERIFY:\n- `python3 -m pytest -q`\n- ```make test```\n- `` \n"
    )
    c = PlannerAgent()._parse("g", text)
    assert c.steps == ["edit add()"]
    assert c.success_criteria == ["tests pass"]
    assert c.forbidden == ["skip tests"]
    assert c.verify_commands == ["python3 -m pytest -q", "make test"]


def test_parse_verify_keeps_leading_dot_slash_and_digits():
    from core.agents.planner import PlannerAgent
    c = PlannerAgent()._parse("g", "VERIFY:\n- ./gradlew test\n1. 2to3 --help\n")
    assert c.verify_commands == ["./gradlew test", "2to3 --help"]


def test_plan_prompt_asks_for_verify(monkeypatch):
    from core.agents.planner import PlannerAgent
    seen = {}

    def fake_execute(self, prompt, system_prompt=""):
        seen["system"] = system_prompt
        return "STEPS:\n1. a\nVERIFY:\n- pytest -q\n"

    monkeypatch.setattr(PlannerAgent, "execute", fake_execute)
    c = PlannerAgent().plan("g", "skill")
    assert "VERIFY:" in seen["system"]
    assert c.verify_commands == ["pytest -q"]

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
