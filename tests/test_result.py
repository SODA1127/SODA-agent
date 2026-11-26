"""Tests for core.agents.result."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agents.result import TypedResult


def test_ok_result():
    r = TypedResult.ok(42)
    assert r.success is True
    assert r.value == 42
    assert repr(r).startswith("TypedResult(OK")


def test_fail_result():
    r = TypedResult.fail("something broke")
    assert r.success is False
    assert r.error == "something broke"
    assert repr(r).startswith("TypedResult(FAIL")


def test_unwrap_ok():
    r = TypedResult.ok("data")
    assert r.unwrap() == "data"


def test_unwrap_fail_raises():
    r = TypedResult.fail("nope")
    try:
        r.unwrap()
        assert False
    except RuntimeError:
        pass


def test_unwrap_or_ok():
    r = TypedResult.ok("data")
    assert r.unwrap_or("default") == "data"


def test_unwrap_or_fail():
    r = TypedResult.fail("error")
    assert r.unwrap_or("default") == "default"


def test_unwrap_or_raise_ok():
    r = TypedResult.ok(100)
    assert r.unwrap_or_raise() == 100


def test_unwrap_or_raise_fail():
    r = TypedResult.fail("broken")
    try:
        r.unwrap_or_raise()
        assert False
    except RuntimeError as e:
        assert "broken" in str(e)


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
