"""Tests for core.agents.base."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agents.base import BaseAgent, ContextWindowExceededError, log_execution, check_context_window


def test_context_window_exceeded_error():
    e = ContextWindowExceededError("message")
    assert str(e) == "message"


def test_base_agent_init():
    agent = BaseAgent(name="TestAgent", role="You are a test agent", model="test-model")
    assert agent.name == "TestAgent"
    assert agent.role == "You are a test agent"
    assert agent.model == "test-model"


def test_base_agent_with_backend():
    agent = BaseAgent(name="TestAgent", role="test", model="gpt-4", backend="lm_studio")
    assert agent.backend == "lm_studio"


def test_log_execution_decorator():
    @log_execution
    def dummy_func(self, x):
        return x * 2
    assert callable(dummy_func)


def test_check_context_window_decorator():
    assert callable(check_context_window)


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
