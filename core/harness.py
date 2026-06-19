from enum import Enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from core.skill_manager import Skill
from core.agents import PlannerAgent, GeneratorAgent, EvaluatorAgent, SprintContract, EvaluationResult
from core.knowledge import KnowledgeRepository
from core.feedback import FeedbackLoop
from core.journal import Journal


class HarnessState(Enum):
    INIT = "init"
    PLANNING = "planning"
    GUIDING = "guiding"
    GENERATING = "generating"
    EVALUATING = "evaluating"
    DONE = "done"
    FAILED = "failed"


@dataclass
class SprintResult:
    goal: str
    state: HarnessState
    contract: Optional[SprintContract] = None
    implementation: str = ""
    evaluation: Optional[EvaluationResult] = None
    attempts: int = 0
    log: List[str] = field(default_factory=list)


class Harness:
    """하네스 상태 머신.

    하네스 엔지니어링 4요소를 통합하여 에이전트 스프린트를 안정적으로 실행합니다.
    - 지시 문서  : skill.skill_md + AGENTS.md
    - 아키텍처 제약: FeedbackLoop._check_structure_drift / _check_doc_drift
    - 피드백 루프 : EvaluatorAgent.guide() (Guide) + EvaluatorAgent.sense() + FeedbackLoop (Sensor)
    - 지식 저장소 : KnowledgeRepository (docs/ 디렉토리)
    """

    def __init__(
        self,
        skill: Skill,
        max_retries: int = 3,
        pause_on_review: bool = False,
        backend: str = "lm_studio",
    ):
        self.skill = skill
        self.max_retries = max_retries
        self.pause_on_review = pause_on_review
        self.backend = backend

        project_root = Path(skill.path).parent.parent
        self.knowledge = KnowledgeRepository(project_root)
        self.feedback = FeedbackLoop(project_root)
        self.journal = Journal(project_root)

        self.planner = PlannerAgent(backend=backend)
        self.generator = GeneratorAgent(backend=backend)
        self.evaluator = EvaluatorAgent(backend=backend)

        self.state = HarnessState.INIT
        self._log: List[str] = []

    # ── Public API ──────────────────────────────────────────────────────────

    def run_sprint(self, user_goal: str) -> SprintResult:
        self._log = []
        result = SprintResult(goal=user_goal, state=HarnessState.INIT)

        self._log_print(f"\n🚀 Sprint: {user_goal}")
        self._log_print(f"   Skill: {self.skill.name} | Max retries: {self.max_retries}")

        # ── 지식 저장소 로드 ─────────────────────────────────────────────────
        knowledge = self.knowledge.load_all()
        if knowledge:
            self._log_print(f"📚 Knowledge loaded ({len(knowledge)} chars)")

        # ── Phase 1: Planning ────────────────────────────────────────────────
        self.state = HarnessState.PLANNING
        self._log_print("📋 Planning sprint contract...")
        contract = self.planner.plan(
            goal=user_goal,
            skill_md=self.skill.skill_md,
            knowledge=knowledge,
        )
        contract.status = "active"
        result.contract = contract
        self._log_print(f"   ✓ {len(contract.steps)} steps | {len(contract.success_criteria)} criteria")

        # ── Phase 2: Guide (생성 전 방향 안내) ──────────────────────────────
        self.state = HarnessState.GUIDING
        self._log_print("💡 Generating implementation guide...")
        guide = self.evaluator.guide(contract, self.skill.skill_md)

        # ── Phase 3: Generate → Sense 루프 ──────────────────────────────────
        feedback = ""
        evaluation: Optional[EvaluationResult] = None
        attempt = 0

        for attempt in range(1, self.max_retries + 1):
            self.state = HarnessState.GENERATING
            self._log_print(f"\n⚙️  Generating [{attempt}/{self.max_retries}]...")
            implementation = self.generator.generate(
                contract=contract,
                skill_md=self.skill.skill_md,
                guide=guide if attempt == 1 else "",
                feedback=feedback,
            )
            result.implementation = implementation

            # Sensor: 구조/문서 드리프트 자동 검사
            self.state = HarnessState.EVALUATING
            self._log_print("🔍 Running sensors...")
            sensor = self.feedback.run_sensors()
            if not sensor.passed:
                self._log_print(f"   ⚠️  Sensor failed: {sensor.issues}")
                feedback = f"Automated checks failed:\n{sensor.output}"
                self._maybe_pause(attempt)
                continue

            # Sensor: LLM 품질 평가
            self._log_print("🤖 LLM evaluation...")
            evaluation = self.evaluator.sense(contract, implementation)
            result.evaluation = evaluation
            self._log_print(
                f"   Score: {evaluation.score}/100 — {'✅ PASS' if evaluation.passed else '❌ FAIL'}"
            )

            if evaluation.passed:
                break

            feedback = "Issues:\n" + "\n".join(f"- {i}" for i in evaluation.issues)
            if evaluation.feedback:
                feedback += f"\n\nFeedback:\n{evaluation.feedback}"

            self._maybe_pause(attempt)

        # ── 최종 상태 ────────────────────────────────────────────────────────
        result.attempts = attempt
        if evaluation and evaluation.passed:
            self.state = HarnessState.DONE
            contract.status = "done"
            self._log_print("\n✅ Sprint completed successfully")
        else:
            self.state = HarnessState.FAILED
            contract.status = "failed"
            self._log_print(f"\n❌ Sprint failed after {attempt} attempt(s)")

        result.state = self.state
        result.log = list(self._log)

        # ── 일지 자동 작성 ───────────────────────────────────────────────────
        lessons = self._extract_lessons(contract, evaluation)
        journal_path = self.journal.write_sprint(
            goal=user_goal,
            state=self.state.value,
            attempts=attempt,
            score=evaluation.score if evaluation else None,
            issues=evaluation.issues if evaluation else [],
            feedback=evaluation.feedback if evaluation and not evaluation.passed else "",
            lessons=lessons,
            agent=f"Harness[{self.backend}]",
        )
        self._log_print(f"📓 Journal: {journal_path}")

        return result

    def _extract_lessons(
        self,
        contract: Optional[SprintContract],
        evaluation: Optional[EvaluationResult],
    ) -> List[str]:
        """스프린트 결과에서 Lesson Learned 자동 추출."""
        lessons: List[str] = []

        if evaluation and evaluation.passed and contract:
            lessons.append(f"'{contract.goal}' 스프린트 성공")

        if evaluation and not evaluation.passed:
            for issue in (evaluation.issues or []):
                lessons.append(f"미해결 이슈: {issue}")
            if evaluation.feedback:
                # 첫 문장만 lesson으로 추출
                first = evaluation.feedback.split(".")[0].strip()
                if first:
                    lessons.append(first)

        return lessons

    # ── Helpers ──────────────────────────────────────────────────────────────

    def _log_print(self, msg: str):
        print(msg)
        self._log.append(msg)

    def _maybe_pause(self, attempt: int):
        if self.pause_on_review and attempt < self.max_retries:
            answer = input(f"\n⏸️  Attempt {attempt} failed. Continue? [y/n]: ").strip().lower()
            if answer != "y":
                raise KeyboardInterrupt("Sprint aborted by user")


if __name__ == "__main__":
    from core.skill_manager import SkillManager
    sm = SkillManager()
    sm.discover_skills()

    skill = sm.get_skill("code-review")
    if skill:
        harness = Harness(skill, max_retries=3)
        result = harness.run_sprint("Review the latest commit in the mobile module.")
        print(f"\nState: {result.state.value} | Attempts: {result.attempts}")
    else:
        print("No skills found. Initialize a skill directory with SKILL.md")
