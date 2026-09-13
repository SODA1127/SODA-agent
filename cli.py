import argparse
import sys
from pydantic import ValidationError
from core.skill_manager import SkillManager
from core.harness import Harness
from core.agents.base import ContextWindowExceededError


def main():
    try:
        parser = argparse.ArgumentParser(description="SODA-agent CLI")
        subparsers = parser.add_subparsers(dest="command")

        # List command
        subparsers.add_parser("list", help="List all available skills")

        # Run command
        run_parser = subparsers.add_parser("run", help="Run a task with a specific skill")
        run_parser.add_argument("--skill", required=True, help="The skill to use")
        run_parser.add_argument("--goal", required=True, help="The goal to achieve")

        args = parser.parse_args()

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

            harness = Harness(skill)
            results = harness.run_sprint(args.goal)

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
