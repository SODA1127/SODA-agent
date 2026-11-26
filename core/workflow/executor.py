"""Run a workflow: steps in order, each ``done``, ``failed`` or ``skipped``.

Rules:

- A step with ``if:`` runs when the condition is true, else it is skipped.
  A step without ``if:`` runs only while no earlier step failed.
- Each result is ``{status, summary, output}``, visible to later steps as
  ``steps.<id>.*`` in ``if:`` and ``{{ }}`` templates.
- Every run writes ``logs/workflows/<run-id>.jsonl``: a ``start`` row, one
  ``step`` row per step, an ``end`` row.

Step kinds:

- ``shell``: :class:`ShellTool` through an **unattended** :class:`PermissionGate`
  with profile ``full`` (built-in deny list and ``config/permissions.yaml``
  deny overrides still apply; ASK is DENY). cwd is the repo root. The
  command runs **without the OS sandbox**: workflow files are written by a
  person, and the jobs they replace need the network (Telegram, news,
  Gemini) and write outside the repo (blog, logs). Do not put model output
  in a shell step: commands are never templated. The environment is the
  shell tool's whitelist plus the step's ``env_file`` (``jobs/.env``).
  Values from that file are scrubbed from step output and logs.
- ``notify``: Telegram ``sendMessage`` with ``TELEGRAM_BOT_TOKEN`` and
  ``TELEGRAM_CHAT_ID`` from the process environment, else ``jobs/.env``.
  The token never appears in results, logs or error text.
- ``sprint``: :class:`core.harness.Harness` on a repo, unattended (ASK is
  DENY), with the skill's manifest (profile ceiling, sandbox, verify).
"""
from __future__ import annotations

import json
import logging
import os
import secrets
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

import requests

from core.llm.types import ToolCall
from core.tools.base import ToolContext
from core.tools.permission import REDACTED, PermissionGate, redact_secrets
from core.tools.shell import ShellTool
from core.workflow.expr import ExprError, evaluate, render
from core.workflow.schema import WORKFLOW_MAX_TIMEOUT_S, NotifyStep, ShellStep, SprintStep, Step, Workflow

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS_DIR = PROJECT_ROOT / "workflows"
LOG_DIR = PROJECT_ROOT / "logs" / "workflows"
ENV_FILE = PROJECT_ROOT / "jobs" / ".env"
TELEGRAM_API = "https://api.telegram.org"
TELEGRAM_TEXT_MAX = 4096
HTTP_TIMEOUT_S = 15
OUTPUT_MAX_BYTES = 64 * 1024  # kept per step (templates, CLI)
LOG_OUTPUT_MAX_CHARS = 16 * 1024  # per step in the jsonl log
SUMMARY_MAX_CHARS = 500
MIN_SCRUB_LEN = 6  # env values shorter than this are not scrubbed (too many false hits)

__all__ = ["StepResult", "WorkflowRun", "WorkflowExecutor", "read_env_file", "WORKFLOW_MAX_TIMEOUT_S"]


@dataclass
class StepResult:
    status: str  # done | failed | skipped
    summary: str = ""
    output: str = ""

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class WorkflowRun:
    run_id: str
    workflow_id: str
    status: str = "running"  # done | failed
    steps: dict[str, StepResult] = field(default_factory=dict)
    log_path: Optional[Path] = None


def read_env_file(path: Path) -> dict[str, str]:
    """``KEY=VALUE`` lines (``#`` comments, optional ``export``, matching
    quotes stripped). A missing or unreadable file is ``{}``."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return {}
    out: dict[str, str] = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        if not key or not key.replace("_", "").isalnum():
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        out[key] = value
    return out


def _cut(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n[...{len(text) - max_chars} chars cut...]"


def _first_last(text: str) -> str:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        return ""
    if len(lines) == 1:
        return lines[0]
    return f"{lines[0]} — {lines[-1]}"


class WorkflowExecutor:
    """Runs workflows. Every collaborator can be replaced for tests:
    ``gate`` (default: full, unattended, with audit log), ``harness_factory``
    (``(skill, config) -> Harness``), ``skill_lookup`` (``name -> Skill``),
    ``env_file`` (Telegram and ``env_file`` fallback)."""

    def __init__(
        self,
        repo_root: Path = PROJECT_ROOT,
        *,
        log_dir: Optional[Path] = None,
        env_file: Optional[Path] = None,
        gate: Optional[PermissionGate] = None,
        harness_factory: Optional[Callable[[Any, Any], Any]] = None,
        skill_lookup: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.log_dir = Path(log_dir) if log_dir is not None else LOG_DIR
        self.env_file = Path(env_file) if env_file is not None else ENV_FILE
        self.gate = gate or PermissionGate("full", interactive=False)
        self.harness_factory = harness_factory
        self.skill_lookup = skill_lookup
        self._secrets: set[str] = set()

    # ── public ───────────────────────────────────────────────────────────

    def run(self, wf: Workflow) -> WorkflowRun:
        now = datetime.now()
        run_id = f"{wf.id}-{now.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
        run = WorkflowRun(run_id=run_id, workflow_id=wf.id, log_path=self.log_dir / f"{run_id}.jsonl")
        ctx: dict[str, Any] = {
            "steps": {},
            "workflow": {"id": wf.id, "name": wf.name},
            "run": {"id": run_id, "date": now.strftime("%Y-%m-%d")},
        }
        self._secrets = set()
        self._log(run, {"event": "start", "workflow": wf.id, "run_id": run_id})
        logger.info("workflow %s: run %s (%d steps)", wf.id, run_id, len(wf.steps))
        failed = False
        for step in wf.steps:
            result = self._step(step, ctx, failed)
            result = StepResult(result.status, self._scrub(_cut(result.summary, SUMMARY_MAX_CHARS)),
                                self._scrub(result.output))
            run.steps[step.id] = result
            ctx["steps"][step.id] = result.to_dict()
            failed = failed or result.status == "failed"
            logger.info("workflow %s: step %s %s: %s", wf.id, step.id, result.status, result.summary)
            self._log(run, {"event": "step", "step": step.id, "kind": step.kind, "status": result.status,
                            "summary": result.summary, "output": _cut(result.output, LOG_OUTPUT_MAX_CHARS)})
        run.status = "failed" if failed else "done"
        self._log(run, {"event": "end", "status": run.status})
        return run

    # ── steps ────────────────────────────────────────────────────────────

    def _step(self, step: Step, ctx: dict, failed: bool) -> StepResult:
        if step.if_ is not None:
            try:
                if not evaluate(step.if_, ctx):
                    return StepResult("skipped", f"if: {step.if_} is false")
            except ExprError as e:
                return StepResult("failed", f"if: {e}")
        elif failed:
            return StepResult("skipped", "an earlier step failed")
        try:
            if step.shell is not None:
                return self._shell(step.id, step.shell)
            if step.notify is not None:
                return self._notify(step.notify, ctx)
            return self._sprint(step.sprint, ctx)
        except Exception as e:  # noqa: BLE001 — one broken step must not stop the log
            logger.exception("workflow step %s crashed", step.id)
            return StepResult("failed", f"{type(e).__name__}: {e}")

    def _shell(self, step_id: str, spec: ShellStep) -> StepResult:
        tool = ShellTool(max_timeout_s=WORKFLOW_MAX_TIMEOUT_S)
        call = ToolCall(f"workflow:{step_id}", tool.name, {"command": spec.command})
        auth = self.gate.authorize(call, tool, unattended=True)
        if not auth.allowed:
            return StepResult("failed", f"permission denied: {auth.reason}")
        env: dict[str, str] = {}
        if spec.env_file:
            path = self.repo_root / spec.env_file
            if not path.is_file():
                logger.warning("workflow step %s: env_file %s not found", step_id, spec.env_file)
            env = read_env_file(path)
            self._secrets.update(v for v in env.values() if len(v) >= MIN_SCRUB_LEN)
        ctx = ToolContext(cwd=self.repo_root, max_result_bytes=OUTPUT_MAX_BYTES, sandbox=False, env=env)
        r = tool.run({"command": spec.command, "timeout_s": spec.timeout_s}, ctx)
        return StepResult("done" if r.ok else "failed", _first_last(r.text), r.text)

    def _telegram_credentials(self) -> tuple[str, str]:
        file_env = read_env_file(self.env_file)
        token = os.environ.get("TELEGRAM_BOT_TOKEN") or file_env.get("TELEGRAM_BOT_TOKEN", "")
        chat = os.environ.get("TELEGRAM_CHAT_ID") or file_env.get("TELEGRAM_CHAT_ID", "")
        return token.strip(), chat.strip()

    def _notify(self, spec: NotifyStep, ctx: dict) -> StepResult:
        text = render(spec.text, ctx)
        text = self._scrub(text)
        if len(text) > TELEGRAM_TEXT_MAX:
            text = text[:TELEGRAM_TEXT_MAX - 1] + "…"
        token, chat = self._telegram_credentials()
        if token:
            self._secrets.add(token)
        if not token or not chat:
            return StepResult("failed", "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set "
                                        "(environment or jobs/.env)", text)
        url = f"{TELEGRAM_API}/bot{token}/sendMessage"
        try:
            resp = requests.post(url, json={"chat_id": chat, "text": text}, timeout=HTTP_TIMEOUT_S)
        except Exception as e:  # noqa: BLE001 — network errors carry the URL (and the token)
            return StepResult("failed", f"telegram request failed: {type(e).__name__}: {e}", text)
        try:
            body = resp.json()
        except ValueError:
            body = {}
        if resp.status_code == 200 and isinstance(body, dict) and body.get("ok"):
            return StepResult("done", f"sent to telegram ({len(text)} chars)", text)
        desc = body.get("description", "") if isinstance(body, dict) else ""
        return StepResult("failed", f"telegram HTTP {resp.status_code}: {desc}".strip(), text)

    def _sprint(self, spec: SprintStep, ctx: dict) -> StepResult:
        from core.config import HarnessConfig
        from core.harness import HarnessState

        skill = self._lookup_skill(spec.skill)
        if skill is None:
            return StepResult("failed", f"skill {spec.skill!r} not found")
        skill_config = getattr(skill, "config", None) or {}
        repo = Path(os.path.expanduser(spec.repo))
        if not repo.is_absolute():
            repo = self.repo_root / repo
        config = HarnessConfig(
            repo=str(repo.resolve()),
            profile=spec.profile or skill_config.get("profile") or "workspace-write",
            backend=spec.backend or skill_config.get("backend") or "lm_studio",
            model=spec.model,
            max_rounds=spec.max_rounds,
            max_retries=spec.max_retries,
            interactive=False,
        )
        factory = self.harness_factory
        if factory is None:
            from core.harness import Harness

            def factory(s: Any, c: Any) -> Any:
                return Harness(s, config=c)

        result = factory(skill, config).run_sprint(render(spec.goal, ctx))
        if not result.is_ok():
            return StepResult("failed", f"sprint error: {result.error}")
        sprint = result.unwrap()
        ok = sprint.state is HarnessState.DONE
        output = getattr(sprint, "report", "") or sprint.implementation or ""
        if not ok:
            summary = f"sprint failed after {sprint.attempts} attempt(s)"
        elif getattr(sprint, "output", "diff") == "report":
            summary = _first_last(sprint.report)
        else:
            stat = (sprint.diff_stat or "").strip().splitlines()
            summary = f"branch {sprint.branch}" + (f": {stat[-1].strip()}" if stat else "")
        return StepResult("done" if ok else "failed", summary, output)

    def _lookup_skill(self, name: str) -> Any:
        if self.skill_lookup is not None:
            return self.skill_lookup(name)
        from core.skill_manager import SkillManager
        sm = SkillManager()
        sm.discover_skills()
        return sm.get_skill(name)

    # ── helpers ──────────────────────────────────────────────────────────

    def _scrub(self, text: str) -> str:
        for value in sorted(self._secrets, key=len, reverse=True):
            text = text.replace(value, REDACTED)
        return redact_secrets(text)

    def _log(self, run: WorkflowRun, row: dict) -> None:
        row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **row}
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            with open(run.log_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
        except OSError as e:
            logger.warning("workflow log write failed (%s): %s", run.log_path, e)
