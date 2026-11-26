"""Tests for core.config."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.config import HarnessConfig


def test_config_defaults():
    c = HarnessConfig()
    assert c.max_retries == 3
    assert c.backend == "lm_studio"


def test_config_custom():
    c = HarnessConfig(max_retries=5, backend="claude")
    assert c.max_retries == 5
    assert c.backend == "claude"


def test_config_valid_backends():
    for backend in ["lm_studio", "claude", "gemini"]:
        c = HarnessConfig(backend=backend)
        assert c.backend == backend


def test_config_rejects_invalid():
    try:
        HarnessConfig(backend="unknown")
        assert False, "should have raised"
    except Exception:
        pass  # Expected


def test_config_case_sensitive():
    try:
        HarnessConfig(backend="LM_STUDIO")
        assert False, "should have raised (case-sensitive)"
    except Exception:
        pass  # Expected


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
