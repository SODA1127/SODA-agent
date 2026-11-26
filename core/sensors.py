"""Measured sensors for a sprint worktree (layer 1 of the evaluator).

Checks, in order:

1. ``diff``: the sprint changed something (``git diff base_sha``, new files
   included).
2. ``verify: <command>``: each verify command exits 0 in the worktree.
3. ``forbidden``: no ``contract.forbidden`` item (case-insensitive, items of
   5+ chars) appears in an added diff line.
4. ``python_syntax``: every added or changed ``.py`` file parses.

Verify commands have a source. ``SOURCE_SKILL`` commands come from the
skill's ``verify:`` list in config.yaml; a person wrote them, so they skip
the permission gate. Everything else (``SOURCE_PLANNER``, plain strings) is
model output: it goes through the same :class:`PermissionGate` as the
agent's shell calls, unattended (ASK counts as DENY). A denied command fails
its check without running. Every verify command, trusted or not, runs under
the OS sandbox when ``sandbox`` is on: it executes code the agent wrote.

Report mode (``output="report"``, read-only skills) replaces checks 1, 3
and 4: ``unchanged`` fails if the worktree differs from the base commit (a
report run must not change files), verify commands still run, and
``report`` fails if the agent gave no final report.

If any check fails, the evaluator returns FAIL without an LLM call and the
:meth:`RealSensorReport.feedback` text (tail of each failed check's
evidence, at most 8 KiB) goes to the next attempt.
"""
from __future__ import annotations

import ast
import logging
import threading
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.agents.planner import SprintContract
from core.llm.types import ToolCall
from core.tools.base import ToolContext
from core.tools.permission import PermissionGate
from core.tools.sandbox import SandboxRoots
from core.tools.shell import MAX_TIMEOUT_S, ShellTool
from core.workspace import SprintWorkspace, changed_files, diff

logger = logging.getLogger(__name__)

OUTPUTS = ("diff", "report")
SOURCE_SKILL = "skill"  # config.yaml verify: (human-written, trusted)
SOURCE_PLANNER = "planner"  # SprintContract.verify_commands (model output)
FEEDBACK_MAX_BYTES = 8192
EVIDENCE_MAX_BYTES = 64 * 1024
MIN_FORBIDDEN_LEN = 5
DENIED_PREFIX = "verify command denied by policy: "
CANCELLED_EVIDENCE = "cancelled before it ran"


@dataclass(frozen=True)
class VerifyCommand:
    command: str
    source: str = SOURCE_PLANNER

    @property
    def trusted(self) -> bool:
        return self.source == SOURCE_SKILL


Check = tuple[str, bool, str]  # (name, passed, evidence)


def _tail_bytes(text: str, max_bytes: int) -> str:
    data = text.encode("utf-8", errors="replace")
    if len(data) <= max_bytes:
        return text
    marker = "[...earlier output cut...]\n"
    keep = max(0, max_bytes - len(marker.encode()))
    tail = data[len(data) - keep:].decode("utf-8", errors="ignore")
    return marker + tail


@dataclass
class RealSensorReport:
    passed: bool
    checks: list[Check] = field(default_factory=list)

    def failed(self) -> list[Check]:
        return [c for c in self.checks if not c[1]]

    def feedback(self, max_bytes: int = FEEDBACK_MAX_BYTES) -> str:
        """Evidence of failed checks, the end of each kept (errors are there)."""
        failed = self.failed()
        if not failed:
            return ""
        parts: list[str] = []
        budget = max_bytes
        for i, (name, _, evidence) in enumerate(failed):
            header = f"## FAILED: {name}\n"
            room = budget // (len(failed) - i) - len(header.encode()) - 1
            body = _tail_bytes(evidence.strip(), max(room, 0))
            part = header + body + "\n"
            parts.append(part)
            budget -= len(part.encode())
        return "".join(parts).rstrip("\n")

    def summary(self, max_bytes: int = FEEDBACK_MAX_BYTES) -> str:
        """Every check with its status, evidence tails included (judge input)."""
        n = max(len(self.checks), 1)
        lines = []
        for name, ok, evidence in self.checks:
            body = _tail_bytes(evidence.strip(), max_bytes // n - 64)
            lines.append(f"[{'PASS' if ok else 'FAIL'}] {name}\n{body}")
        return "\n\n".join(lines)


def resolve_verify_commands(contract: SprintContract, skill_defaults: Any) -> list[VerifyCommand]:
    """The contract's commands (untrusted) or, if it has none, the skill's
    ``verify:`` defaults (trusted)."""
    planned = [c.strip() for c in contract.verify_commands if isinstance(c, str) and c.strip()]
    if planned:
        return [VerifyCommand(c, SOURCE_PLANNER) for c in planned]
    if isinstance(skill_defaults, str):
        skill_defaults = [skill_defaults]
    if not isinstance(skill_defaults, (list, tuple)):
        return []
    return [VerifyCommand(c.strip(), SOURCE_SKILL)
            for c in skill_defaults if isinstance(c, str) and c.strip()]


def _added_lines(diff_text: str) -> list[str]:
    return [line[1:] for line in diff_text.splitlines()
            if line.startswith("+") and not line.startswith("+++")]


def _check_forbidden(contract: SprintContract, diff_text: str) -> Check:
    added = "\n".join(_added_lines(diff_text)).lower()
    hits = [f for f in contract.forbidden
            if isinstance(f, str) and len(f.strip()) >= MIN_FORBIDDEN_LEN and f.strip().lower() in added]
    if hits:
        return ("forbidden", False,
                "added lines contain forbidden items: " + ", ".join(repr(h.strip().lower()) for h in hits))
    return ("forbidden", True, "no forbidden item in added lines")


def _check_syntax(ws: SprintWorkspace) -> Check:
    errors: list[str] = []
    checked = 0
    for rel in changed_files(ws):
        if not rel.endswith(".py"):
            continue
        path = ws.path / rel
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            errors.append(f"{rel}: unreadable: {e}")
            continue
        checked += 1
        try:
            ast.parse(source, filename=rel)
        except SyntaxError as e:
            errors.append(f"{rel}:{e.lineno}: {e.msg}")
    if errors:
        return ("python_syntax", False, "Python syntax errors:\n" + "\n".join(errors))
    return ("python_syntax", True, f"{checked} changed .py file(s) parse")


def _run_verify(index: int, cmd: VerifyCommand, ws: SprintWorkspace, gate: Any, sandbox: bool,
                timeout_s: float, tmp_dir: Path | None, cancel: threading.Event | None,
                extra_writes: tuple[Path, ...] = (), sandbox_roots: SandboxRoots | None = None) -> Check:
    name = f"verify: {cmd.command}"
    shell = ShellTool()
    args = {"command": cmd.command, "timeout_s": timeout_s}
    if not cmd.trusted:
        call = ToolCall(f"verify-{index}", shell.name, {"command": cmd.command})
        try:
            auth = gate.authorize(call, shell, unattended=True)
            allowed, reason = bool(auth.allowed), str(auth.reason)
        except Exception as e:  # noqa: BLE001 — a broken gate denies
            allowed, reason = False, f"permission check failed: {type(e).__name__}: {e}"
        if not allowed:
            logger.info("verify command denied: %s (%s)", cmd.command, reason)
            return (name, False, DENIED_PREFIX + reason)
    ctx = ToolContext(cwd=ws.path, max_result_bytes=EVIDENCE_MAX_BYTES, sandbox=sandbox, tmp_dir=tmp_dir,
                      cancel=cancel, sandbox_extra_writes=extra_writes, sandbox_roots=sandbox_roots)
    result = shell.run(args, ctx)
    return (name, result.ok, result.text)


def run_real_sensors(
    ws: SprintWorkspace,
    contract: SprintContract,
    verify_commands: Iterable[VerifyCommand | str],
    *,
    gate: Any = None,
    sandbox: bool = True,
    timeout_s: float = MAX_TIMEOUT_S,
    diff_text: str | None = None,
    tmp_dir: Path | None = None,
    cancel: threading.Event | None = None,
    extra_writes: Sequence[Path] = (),
    output: str = "diff",
    report_text: str | None = None,
    sandbox_roots: SandboxRoots | None = None,
) -> RealSensorReport:
    """Run every check. ``gate`` defaults to an unattended workspace-write gate
    without overrides or audit log. Plain strings in ``verify_commands`` are
    untrusted. ``extra_writes``: more sandbox write roots (the skill's
    ``sandbox_writes``). ``output="report"``: see the module docstring;
    ``report_text`` is the agent's final message. ``sandbox_roots``: the
    sprint's write roots, resolved once at its start; pass the same object
    the generator got, so a root swapped during the loop is caught."""
    if output not in OUTPUTS:
        raise ValueError(f"output must be one of {OUTPUTS}, got {output!r}")
    if gate is None:
        gate = PermissionGate("workspace-write", overrides_path=None, audit_path=None)
    commands: Sequence[VerifyCommand] = [
        c if isinstance(c, VerifyCommand) else VerifyCommand(str(c), SOURCE_PLANNER)
        for c in verify_commands
    ]
    checks: list[Check] = []
    text = diff(ws) if diff_text is None else diff_text
    report_mode = output == "report"
    if report_mode:
        # Known limit: the check reads ``git diff``, so it cannot see files
        # git ignores (.gitignore, .git/info/exclude) or the JUNK_PATHSPECS
        # it leaves out. A report run that writes only such paths (build
        # output, caches, a new ignored file) still counts as "unchanged".
        # The worktree is discarded after a report run, so those writes do
        # not survive the sprint; nothing in them is committed or reviewed.
        if text.strip():
            files = changed_files(ws)
            listed = "\n".join(f"- {f}" for f in files[:50]) or "(see diff)"
            checks.append(("unchanged", False, "a report run must not change files; changed:\n" + listed))
        else:
            checks.append(("unchanged", True, "worktree unchanged"))
    elif text.strip():
        checks.append(("diff", True, f"{len(_added_lines(text))} added line(s)"))
    else:
        checks.append(("diff", False, "no changes in the worktree: the sprint edited no file"))
    if commands:
        for i, cmd in enumerate(commands, 1):
            if cancel is not None and cancel.is_set():
                checks.append((f"verify: {cmd.command}", False, CANCELLED_EVIDENCE))
                continue
            checks.append(_run_verify(i, cmd, ws, gate, sandbox, timeout_s, tmp_dir, cancel,
                                      tuple(extra_writes), sandbox_roots))
    else:
        checks.append(("verify", True, "no verify command (contract and skill have none); skipped"))
    if report_mode:
        body = (report_text or "").strip()
        checks.append(("report", bool(body),
                       f"report of {len(body)} chars" if body else "the agent gave no final report"))
    else:
        checks.append(_check_forbidden(contract, text))
        checks.append(_check_syntax(ws))
    report = RealSensorReport(all(ok for _, ok, _ in checks), checks)
    logger.info("real sensors: %s (%s)", "PASS" if report.passed else "FAIL",
                ", ".join(f"{n}={'ok' if ok else 'fail'}" for n, ok, _ in checks))
    return report
