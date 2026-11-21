import logging
import datetime
from enum import Enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

from core.config import HarnessConfig
from core.skill_manager import Skill
from core.agents import PlannerAgent, GeneratorAgent, EvaluatorAgent, SprintContract, EvaluationResult
from core.agents.result import TypedResult
from core.knowledge import KnowledgeRepository
from core.feedback import FeedbackLoop
from core.journal import Journal

logger = logging.getLogger(__name__)

# 프로젝트 루트: SkillManager와 동일한 기준(core/ 의 상위 디렉토리)
PROJECT_ROOT = Path(__file__).resolve().parent.parent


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
        config: Optional[HarnessConfig] = None,
        max_retries: int = 3,
        pause_on_review: bool = False,
        backend: str = "lm_studio",
    ):
        self.skill = skill
        if config is None:
            config = HarnessConfig(
                max_retries=max_retries,
                pause_on_review=pause_on_review,
                backend=backend
            )
        self.max_retries = config.max_retries
        self.pause_on_review = config.pause_on_review
        self.backend = config.backend

        # skill.path 는 스킬 디렉토리이며 중첩 깊이가 다양하므로(skills/android/code-review 등)
        # 상대 경로 대신 저장소 기준 경로를 사용한다.
        self.project_root = PROJECT_ROOT
        self.knowledge = KnowledgeRepository(self.project_root)
        self.feedback = FeedbackLoop(self.project_root)
        self.journal = Journal(self.project_root)

        self.planner = PlannerAgent(backend=self.backend)
        self.generator = GeneratorAgent(backend=self.backend)
        self.evaluator = EvaluatorAgent(backend=self.backend)

        self.state = HarnessState.INIT
        self._messages: List[str] = []

    # ── Public API ──────────────────────────────────────────────────────────

    def run_sprint(self, user_goal: str) -> TypedResult[SprintResult]:
        self._messages = []
        result = SprintResult(goal=user_goal, state=HarnessState.INIT)

        self._log(f"\n🚀 Sprint: {user_goal}")
        self._log(f"   Skill: {self.skill.name} | Max retries: {self.max_retries}")

        try:
            # ── 지식 저장소 로드 ──────────────────────────────────────────────
            knowledge = self.knowledge.load_all()
            if knowledge:
                self._log(f"📚 Knowledge loaded ({len(knowledge)} chars)")


            # ── Phase 1: Planning ─────────────────────────────────────────────
            self.state = HarnessState.PLANNING
            self._log("📋 Planning sprint contract...")
            contract = self.planner.plan(
                goal=user_goal,
                skill_md=self.skill.skill_md,
                knowledge=knowledge,
            )
            contract.status = "active"
            result.contract = contract
            self._log(f"   ✓ {len(contract.steps)} steps planned.")

            # ── Phase 2: Guide (pre-generation feedback) ──────────────────────
            self.state = HarnessState.GUIDING
            self._log("🧭 Generating guide feedback...")
            guide = self.evaluator.guide(contract=contract, skill_md=self.skill.skill_md)
            self._log(f"   ✓ Guide ready ({len(guide)} chars)")

            # ── Phase 3: Generate → Evaluate retry loop ───────────────────────
            feedback = ""
            evaluation: Optional[EvaluationResult] = None

            for attempt in range(1, self.max_retries + 1):
                result.attempts = attempt
                # 이전 시도의 평가가 이번 시도의 구현과 짝지어지지 않도록 초기화
                evaluation = None
                result.evaluation = None

                # Generate
                self.state = HarnessState.GENERATING
                self._log(f"⚙️  Generating (attempt {attempt}/{self.max_retries})...")
                implementation = self.generator.generate(
                    contract=contract,
                    skill_md=self.skill.skill_md,
                    guide=guide,
                    feedback=feedback,
                )
                result.implementation = implementation
                self._log(f"   ✓ Implementation ready ({len(implementation)} chars)")

                # Evaluate (Sensor)
                self.state = HarnessState.EVALUATING
                self._log("🔍 Evaluating implementation...")
                eval_result = self.evaluator.sense(contract=contract, implementation=implementation)

                if eval_result.is_ok():
                    evaluation = eval_result.unwrap()
                    result.evaluation = evaluation
                    self._log(f"   Score: {evaluation.score}/100 | Passed: {evaluation.passed}")

                    if evaluation.passed:
                        self._log("✅ Evaluation PASSED")
                        break

                    # FeedbackLoop (structural sensors)
                    sensor = self.feedback.run_sensors()
                    if not sensor.passed:
                        self._log(f"⚠️  Sensor issues: {sensor.issues}")

                    feedback = "\n".join(evaluation.issues)
                    self._log(f"   Retrying with {len(evaluation.issues)} issue(s)...")
                else:
                    self._log(f"⚠️  Evaluation agent error: {eval_result.error}")
                    feedback = eval_result.error or ""

            # ── Phase 4: Journal ──────────────────────────────────────────────
            passed = evaluation is not None and evaluation.passed
            self.journal.record(
                goal=user_goal,
                contract=contract,
                implementation=result.implementation,
                evaluation=evaluation,
                success=passed,
            )

        except Exception as e:
            self.state = HarnessState.FAILED
            self._log(f"❌ Sprint failed: {str(e)}")
            self._record_failure(user_goal, str(e))
            result.state = HarnessState.FAILED
            result.log = self._messages
            return TypedResult.fail(str(e))

        if passed:
            final_state = HarnessState.DONE
        else:
            final_state = HarnessState.FAILED
            self._log(f"❌ Sprint failed: no attempt passed evaluation ({result.attempts} attempt(s))")

        self.state = final_state
        result.state = final_state
        result.log = self._messages
        return TypedResult.ok(result)

    # ── Internal Helpers ────────────────────────────────────────────────────

    def _log(self, message: str):
        self._messages.append(message)
        logger.info(message)

    def _record_failure(self, goal: str, error: str):
        fail_dir = self.project_root / "docs" / "failures"
        fail_dir.mkdir(parents=True, exist_ok=True)

        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = fail_dir / f"fail_{timestamp}.md"

        content = [
            f"# Sprint Failure: {goal}",
            f"Timestamp: {timestamp}",
            f"Error: {error}",
            "\n## Execution Log",
            "```",
            *self._messages,
            "```"
        ]
        filename.write_text("\n".join(content), encoding="utf-8")
        self._log(f"💾 Failure recorded: {filename}")
