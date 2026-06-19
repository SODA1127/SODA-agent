from .base import BaseAgent
from .planner import SprintContract


class GeneratorAgent(BaseAgent):
    def __init__(self, model: str = "qwen3-coder-30b-a3b-instruct-mlx", backend: str = "lm_studio"):
        super().__init__(
            name="Generator",
            role="Expert Software Engineer — executes sprint plans step by step",
            model=model,
            backend=backend,
        )

    def generate(
        self,
        contract: SprintContract,
        skill_md: str,
        guide: str = "",
        feedback: str = "",
    ) -> str:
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

        return self.execute(prompt=prompt, system_prompt=system_prompt)
