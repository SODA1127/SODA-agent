import re
from dataclasses import dataclass, field
from typing import List
from .base import BaseAgent
from .planner import SprintContract
from .result import TypedResult


@dataclass
class EvaluationResult:
    passed: bool
    score: int  # 0–100
    issues: List[str] = field(default_factory=list)
    feedback: str = ""


class EvaluatorAgent(BaseAgent):
    def __init__(self, model: str = "qwen3-coder-30b-a3b-instruct-mlx", backend: str = "lm_studio"):
        super().__init__(
            name="Evaluator",
            role="QA & Security Auditor — validates implementations against sprint contracts",
            model=model,
            backend=backend,
        )

    def guide(self, contract: SprintContract, skill_md: str) -> str:
        """Guide feedback loop — runs BEFORE generation to provide best practices and patterns."""
        system_prompt = f"""You are a senior technical guide. Given a sprint goal, provide concrete
patterns, examples, and anti-patterns that will help implement it correctly.

Project Context:
{skill_md}"""

        criteria_str = "\n".join(f"- {c}" for c in contract.success_criteria)
        return self.execute(
            prompt=f"Provide implementation guidance for:\nGoal: {contract.goal}\n\nSuccess criteria:\n{criteria_str}",
            system_prompt=system_prompt,
        )

    def sense(self, contract: SprintContract, implementation: str) -> TypedResult[EvaluationResult]:
        """Sensor feedback loop — runs AFTER generation to validate correctness."""
        criteria_str = "\n".join(f"- {c}" for c in contract.success_criteria)
        forbidden_str = "\n".join(f"- {f}" for f in contract.forbidden) if contract.forbidden else "None"

        system_prompt = """You are a strict code reviewer. Evaluate whether the implementation satisfies ALL criteria.

Respond in EXACTLY this format:
RESULT: PASS
SCORE: 85
ISSUES:
- issue description (or "None" if no issues)
FEEDBACK:
Detailed explanation of what passed and what needs improvement."""

        prompt = f"""Goal: {contract.goal}

Success Criteria (ALL must be met):
{criteria_str}

Forbidden (must not appear):
{forbidden_str}

Implementation:
{implementation}

Does this implementation fully satisfy every success criterion?"""

        try:
            response = self.execute(prompt=prompt, system_prompt=system_prompt)
            return TypedResult.ok(self._parse(response))
        except Exception as e:
            return TypedResult.fail(f"Evaluation failed: {e}")

    def _parse(self, text: str) -> EvaluationResult:
        # Parse RESULT line — explicit matching, not just bool(search)
        m_result = re.search(r"RESULT:\s*(\w+)", text, re.IGNORECASE)
        passed = m_result is not None and m_result.group(1).upper() == "PASS"

        # Parse SCORE
        score = 0
        m_score = re.search(r"SCORE:\s*(\d+)", text)
        if m_score:
            score = min(100, max(0, int(m_score.group(1))))

        # Parse ISSUES and FEEDBACK
        issues: List[str] = []
        feedback_lines: List[str] = []
        section = None

        for line in text.splitlines():
            stripped = line.strip()
            if re.match(r"ISSUES:", stripped, re.IGNORECASE):
                section = "issues"
            elif re.match(r"FEEDBACK:", stripped, re.IGNORECASE):
                section = "feedback"
            elif section == "issues" and stripped.startswith("-"):
                item = stripped.lstrip("- ").strip()
                if item and item.lower() != "none":
                    issues.append(item)
            elif section == "feedback" and stripped:
                feedback_lines.append(stripped)

        try:
            return EvaluationResult(
                passed=passed,
                score=score,
                issues=issues,
                feedback="\n".join(feedback_lines),
            )
        except Exception as e:
            logger.error("[Evaluator._parse] Exception during parsing: %s", e)
            return EvaluationResult(passed=False, score=0, issues=[f"Parse error: {e}"], feedback="")

    def poll_for_marker(self, marker_path: str, timeout_sec: int = 60, interval_sec: int = 2) -> bool:
        """비동기 작업 완료를 나타내는 특정 마커 파일의 존재를 폴링하며 대기합니다."""
        import time
        from pathlib import Path

        p = Path(marker_path)
        start_time = time.time()
        while time.time() - start_time < timeout_sec:
            if p.exists():
                return True
            time.sleep(interval_sec)
        return False
