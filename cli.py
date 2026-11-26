import argparse
import sys
from pydantic import ValidationError
from core.config import PROFILES, HarnessConfig
from core.skill_manager import SkillManager
from core.harness import Harness, HarnessState
from core.agents.base import ContextWindowExceededError

BACKENDS = ("lm_studio", "claude", "gemini")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="SODA-agent CLI")
    subparsers = parser.add_subparsers(dest="command")

    # List command
    subparsers.add_parser("list", help="List all available skills")

    # Run command
    run_parser = subparsers.add_parser("run", help="Run a task with a specific skill")
    run_parser.add_argument("--skill", required=True, help="The skill to use")
    run_parser.add_argument("--goal", required=True, help="The goal to achieve")
    run_parser.add_argument("--repo", default=None,
                            help="Target git repo: the agent edits a worktree of it with real tools")
    run_parser.add_argument("--profile", choices=PROFILES, default="workspace-write",
                            help="Permission profile for tool calls (default: workspace-write)")
    run_parser.add_argument("--backend", choices=BACKENDS, default="lm_studio", help="LLM backend")
    run_parser.add_argument("--model", default=None, help="Model name for the tool loop")
    run_parser.add_argument("--max-rounds", type=int, default=30, help="LLM calls per attempt (default 30)")
    run_parser.add_argument("--interactive", action="store_true",
                            help="Ask on the console when a tool call needs approval (default: deny)")
    run_parser.add_argument("--no-sandbox", action="store_true",
                            help="Run shell without sandbox-exec (only with --profile full)")
    return parser


def config_from_args(args: argparse.Namespace) -> HarnessConfig:
    return HarnessConfig(
        backend=args.backend,
        model=args.model,
        repo=args.repo,
        profile=args.profile,
        max_rounds=args.max_rounds,
        interactive=args.interactive,
        sandbox=False if args.no_sandbox else None,
    )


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
    if sprint.branch:
        print(f"\n[BRANCH] {sprint.branch}")
        print(f"[DIFF STAT]\n{sprint.diff_stat}")
    else:
        print("\n[BRANCH] none (worktree discarded)")
    if sprint.evaluation:
        print(f"\n[EVALUATION] score {sprint.evaluation.score}, passed {sprint.evaluation.passed}")
    if sprint.implementation:
        print(f"\n[AGENT SUMMARY]\n{sprint.implementation}")


def main():
    try:
        parser = build_parser()
        args = parser.parse_args()
        if args.command == "run" and args.no_sandbox and args.profile != "full":
            parser.error("--no-sandbox is allowed only with --profile full")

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

            harness = Harness(skill, config=config_from_args(args))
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
