from enum import Enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional
import datetime

from core.config import HarnessConfig
from core.skill_manager import Skill
from core.agents import PlannerAgent, GeneratorAgent, EvaluatorAgent, SprintContract, EvaluationResult
from core.agents.result import TypedResult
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

        self.project_root = Path(skill.path).parent.parent
        self.knowledge = KnowledgeRepository(self.project_root)
        self.feedback = FeedbackLoop(self.project_root)
        self.journal = Journal(self.project_root)

        self.planner = PlannerAgent(backend=backend)
        self.generator = GeneratorAgent(backend=backend)
        self.evaluator = EvaluatorAgent(backend=backend)

        self.state = HarnessState.INIT
        self._log: List[str] = []

    # ── Public API ──────────────────────────────────────────────────────────

    def run_sprint(self, user_goal: str) -> TypedResult[SprintResult]:
        self._log = []
        result = SprintResult(goal=user_goal, state=HarnessState.INIT)

        self._log_print(f"\n🚀 Sprint: {user_goal}")
        self._log_print(f"   Skill: {self.skill.name} | Max retries: {self.max_retries}")

        try:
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
            self._log_print(f"   ✓ {len(contract.steps)} steps planned.")
            
            # ... (Implementation continuation assumed here) ...

        except Exception as e:
            self.state = HarnessState.FAILED
            self._log_print(f"❌ Sprint failed: {str(e)}")
            self._record_failure(user_goal, str(e))
            result.state = HarnessState.FAILED
            result.log = self._log
            return TypedResult.fail(str(e))

        result.state = HarnessState.DONE
        result.log = self._log
        return TypedResult.ok(result)

    # ── Internal Helpers ────────────────────────────────────────────────────

    def _log_print(self, message: str):
        self._log.append(message)
        print(message)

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
            *self._log,
            "```"
        ]
        filename.write_text("\n".join(content), encoding="utf-8")
        self._log_print(f"💾 Failure recorded: {filename}")
