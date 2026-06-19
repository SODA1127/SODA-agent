from typing import List, Dict, Any, Optional
from core.skill_manager import Skill
import json

from .agents import PlannerAgent, GeneratorAgent, EvaluatorAgent

class SprintContract:
    def __init__(self, goal: str):
        self.goal = goal
        self.requirements: List[str] = []
        self.success_criteria: List[str] = []
        self.status = "draft"

class Harness:
    def __init__(self, skill: Skill):
        self.skill = skill
        # Using specialized agent classes
        self.planner = PlannerAgent()
        self.generator = GeneratorAgent()
        self.evaluator = EvaluatorAgent()
        
    def run_sprint(self, user_goal: str):
        print(f"\n🚀 --- Starting SODA Sprint: {user_goal} ---")
        
        # 1. Planning Phase
        plan_raw = self.planner.execute(
            prompt=f"Create a detailed technical plan for: {user_goal}. Include a list of files to modify and success criteria.",
            system_prompt=self.skill.skill_md
        )
        
        # 2. Generation Phase
        implementation = self.generator.execute(
            prompt=f"Implement the following plan:\n{plan_raw}",
            system_prompt=self.skill.skill_md
        )
        
        # 3. Evaluation Phase
        evaluation = self.evaluator.execute(
            prompt=f"Verify if the implementation satisfies the plan. Respond with suggestions or 'PASS'.\nPlan: {plan_raw}\nImplementation: {implementation}",
            system_prompt=self.skill.skill_md
        )
        
        print("\n✅ --- Sprint Completed ---")
        return {
            "plan": plan_raw,
            "implementation": implementation,
            "evaluation": evaluation
        }
        

if __name__ == "__main__":
    # Example usage
    from core.skill_manager import SkillManager
    sm = SkillManager()
    sm.discover_skills()
    
    # Assuming an 'android-code-review' skill exists
    skill = sm.get_skill("code-review")
    if skill:
        harness = Harness(skill)
        harness.run_sprint("Review the latest commit in the mobile module.")
    else:
        print("No skills found. Please initialize a skill directory with SKILL.md")
