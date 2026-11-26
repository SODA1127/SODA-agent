import argparse
import re
import sys
from pathlib import Path
from typing import Any, Optional

from pydantic import ValidationError
from core.config import PROFILES, HarnessConfig
from core.skill_manager import SkillManager
from core.skill_manifest import PROFILE_RANK, build_index, validate_all
from core.harness import Harness, HarnessState
from core.agents.base import ContextWindowExceededError

BACKENDS = ("lm_studio", "claude", "gemini")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SODA-agent CLI")
    subparsers = parser.add_subparsers(dest="command")

    # List command
    subparsers.add_parser("list", help="List all available skills")

    # Skills commands
    skills_parser = subparsers.add_parser("skills", help="Skill manifest commands")
    skills_sub = skills_parser.add_subparsers(dest="skills_command", required=True)
    validate_parser = skills_sub.add_parser("validate", help="Validate every skill manifest; exit 1 on errors")
    validate_parser.add_argument("--dir", default=None, help="Skills directory (default: skills/)")

    # Workflow commands
    wf_parser = subparsers.add_parser("workflow", help="YAML workflows (workflows/<id>.yaml)")
    wf_sub = wf_parser.add_subparsers(dest="workflow_command", required=True)
    wf_list = wf_sub.add_parser("list", help="List workflows; exit 1 if any file is invalid")
    wf_list.add_argument("--dir", default=None, help="Workflows directory (default: workflows/)")
    wf_run = wf_sub.add_parser("run", help="Run one workflow unattended; exit 1 if a step failed")
    wf_run.add_argument("id", help="Workflow id (file name without .yaml)")
    wf_run.add_argument("--dir", default=None, help="Workflows directory (default: workflows/)")

    # Protocol servers (stdio; see core/protocols/)
    subparsers.add_parser("mcp", help="Serve the built-in tools as an MCP server on stdio (same as bin/soda-mcp)")
    subparsers.add_parser("acp", help="Run the tool loop as an ACP agent on stdio (same as bin/soda-acp)")

    # Run command
    run_parser = subparsers.add_parser("run", help="Run a task with a specific skill")
    run_parser.add_argument("--skill", required=True, help="The skill to use")
    run_parser.add_argument("--goal", required=True, help="The goal to achieve")
    run_parser.add_argument("--repo", default=None,
                            help="Target git repo: the agent edits a worktree of it with real tools")
    run_parser.add_argument("--profile", choices=PROFILES, default=None,
                            help="Permission profile for tool calls (default: the skill's profile; "
                                 "it cannot be wider than the skill's)")
    run_parser.add_argument("--backend", choices=BACKENDS, default=None,
                            help="LLM backend (default: the skill's backend, else lm_studio)")
    run_parser.add_argument("--model", default=None, help="Model name for the tool loop")
    run_parser.add_argument("--max-rounds", type=int, default=30, help="LLM calls per attempt (default 30)")
    run_parser.add_argument("--interactive", action="store_true",
                            help="Ask on the console when a tool call needs approval (default: deny)")
    run_parser.add_argument("--no-sandbox", action="store_true",
                            help="Run shell without sandbox-exec (only with --profile full)")
    return parser


def config_from_args(args: argparse.Namespace, skill: Any = None) -> HarnessConfig:
    """HarnessConfig for ``run``. Profile and backend default to the skill's
    manifest; ``--profile`` may narrow the skill's profile, never widen it
    (``ValueError``)."""
    skill_config = (getattr(skill, "config", None) or {}) if skill is not None else {}
    skill_profile = skill_config.get("profile")
    profile = args.profile or skill_profile or "workspace-write"
    if skill_profile in PROFILE_RANK and PROFILE_RANK[profile] > PROFILE_RANK[skill_profile]:
        raise ValueError(f"--profile {profile} is wider than the skill's profile {skill_profile}")
    if args.no_sandbox and profile != "full":
        raise ValueError("--no-sandbox is allowed only with --profile full")
    return HarnessConfig(
        backend=args.backend or skill_config.get("backend") or "lm_studio",
        model=args.model,
        repo=args.repo,
        profile=profile,
        max_rounds=args.max_rounds,
        interactive=args.interactive,
        sandbox=False if args.no_sandbox else None,
    )


def validate_skills(skills_dir: Optional[str]) -> int:
    """Print every skill's status. Returns the exit code (1 on any error)."""
    root = Path(skills_dir) if skills_dir else Path(__file__).resolve().parent / "skills"
    ids = sorted(build_index(root))
    errors = validate_all(root)
    for sid in ids:
        if sid in errors:
            print(f"FAIL {sid}")
            for e in errors[sid]:
                print(f"     - {e}")
        else:
            print(f"ok   {sid}")
    if errors:
        print(f"\n{len(errors)} of {len(ids)} skill(s) invalid")
        return 1
    print(f"\n{len(ids)} skill(s) valid")
    return 0


def print_repo_result(sprint) -> None:
    print("\n" + "=" * 50)
    print("SODA-AGENT REPO SPRINT")
    print("=" * 50)
    print(f"\n[GOAL]\n{sprint.goal}")
    print(f"\n[STATE] {sprint.state.value} after {sprint.attempts} attempt(s)")
    loop = sprint.loop
    if loop is not None:
        print(f"[STOP REASON] {loop.stop_reason} ({loop.rounds} rounds, "
              f"{len(loop.tool_calls)} tool calls, {loop.handoffs} handoffs)")
    if getattr(sprint, "output", "diff") == "report":
        print("\n[OUTPUT] report (read-only run, nothing committed)")
    elif sprint.branch:
        print(f"\n[BRANCH] {sprint.branch}")
        print(f"[DIFF STAT]\n{sprint.diff_stat}")
    else:
        print("\n[BRANCH] none (worktree discarded)")
    if sprint.evaluation:
        print(f"\n[EVALUATION] score {sprint.evaluation.score}, passed {sprint.evaluation.passed}")
    if getattr(sprint, "report", ""):
        print(f"\n[REPORT]\n{sprint.report}")
    elif sprint.implementation:
        print(f"\n[AGENT SUMMARY]\n{sprint.implementation}")


WORKFLOW_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")


def workflow_command(args: argparse.Namespace) -> int:
    """``workflow list`` / ``workflow run <id>``. Returns the exit code."""
    from core.workflow.executor import WORKFLOWS_DIR, WorkflowExecutor
    from core.workflow.schema import Workflow, list_workflows, load_workflow

    directory = Path(args.dir) if args.dir else WORKFLOWS_DIR
    if args.workflow_command == "list":
        found = list_workflows(directory)
        if not found:
            print(f"No workflows in {directory}")
            return 0
        bad = 0
        for wid, wf in found:
            if isinstance(wf, Workflow):
                when = f"{wf.schedule} {wf.tz or ''}".strip() if wf.schedule else wf.trigger
                kinds = ",".join(s.kind for s in wf.steps)
                print(f"{wid:28} [{when}] {len(wf.steps)} step(s): {kinds}  {wf.name}")
            else:
                bad += 1
                print(f"{wid:28} INVALID: {wf}")
        return 1 if bad else 0

    if not WORKFLOW_ID.fullmatch(args.id or ""):
        print(f"Error: invalid workflow id {args.id!r} (use [A-Za-z0-9][A-Za-z0-9._-]{{0,63}})")
        return 1
    path = directory / f"{args.id}.yaml"
    real_dir = directory.resolve()
    if path.exists() and not path.resolve().is_relative_to(real_dir):
        print(f"Error: workflow '{args.id}' resolves outside {directory}")
        return 1
    if not path.is_file():
        print(f"Error: workflow '{args.id}' not found in {directory}")
        return 1
    try:
        wf = load_workflow(path)
    except (ValidationError, ValueError) as e:
        print(f"Error: invalid workflow '{args.id}': {e}")
        return 1
    run = WorkflowExecutor().run(wf)
    print(f"[WORKFLOW] {wf.id} run {run.run_id}: {run.status}")
    for sid, res in run.steps.items():
        print(f"  {res.status:8} {sid}: {res.summary}")
    print(f"[LOG] {run.log_path}")
    return 0 if run.status == "done" else 1


def main():
    try:
        parser = build_parser()
        args = parser.parse_args()
        if args.command == "run" and args.no_sandbox and args.profile not in (None, "full"):
            parser.error("--no-sandbox is allowed only with --profile full")

        if args.command == "mcp":
            from core.protocols.mcp_server import main as mcp_main
            sys.exit(mcp_main())

        if args.command == "acp":
            from core.protocols.acp_server import main as acp_main
            sys.exit(acp_main())

        if args.command == "workflow":
            code = workflow_command(args)
            if code:
                sys.exit(code)
            return

        if args.command == "skills":
            code = validate_skills(args.dir)
            if code:
                sys.exit(code)
            return

        sm = SkillManager()
        sm.discover_skills()

        if args.command == "list":
            skills = sm.list_skills()
            if not skills:
                print("No skills found in 'skills/' directory.")
            else:
                print("Available Skills:")
                for s in skills:
                    print(f" - {s}")

        elif args.command == "run":
            skill = sm.get_skill(args.skill)
            if not skill:
                print(f"Error: Skill '{args.skill}' not found.")
                sys.exit(1)

            try:
                config = config_from_args(args, skill)
            except ValueError as e:
                parser.error(str(e))
            harness = Harness(skill, config=config)
            results = harness.run_sprint(args.goal)

            if args.repo:
                if not results.is_ok():
                    print(f"Error: sprint failed: {results.error}")
                    sys.exit(1)
                sprint = results.unwrap()
                print_repo_result(sprint)
                if sprint.state is not HarnessState.DONE:
                    sys.exit(1)
                return

            # unwrap() to get SprintResult from TypedResult[SprintResult]
            sprint = results.unwrap()

            print("\n" + "=" * 50)
            print("SODA-AGENT RESULTS")
            print("=" * 50)
            print(f"\n[GOAL]\n{sprint.goal}")
            print(f"\n[PLAN/CONTRACT Steps]")
            if sprint.contract:
                for idx, step in enumerate(sprint.contract.steps, 1):
                    print(f"{idx}. {step}")
            else:
                print("No plan contract generated.")
            print(f"\n[IMPLEMENTATION]\n{sprint.implementation}")
            print(f"\n[EVALUATION]")
            if sprint.evaluation:
                print(f"Success: {sprint.evaluation.passed}")
                print(f"Score: {sprint.evaluation.score}")
                print(f"Feedback: {sprint.evaluation.feedback}")
            else:
                print("No evaluation performed.")

        else:
            parser.print_help()

    except KeyboardInterrupt:
        print("\n\n👋 Operation cancelled by user.")
        sys.exit(0)
    except ValidationError as e:
        print("\n" + "=" * 50)
        print("SODA-AGENT CONFIGURATION VALIDATION ERROR")
        print("=" * 50)
        print(e)
        print("=" * 50)
        sys.exit(1)
    except ContextWindowExceededError as e:
        print("\n" + "=" * 50)
        print("SODA-AGENT CONTEXT WINDOW EXCEEDED")
        print("=" * 50)
        print(f"Detail: {e}")
        print("=" * 50)
        sys.exit(1)
    except Exception as e:
        import traceback
        print("\n" + "=" * 50)
        print("SODA-AGENT RUNTIME ERROR")
        print("=" * 50)
        print(f"Error Type: {type(e).__name__}")
        print(f"Detail: {str(e)}")
        print("\nTraceback:")
        traceback.print_exc()
        print("=" * 50)
        sys.exit(1)


if __name__ == "__main__":
    main()
