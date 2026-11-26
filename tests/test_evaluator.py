"""Tests for core.agents.evaluator."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.agents.evaluator import EvaluationResult


def test_evaluation_result_fields():
    er = EvaluationResult(passed=True, score=85, issues=["t1"], feedback="Good")
    assert er.passed is True
    assert er.score == 85
    assert er.issues == ["t1"]


def test_evaluation_result_minimal():
    er = EvaluationResult(passed=False, score=0)
    assert er.passed is False
    assert er.score == 0
    assert er.issues == []


def test_parse_valid_pass():
    from core.agents.evaluator import EvaluatorAgent
    agent = EvaluatorAgent()
    text = "ISSUES:\n- Minor style issue\n\nFEEDBACK:\nGreat implementation.\n\nRESULT: PASS\nSCORE: 90"
    result = agent._parse(text)
    assert result.passed is True
    assert result.score == 90


def test_parse_valid_fail():
    from core.agents.evaluator import EvaluatorAgent
    agent = EvaluatorAgent()
    text = "ISSUES:\n- Critical issue\n\nRESULT: FAIL\nSCORE: 45"
    result = agent._parse(text)
    assert result.passed is False
    assert result.score == 45


def test_parse_empty_text():
    from core.agents.evaluator import EvaluatorAgent
    agent = EvaluatorAgent()
    result = agent._parse("")
    assert result.passed is False
    assert result.score == 0


def test_parse_junk_text():
    from core.agents.evaluator import EvaluatorAgent
    agent = EvaluatorAgent()
    result = agent._parse("random garbage")
    assert result.passed is False
    assert result.score == 0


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
