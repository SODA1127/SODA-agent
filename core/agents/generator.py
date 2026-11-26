import threading
from pathlib import Path
from collections.abc import Callable, Sequence
from typing import Any, Optional

from .base import BaseAgent
from .events import AgentEvent
from .planner import SprintContract
from .tool_loop import LoopConfig, LoopResult, ToolLoopAgent
from core.tools.base import ToolContext
from core.tools.registry import ToolRegistry, default_registry
from core.tools.sandbox import SandboxRoots

TOOL_LOOP_INSTRUCTIONS = """You work inside a git worktree of the target repository through tools.
- Change real files with the tools (str_replace to edit or create, read_file/rg/tree to look).
- Run the verify commands yourself with the shell tool and fix what fails before you stop.
- Do not only describe changes: the sprint is judged on the actual diff and the verify results.
- Network is off and writes outside the worktree fail. Do not commit or push; the harness commits.
- When everything passes, answer with a short summary of what you changed, without a tool call."""

REPORT_INSTRUCTIONS = """You work inside a git worktree of the target repository through tools, in report mode.
- Do not change any file: the run fails if the worktree differs from its base commit.
- Investigate with the read tools (read_file, rg, tree). Network is off.
- The harness runs the verify commands after you finish and shows their output to the reviewer.
- Your final answer, without a tool call, is the report: findings with file paths and line
  numbers first, then concrete recommendations. It is judged on accuracy and evidence."""


class GeneratorAgent(BaseAgent):
    def __init__(self, model: str = "qwen3-coder-30b-a3b-instruct-mlx", backend: str = "lm_studio"):
        super().__init__(
            name="Generator",
            role="Expert Software Engineer — executes sprint plans step by step",
            model=model,
            backend=backend,
        )

    def _prompts(self, contract: SprintContract, skill_md: str, guide: str, feedback: str) -> tuple[str, str]:
        steps_str = "\n".join(f"{i+1}. {s}" for i, s in enumerate(contract.steps))
        criteria_str = "\n".join(f"- {c}" for c in contract.success_criteria)
        forbidden_str = "\n".join(f"- {f}" for f in contract.forbidden) if contract.forbidden else "None"
        guide_block = f"\n\nGUIDELINES (follow these patterns):\n{guide}" if guide else ""
        retry_block = f"\n\nPREVIOUS ATTEMPT — FIX THESE ISSUES:\n{feedback}" if feedback else ""

        system_prompt = f"""You are an implementation agent. Execute the plan precisely and completely.

Project Instructions:
{skill_md}

FORBIDDEN (never do these):
{forbidden_str}{guide_block}"""

        prompt = f"""Goal: {contract.goal}

Implementation steps:
{steps_str}

Success criteria (all must be satisfied):
{criteria_str}
{retry_block}

Implement every step. Be specific and complete."""
        return system_prompt, prompt

    def generate(
        self,
        contract: SprintContract,
        skill_md: str,
        guide: str = "",
        feedback: str = "",
    ) -> str:
        system_prompt, prompt = self._prompts(contract, skill_md, guide, feedback)
        return self.execute(prompt=prompt, system_prompt=system_prompt)

    def generate_in(
        self,
        ws: Any,
        contract: SprintContract,
        skill_md: str,
        guide: str,
        feedback: str,
        provider: Any,
        gate: Any,
        on_event: Optional[Callable[[AgentEvent], Any]] = None,
        *,
        verify_commands: Sequence[str] = (),
        max_rounds: int = 30,
        sandbox: bool = True,
        cancel: Optional[threading.Event] = None,
        registry: Optional[ToolRegistry] = None,
        tmp_dir: Optional[Path] = None,
        sandbox_writes: Sequence[Path] = (),
        output: str = "diff",
        sandbox_roots: Optional[SandboxRoots] = None,
    ) -> LoopResult:
        """Run the plan with real tools in the sprint worktree ``ws`` (a
        :class:`core.workspace.SprintWorkspace` or anything with ``.path``).

        The LLM is reached only through ``provider`` (core/llm). ``feedback``
        carries the previous attempt's summary and failure evidence.
        ``sandbox_writes``: extra sandbox write roots (the skill's checked
        ``sandbox_writes``, e.g. ``~/.gradle``). ``output="report"``: the
        agent must not change files and answers with a report.
        ``sandbox_roots``: the sprint's write roots, resolved once at its
        start (see core/tools/sandbox.py); None resolves them here.
        """
        system_prompt, prompt = self._prompts(contract, skill_md, guide, feedback)
        report_mode = output == "report"
        system_prompt = f"{system_prompt}\n\n{REPORT_INSTRUCTIONS if report_mode else TOOL_LOOP_INSTRUCTIONS}"
        if verify_commands:
            listed = "\n".join(f"- {c}" for c in verify_commands)
            how = ("the harness runs them after you finish" if report_mode
                   else "run them with the shell tool; all must exit 0")
            prompt = f"{prompt}\n\nVerify commands ({how}):\n{listed}"
        ctx = ToolContext(cwd=getattr(ws, "path", ws), sandbox=sandbox, tmp_dir=tmp_dir, cancel=cancel,
                          sandbox_extra_writes=tuple(sandbox_writes), sandbox_roots=sandbox_roots)
        agent = ToolLoopAgent(
            provider,
            registry or default_registry(),
            ctx,
            gate=gate,
            config=LoopConfig(max_rounds=max_rounds),
            on_event=on_event,
            cancel=cancel,
            name="Generator",
        )
        return agent.run(prompt, system_prompt)
