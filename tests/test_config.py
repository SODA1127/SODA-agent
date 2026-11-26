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



def test_repo_sprint_defaults():
    c = HarnessConfig()
    assert c.repo is None
    assert c.profile == "workspace-write"
    assert c.max_rounds == 30
    assert c.interactive is False
    assert c.sandbox is None
    assert c.use_sandbox is True


def test_profile_validated():
    import pytest
    from pydantic import ValidationError
    for p in ("read-only", "workspace-write", "full"):
        assert HarnessConfig(profile=p).profile == p
    with pytest.raises(ValidationError):
        HarnessConfig(profile="yolo")


def test_sandbox_defaults_by_profile():
    assert HarnessConfig(profile="read-only").use_sandbox is True
    assert HarnessConfig(profile="workspace-write").use_sandbox is True
    assert HarnessConfig(profile="full").use_sandbox is False
    assert HarnessConfig(profile="full", sandbox=True).use_sandbox is True


def test_sandbox_off_only_with_full():
    import pytest
    from pydantic import ValidationError
    assert HarnessConfig(profile="full", sandbox=False).use_sandbox is False
    for p in ("read-only", "workspace-write"):
        with pytest.raises(ValidationError):
            HarnessConfig(profile=p, sandbox=False)


def test_max_rounds_bounds():
    import pytest
    from pydantic import ValidationError
    with pytest.raises(ValidationError):
        HarnessConfig(max_rounds=0)
    with pytest.raises(ValidationError):
        HarnessConfig(max_rounds=1000)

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
