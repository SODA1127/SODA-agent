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



def _judge_with(monkeypatch, response, diff_text="+x = 1\n"):
    from core.agents.evaluator import EvaluatorAgent
    from core.agents.planner import SprintContract
    from core.sensors import RealSensorReport
    seen = {}

    def fake_execute(self, prompt, system_prompt, context=None):
        seen["prompt"], seen["system"] = prompt, system_prompt
        return response

    monkeypatch.setattr(EvaluatorAgent, "execute", fake_execute)
    report = RealSensorReport(True, [("verify: pytest -q", True, "exit_code: 0\n3 passed")])
    contract = SprintContract(goal="fix add", success_criteria=["add works"], forbidden=["skip tests"])
    return EvaluatorAgent().judge(contract, diff_text, report), seen


def test_judge_uses_diff_and_sensor_evidence(monkeypatch):
    result, seen = _judge_with(monkeypatch, "RESULT: PASS\nSCORE: 90\nISSUES:\nNone\nFEEDBACK:\nok")
    ev = result.unwrap()
    assert ev.passed and ev.score == 90
    assert "+x = 1" in seen["prompt"]
    assert "3 passed" in seen["prompt"] and "verify: pytest -q" in seen["prompt"]
    assert "add works" in seen["prompt"] and "skip tests" in seen["prompt"]
    assert "RESULT: PASS" in seen["system"]  # same verdict format as sense()


def test_judge_cuts_long_diff(monkeypatch):
    from core.agents.evaluator import JUDGE_DIFF_MAX_CHARS
    assert JUDGE_DIFF_MAX_CHARS == 24_000
    big = "+" + "a" * 100_000
    _, seen = _judge_with(monkeypatch, "RESULT: FAIL\nSCORE: 10", diff_text=big)
    assert len(seen["prompt"]) < 40_000
    assert "chars of diff cut" in seen["prompt"]


def test_judge_without_verdict_fails(monkeypatch):
    result, _ = _judge_with(monkeypatch, "[Evaluator] lm_studio error: down")
    assert not result.is_ok() and "no verdict" in result.error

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
