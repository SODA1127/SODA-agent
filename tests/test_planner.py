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
