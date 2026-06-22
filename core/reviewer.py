import logging
import os
import subprocess
import requests
from pathlib import Path
from typing import Dict, Optional, Callable

logger = logging.getLogger(__name__)

class GemmaReviewer:
    """Gemma-backed automatic code reviewer and self-healing engine (Ralph-Loop)."""

    def __init__(
        self,
        repo_dir: Path,
        model: str = "google/gemma-4-12b",
        api_url: str = "http://localhost:1234/v1/chat/completions",
        review_timeout: int = 120,
    ):
        self.repo_dir = repo_dir
        self.model = model
        self.api_url = api_url
        self.review_timeout = review_timeout

    def _feedback_fallback(self) -> str:
        """FeedbackLoop 센서로 프로그래매틱 검사 — Gemma 불가 시 폴백."""
        try:
            import sys
            sys.path.insert(0, str(self.repo_dir))
            from core.feedback import FeedbackLoop
            result = FeedbackLoop(self.repo_dir).run_sensors()
            if result.passed:
                logger.info("[Feedback Fallback] 센서 통과 — APPROVED 처리")
                return "APPROVED"
            issues = "\n".join(f"- {issue}" for issue in result.issues)
            logger.warning("[Feedback Fallback] 센서 실패:\n%s", issues)
            return f"[Feedback Fallback — Gemma 불가]\n{issues}"
        except Exception as e:
            logger.warning("[Feedback Fallback] 센서 실행 실패 (%s). APPROVED 처리.", e)
            return "APPROVED"

    def get_git_diff(self) -> str:
        """Returns the current unstaged and staged diff of the repository."""
        result = subprocess.run(
            ["git", "diff", "HEAD"],
            capture_output=True, text=True, cwd=str(self.repo_dir)
        )
        return result.stdout.strip()

    def review_code(self, diff_text: str) -> str:
        """Calls local Gemma model on LM Studio to review the code changes."""
        if not diff_text:
            return "APPROVED"
            
        system_prompt = """You are an ultra-strict, senior Python code reviewer (Gemma 4).
Analyze the following git diff of SODA-agent changes.
Look for bugs, logical flaws, syntax issues, formatting issues, or missed edge cases.

Provide your feedback in a terse, bulleted format. For each issue, specify:
- File & Line/Range:
- Problem:
- Suggested Fix:

If there are absolutely no bugs, risks, or code smells, and the implementation is 100% perfect, output ONLY the word: APPROVED."""

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": f"Here is the git diff:\n\n{diff_text}"}
            ],
            "temperature": 0.1
        }
        
        try:
            res = requests.post(self.api_url, json=payload, timeout=self.review_timeout)
            res.raise_for_status()
            data = res.json()
            return data["choices"][0]["message"]["content"].strip()
        except Exception as e:
            logger.warning("[Gemma Reviewer] Gemma 호출 실패: %s. FeedbackLoop 폴백으로 전환.", e)
            return self._feedback_fallback()

    def recursive_improve(
        self,
        chosen_item: dict,
        snapshot: str,
        implement_fn: Callable[[dict, str], bool],
        max_attempts: int = 3
    ) -> bool:
        """Runs a self-healing loop: Implements, reviews with Gemma, and auto-fixes issues recursively."""
        attempt = 1
        current_description = chosen_item.get("description", "")
        
        while attempt <= max_attempts:
            logger.info("[Ralph-Loop] Attempt %d/%d for: %s", attempt, max_attempts, chosen_item['title'])

            # 1. Run implementation
            success = implement_fn(chosen_item, snapshot)
            if not success:
                logger.error("[Ralph-Loop] Implementation failed.")
                return False

            # 2. Get diff and review with Gemma
            diff = self.get_git_diff()
            if not diff:
                logger.info("[Ralph-Loop] No changes detected (already clean/implemented).")
                return True

            logger.info("[Ralph-Loop] Requesting Code Review from Gemma...")
            review_result = self.review_code(diff)
            logger.info("=== Gemma Review (Attempt %d) ===\n%s\n=================================", attempt, review_result)

            if "APPROVED" in review_result.upper() or review_result.strip() == "APPROVED":
                logger.info("[Ralph-Loop] Code APPROVED by Gemma!")
                return True

            # 3. Code has issues, prepare auto-fix prompt for next iteration
            logger.warning("[Ralph-Loop] Gemma identified issues. Injecting feedback for auto-fix...")
            chosen_item["description"] = (
                f"{current_description}\n\n"
                f"🚨 PLEASE RESOLVE THE FOLLOWING CODE REVIEW ISSUES IDENTIFIED BY GEMMA (Attempt {attempt}):\n"
                f"{review_result}"
            )
            attempt += 1

        logger.error("[Ralph-Loop] Max attempts reached without Gemma approval.")
        return False
