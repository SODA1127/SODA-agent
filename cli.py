import argparse
import sys
from core.skill_manager import SkillManager
from core.harness import Harness

def main():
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
        
        print("\n" + "="*50)
        print("SODA-AGENT RESULTS")
        print("="*50)
        print(f"\n[PLAN]\n{results['plan']}")
        print(f"\n[IMPLEMENTATION]\n{results['implementation']}")
        print(f"\n[EVALUATION]\n{results['evaluation']}")

    else:
        parser.print_help()

if __name__ == "__main__":
    main()
