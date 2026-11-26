import dataclasses
import json
import logging
import shutil
import tempfile
import datetime
import threading
from enum import Enum
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, List, Optional

from core.config import HarnessConfig
from core.skill_manager import Skill
from core.skill_manifest import PROFILE_RANK, sandbox_write_paths
from core.tools.registry import ToolRegistry, default_registry
from core.tools.sandbox import SandboxRoots
from core.agents import PlannerAgent, GeneratorAgent, EvaluatorAgent, SprintContract, EvaluationResult
from core.agents.result import TypedResult
from core.knowledge import KnowledgeRepository
from core.feedback import FeedbackLoop
from core.journal import Journal
from core.agents.events import EVENT_TEXT_MAX_CHARS, AgentEvent, compact as _compact  # noqa: F401
from core.agents.tool_loop import LoopResult
from core.sensors import RealSensorReport, resolve_verify_commands, run_real_sensors
from core.tools.permission import PermissionGate, redact_args, redact_secrets
from core.protocols.mcp_client import McpToolset
from core.workspace import SprintWorkspace, commit_all, create_workspace, diff, diff_stat, discard

logger = logging.getLogger(__name__)

# 프로젝트 루트: SkillManager와 동일한 기준(core/ 의 상위 디렉토리)
PROJECT_ROOT = Path(__file__).resolve().parent.parent

RETRY_SUMMARY_MAX_CHARS = 2000

HarnessEvent = dict
"""JSON-serializable event dicts passed to ``Harness(on_event=...)``:

- ``{"type": "phase", "phase": planning|guiding|generating|evaluating|judging, "attempt": n}``
  (attempt 0 before the retry loop)
- ``{"type": "sensor", "name", "passed", "evidence", "attempt"}`` (evidence redacted, cut)
- ``{"type": "loop", "attempt", "kind", "data"}`` — every ToolLoopAgent event
  (kind = message | tool_call | tool_update | permission_ask | handoff | done),
  data redacted and cut
- ``{"type": "done", "state": done|failed, "stopReason", "branch", "attempts"}`` — always last
"""


def effective_profile(config_profile: str, skill_profile: Any) -> str:
    """The narrower of the run's profile and the skill's (the skill's
    manifest profile is a ceiling). ``None`` skill profile: no ceiling."""
    if skill_profile is None:
        return config_profile
    if skill_profile not in PROFILE_RANK:
        raise ValueError(f"skill profile {skill_profile!r} is not one of {list(PROFILE_RANK)}")
    return min(config_profile, skill_profile, key=PROFILE_RANK.__getitem__)


def sprint_output(skill_output: Any, profile: str) -> str:
    """``diff`` or ``report``. A read-only run cannot make a diff, so it is
    always ``report``; otherwise the skill's ``output`` or ``diff``."""
    if profile == "read-only":
        return "report"
    if skill_output is None:
        return "diff"
    if skill_output not in ("diff", "report"):
        raise ValueError(f"skill output {skill_output!r} is not 'diff' or 'report'")
    return skill_output


def skill_registry(tools: Any, profile: str) -> ToolRegistry:
    """Built-in tools limited to the skill's ``tools`` list (all when unset).
    A read-only run gets only the read-only tools: the model never sees a
    tool the gate would deny."""
    reg = default_registry()
    names = list(tools) if isinstance(tools, (list, tuple)) else reg.names()
    if profile == "read-only":
        names = [n for n in names if n in reg and reg.get(n).read_only]
    return reg.subset(names)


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
    # repo sprints only
    branch: Optional[str] = None  # kept branch (passed sprint), else None
    diff_stat: str = ""
    loop: Optional[LoopResult] = None  # last attempt's tool loop
    output: str = "diff"  # diff: committed branch | report: read-only run, nothing committed
    report: str = ""  # report mode: the agent's final report (set when the sprint passed)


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
        *,
        provider: Any = None,
        gate: Optional[PermissionGate] = None,
        on_event: Optional[Callable[[HarnessEvent], Any]] = None,
        asker: Optional[Callable[..., bool]] = None,
        cancel: Optional[threading.Event] = None,
    ):
        """``provider``, ``gate``, ``asker``, ``cancel`` and ``on_event`` are
        used only by repo sprints (``config.repo``). Without ``provider`` the
        harness builds one with ``core.llm.provider_for``; without ``gate`` a
        PermissionGate with the config's profile and interactivity."""
        self.skill = skill
        if config is None:
            config = HarnessConfig(
                max_retries=max_retries,
                pause_on_review=pause_on_review,
                backend=backend
            )
        self.config = config
        self.max_retries = config.max_retries
        self.pause_on_review = config.pause_on_review
        self.backend = config.backend
        self.provider = provider
        self.gate = gate
        self.asker = asker
        self.on_event = on_event
        self.cancel = cancel or threading.Event()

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
        if self.config.repo:
            return self._run_repo_sprint(user_goal)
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

    # ── Repo sprint: tool loop in a git worktree ────────────────────────────

    def _run_repo_sprint(self, user_goal: str) -> TypedResult[SprintResult]:
        """Plan → Guide → [tool loop → measured sensors → judge] × retries in
        a fresh worktree. Pass: commit, keep the branch, remove the worktree
        dir. Fail or exception: discard worktree and branch (``finally``)."""
        self._messages = []
        result = SprintResult(goal=user_goal, state=HarnessState.INIT)
        cfg = self.config
        sandbox = cfg.use_sandbox
        profile = cfg.profile
        ws: Optional[SprintWorkspace] = None
        sprint_tmp: Optional[Path] = None
        mcp: Optional[McpToolset] = None
        passed = False
        committed = False
        keep = False  # set only as the try block's last step: branch fate == reported state
        handled = False  # False in finally → a BaseException (Ctrl-C, SystemExit) is passing
        stop_reason = "error"
        error: Optional[str] = None

        self._log(f"\n🚀 Repo sprint: {user_goal}")
        try:
            skill_config = getattr(self.skill, "config", None) or {}
            profile = effective_profile(cfg.profile, skill_config.get("profile"))
            if profile != cfg.profile:
                sandbox = True  # narrowed from the config's profile: never run unsandboxed
            sandbox_writes = sandbox_write_paths(skill_config.get("sandbox_writes"))
            registry = skill_registry(skill_config.get("tools"), profile)
            output = sprint_output(skill_config.get("output"), profile)
            result.output = output
            self._log(f"   Skill: {self.skill.name} | repo: {cfg.repo} | profile: {profile} | "
                      f"output: {output} | sandbox: {'on' if sandbox else 'off'} | "
                      f"max retries: {self.max_retries}")
            if sandbox_writes:
                self._log(f"   sandbox writes: {', '.join(str(p) for p in sandbox_writes)}")
            gate = self.gate or PermissionGate(profile, interactive=cfg.interactive, asker=self.asker)
            provider = self.provider
            if provider is None:
                from core.llm import provider_for
                provider = provider_for(cfg.backend, cfg.model)

            ws = create_workspace(Path(cfg.repo))
            self._log(f"🌿 Worktree {ws.path} on {ws.branch}")
            # The sprint's own temp dir: the only temp dir the sandbox lets
            # commands write (shared /tmp and $TMPDIR are not writable).
            sprint_tmp = Path(tempfile.mkdtemp(prefix="soda-sprint-")).resolve()
            sandbox_roots = self._sandbox_roots(ws.path, sprint_tmp, sandbox_writes) if sandbox else None
            mcp = self._start_mcp(skill_config.get("mcp_servers"), profile, registry)

            knowledge = self.knowledge.load_all()

            self._phase(HarnessState.PLANNING, 0)
            contract = self.planner.plan(goal=user_goal, skill_md=self.skill.skill_md, knowledge=knowledge)
            contract.status = "active"
            result.contract = contract
            planned = contract
            if profile == "read-only" and contract.verify_commands:
                # The read-only gate denies every shell command, so planner
                # commands could only fail. The skill's trusted defaults run.
                self._log(f"   read-only: ignoring {len(contract.verify_commands)} planner verify command(s)")
                planned = dataclasses.replace(contract, verify_commands=[])
            verify = resolve_verify_commands(planned, skill_config.get("verify"))
            self._log(f"   ✓ {len(contract.steps)} steps, {len(verify)} verify command(s) "
                      f"({verify[0].source if verify else 'none'})")

            self._phase(HarnessState.GUIDING, 0)
            guide = self.evaluator.guide(contract=contract, skill_md=self.skill.skill_md)

            feedback = ""
            for attempt in range(1, self.max_retries + 1):
                result.attempts = attempt
                result.evaluation = None

                self._phase(HarnessState.GENERATING, attempt)
                loop = self.generator.generate_in(
                    ws, contract, self.skill.skill_md, guide, feedback, provider, gate,
                    self._loop_listener(attempt),
                    verify_commands=[v.command for v in verify], max_rounds=cfg.max_rounds,
                    sandbox=sandbox, cancel=self.cancel, tmp_dir=sprint_tmp,
                    registry=registry, sandbox_writes=sandbox_writes, output=output,
                    sandbox_roots=sandbox_roots,
                )
                result.loop = loop
                result.implementation = loop.final_text
                stop_reason = loop.stop_reason
                self._log(f"   loop: {loop.stop_reason}, {loop.rounds} rounds, "
                          f"{len(loop.tool_calls)} tool calls, {loop.handoffs} handoffs")
                if loop.stop_reason == "cancelled" or self.cancel.is_set():
                    stop_reason = "cancelled"
                    self._log("⏹  Cancelled")
                    break

                self._phase(HarnessState.EVALUATING, attempt)
                diff_text = diff(ws)
                report = run_real_sensors(ws, contract, verify, gate=gate, sandbox=sandbox,
                                          diff_text=diff_text, tmp_dir=sprint_tmp, cancel=self.cancel,
                                          extra_writes=sandbox_writes, output=output,
                                          report_text=loop.final_text, sandbox_roots=sandbox_roots)
                for name, ok, evidence in report.checks:
                    self._emit({"type": "sensor", "name": name, "passed": ok,
                                "evidence": redact_secrets(evidence), "attempt": attempt})
                if self.cancel.is_set():
                    stop_reason = "cancelled"
                    self._log("⏹  Cancelled")
                    break
                if not report.passed:
                    self._log(f"⚠️  Sensors failed: {[n for n, ok, _ in report.checks if not ok]}")
                    feedback = self._retry_feedback(loop, report.feedback(), output)
                    continue

                self._phase("judging", attempt)
                if output == "report":
                    judged = self.evaluator.judge_report(contract, loop.final_text, report)
                else:
                    judged = self.evaluator.judge(contract, diff_text, report)
                if judged.is_ok():
                    evaluation = judged.unwrap()
                    result.evaluation = evaluation
                    self._log(f"   Score: {evaluation.score}/100 | Passed: {evaluation.passed}")
                    if evaluation.passed:
                        passed = True
                        break
                    feedback = self._retry_feedback(loop, "\n".join(evaluation.issues) or evaluation.feedback,
                                                    output)
                else:
                    self._log(f"⚠️  Judge error: {judged.error}")
                    feedback = self._retry_feedback(loop, judged.error or "", output)

            if passed and output == "report":
                # Nothing to keep: the worktree is unchanged; the report is the result.
                result.report = result.implementation
                self._log(f"✅ Passed: report ready ({len(result.report)} chars, nothing committed)")
            elif passed:
                result.diff_stat = diff_stat(ws)
                sha = commit_all(ws, f"soda: {user_goal}"[:200])
                committed = sha is not None
                passed = committed
                if committed:
                    result.branch = ws.branch
                    self._log(f"✅ Passed: branch {ws.branch} at {sha[:12]}\n{result.diff_stat}")

            loop = result.loop
            try:  # a journal write error must not turn a committed sprint into a failure
                self.journal.record(
                    goal=user_goal, contract=contract,
                    implementation=redact_secrets(result.implementation or ""),
                    evaluation=result.evaluation, success=passed,
                    extra={"repo": str(ws.repo), "branch": result.branch, "stop_reason": stop_reason,
                           "attempts": result.attempts,
                           "rounds": loop.rounds if loop else 0,
                           "tool_calls": len(loop.tool_calls) if loop else 0,
                           "handoffs": loop.handoffs if loop else 0,
                           "output": output, "diff_stat": result.diff_stat,
                           # the journal is a file on disk: no secrets the agent read
                           "report": redact_secrets(result.report) if result.report else None},
                )
            except OSError as e:
                logger.warning("journal write failed: %s", e)
            keep = committed
            handled = True
        except Exception as e:  # noqa: BLE001 — every failure ends in discard + a done event
            handled = True
            keep = passed = False
            result.branch = None  # discarded in finally
            logger.exception("repo sprint failed")
            error = f"{type(e).__name__}: {e}" if not str(e) else str(e)
            stop_reason = "error"
            self._log(f"❌ Sprint failed: {error}")
            try:
                self._record_failure(user_goal, error)
            except OSError as rec_err:
                logger.warning("could not record failure: %s", rec_err)
        finally:
            if mcp is not None:
                try:
                    mcp.close()
                except Exception as e:  # noqa: BLE001 — do not mask the sprint result
                    logger.error("could not stop MCP servers: %s", e)
            if sprint_tmp is not None:
                shutil.rmtree(sprint_tmp, ignore_errors=True)
            if ws is not None:
                try:
                    discard(ws, keep_branch=keep)
                except Exception as e:  # noqa: BLE001 — do not mask the sprint result
                    logger.error("could not clean up worktree %s: %s", ws.path, e)
            if not handled:
                # KeyboardInterrupt / SystemExit: cleaned up above; tell the
                # subscribers once, then let it propagate.
                self.state = result.state = HarnessState.FAILED
                result.branch = None
                self._log("⏹  Sprint interrupted; worktree discarded")
                self._emit({"type": "done", "state": HarnessState.FAILED.value, "stopReason": "cancelled",
                            "branch": None, "attempts": result.attempts})

        final = HarnessState.DONE if passed and error is None else HarnessState.FAILED
        if final is HarnessState.FAILED and error is None:
            self._log(f"❌ Sprint failed after {result.attempts} attempt(s); worktree discarded")
        self.state = final
        result.state = final
        result.log = self._messages
        self._emit({"type": "done", "state": final.value, "stopReason": stop_reason,
                    "branch": result.branch, "attempts": result.attempts})
        if error is not None:
            return TypedResult.fail(error)
        return TypedResult.ok(result)

    def _sandbox_roots(self, worktree: Path, sprint_tmp: Path,
                       sandbox_writes: tuple[Path, ...]) -> SandboxRoots:
        """The sprint's sandbox write roots, resolved once (see
        core/tools/sandbox.py). A ``sandbox_writes`` cache that does not
        exist is skipped: the sandbox would not let a command create it."""
        present = []
        for p in sandbox_writes:
            if p.is_dir():
                present.append(p)
            else:
                self._log(f"   sandbox writes: {p} does not exist; skipped")
        return SandboxRoots.resolve(worktree, (sprint_tmp, *present))

    def _start_mcp(self, servers: Any, profile: str,
                   registry: ToolRegistry) -> Optional[McpToolset]:
        """Start the skill's ``mcp_servers`` and add their tools
        (``server__tool``) to ``registry``. Servers run unsandboxed, so only
        under ``full`` (the gate denies remote tools in unattended
        workspace-write runs anyway), with a neutral cwd (``/``), never the
        worktree. The caller closes the toolset."""
        if not servers:
            return None
        if profile != "full":
            self._log(f"   {profile}: not starting {len(servers)} MCP server(s) (they need profile full)")
            return None
        toolset = McpToolset(servers)
        try:
            toolset.start()
            added = toolset.register_into(registry)
        except BaseException:
            toolset.close()
            raise
        self._log(f"   MCP: {len(servers)} server(s), {added} tool(s)")
        return toolset

    @staticmethod
    def _retry_feedback(loop: LoopResult, evidence: str, output: str = "diff") -> str:
        last = (loop.final_text or "").strip()
        if len(last) > RETRY_SUMMARY_MAX_CHARS:
            last = last[-RETRY_SUMMARY_MAX_CHARS:]
        summary = (f"Previous attempt: stop={loop.stop_reason}, {loop.rounds} rounds, "
                   f"{len(loop.tool_calls)} tool calls. Its last message:\n{last or '(none)'}")
        if output == "report":
            return f"{summary}\n\nFailure evidence (change no file; answer with a full report):\n{evidence}"
        return f"{summary}\n\nFailure evidence (the worktree keeps your changes):\n{evidence}"

    def _phase(self, phase: Any, attempt: int) -> None:
        name = phase.value if isinstance(phase, HarnessState) else str(phase)
        if isinstance(phase, HarnessState):
            self.state = phase
        self._log(f"▶ {name} (attempt {attempt})" if attempt else f"▶ {name}")
        self._emit({"type": "phase", "phase": name, "attempt": attempt})

    def _loop_listener(self, attempt: int) -> Callable[[AgentEvent], None]:
        def listener(event: AgentEvent) -> None:
            # The loop already redacts; redact again in case a field was missed.
            data = redact_args(event.data)
            self._emit({"type": "loop", "attempt": attempt, "kind": event.kind, "data": data})
        return listener

    def _emit(self, event: HarnessEvent) -> None:
        if self.on_event is None:
            return
        try:
            payload = _compact(event)
            json.dumps(payload)
            self.on_event(payload)
        except Exception:  # noqa: BLE001 — a UI bug must not break the sprint
            logger.warning("harness on_event failed for %s", event.get("type"), exc_info=True)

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
