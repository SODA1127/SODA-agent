import logging
import re
from dataclasses import dataclass, field
from typing import List
from .base import BaseAgent
from .planner import SprintContract
from .result import TypedResult

logger = logging.getLogger(__name__)

JUDGE_DIFF_MAX_CHARS = 24_000
JUDGE_EVIDENCE_MAX_BYTES = 8192

VERDICT_SYSTEM_PROMPT = """You are a strict code reviewer. Evaluate whether the implementation satisfies ALL criteria.

Respond in EXACTLY this format:
RESULT: PASS
SCORE: 85
ISSUES:
- issue description (or "None" if no issues)
FEEDBACK:
Detailed explanation of what passed and what needs improvement."""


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
        return self._verdict(contract, f"Implementation:\n{implementation}")

    def judge(self, contract: SprintContract, diff_text: str, sensor_report) -> TypedResult[EvaluationResult]:
        """LLM verdict on a real diff (layer 2). Call only after the measured
        sensors (core/sensors.py) passed; their evidence goes into the prompt."""
        if len(diff_text) > JUDGE_DIFF_MAX_CHARS:
            cut = len(diff_text) - JUDGE_DIFF_MAX_CHARS
            diff_text = diff_text[:JUDGE_DIFF_MAX_CHARS] + f"\n[... {cut} chars of diff cut ...]"
        evidence = sensor_report.summary(JUDGE_EVIDENCE_MAX_BYTES)
        body = (f"Implementation (git diff of the sprint worktree):\n```diff\n{diff_text}\n```\n\n"
                f"Measured checks (commands really ran in the worktree):\n{evidence}")
        return self._verdict(contract, body)

    def judge_report(self, contract: SprintContract, report_text: str, sensor_report) -> TypedResult[EvaluationResult]:
        """LLM verdict on a read-only run (report mode): the agent's final
        report plus the measured evidence (worktree unchanged, verify output)."""
        if len(report_text) > JUDGE_DIFF_MAX_CHARS:
            cut = len(report_text) - JUDGE_DIFF_MAX_CHARS
            report_text = report_text[:JUDGE_DIFF_MAX_CHARS] + f"\n[... {cut} chars of report cut ...]"
        evidence = sensor_report.summary(JUDGE_EVIDENCE_MAX_BYTES)
        body = ("Implementation (a read-only run: the agent changed no file and wrote this report):\n"
                f"<report>\n{report_text}\n</report>\n\n"
                f"Measured checks (commands really ran in the worktree):\n{evidence}")
        return self._verdict(contract, body)

    def _verdict(self, contract: SprintContract, body: str) -> TypedResult[EvaluationResult]:
        criteria_str = "\n".join(f"- {c}" for c in contract.success_criteria)
        forbidden_str = "\n".join(f"- {f}" for f in contract.forbidden) if contract.forbidden else "None"

        prompt = f"""Goal: {contract.goal}

Success Criteria (ALL must be met):
{criteria_str}

Forbidden (must not appear):
{forbidden_str}

{body}

Does this implementation fully satisfy every success criterion?"""

        try:
            response = self.execute(prompt=prompt, system_prompt=VERDICT_SYSTEM_PROMPT)
        except Exception as e:
            return TypedResult.fail(f"Evaluation failed: {e}")

        # BaseAgent.execute never raises; backend failures come back as error strings
        # (e.g. '[Evaluator] lm_studio error: ...'), so verify a verdict exists first.
        if not re.search(r"RESULT:\s*\w+", response, re.IGNORECASE):
            return TypedResult.fail(f"Evaluator returned no verdict: {response[:300]}")

        return TypedResult.ok(self._parse(response))

    def _parse(self, text: str) -> EvaluationResult:
        # Parse RESULT line — explicit matching, not just bool(search)
        m_result = re.search(r"RESULT:\s*(\w+)", text, re.IGNORECASE)
        passed = m_result is not None and m_result.group(1).upper() == "PASS"

        # Parse SCORE
        score = 0
        m_score = re.search(r"SCORE:\s*(\d+)", text)
        if m_score:
            score = min(100, max(0, int(m_score.group(1))))

        # Parse ISSUES section
        issues: List[str] = []
        m_issues = re.search(r"ISSUES:\s*\n(.*?)(?=\nFEEDBACK:|\Z)", text, re.DOTALL | re.IGNORECASE)
        if m_issues:
            issues_block = m_issues.group(1).strip()
            if issues_block and issues_block.lower() != "none":
                for line in issues_block.splitlines():
                    line = line.strip()
                    if line.startswith("-"):
                        issues.append(line.lstrip("-").strip())

        # Parse FEEDBACK section
        feedback = ""
        m_feedback = re.search(r"FEEDBACK:\s*\n(.*)", text, re.DOTALL | re.IGNORECASE)
        if m_feedback:
            feedback = m_feedback.group(1).strip()

        try:
            return EvaluationResult(passed=passed, score=score, issues=issues, feedback=feedback)
        except Exception as e:
            logger.error("Failed to construct EvaluationResult: %s", e)
            return EvaluationResult(passed=False, score=0, issues=[f"Parse error: {e}"], feedback="")
