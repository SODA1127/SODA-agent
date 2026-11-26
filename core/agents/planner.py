import re
from dataclasses import dataclass, field
from typing import List
from .base import BaseAgent

# A list marker in front of a VERIFY command: "- ", "* ", "1. ", "2) ".
# Only the marker is removed, so "./gradlew test" and "2to3" stay intact.
_LIST_MARKER = re.compile(r"^(?:[-*]|\d+[.)])\s+")


@dataclass
class SprintContract:
    goal: str
    steps: List[str] = field(default_factory=list)
    success_criteria: List[str] = field(default_factory=list)
    forbidden: List[str] = field(default_factory=list)
    status: str = "draft"  # draft | active | done | failed
    # Shell commands that exit 0 when the goal is met. They come from the
    # Planner LLM, so they are untrusted: the sensors run them through the
    # permission gate (core/sensors.py).
    verify_commands: List[str] = field(default_factory=list)


class PlannerAgent(BaseAgent):
    def __init__(self, model: str = "qwen3.5-9b-claude-4.6-opus-reasoning-distilled-v2", backend: str = "lm_studio"):
        super().__init__(
            name="Planner",
            role="Technical Architect & Strategist — decomposes goals into structured sprint contracts",
            model=model,
            backend=backend,
        )

    def plan(self, goal: str, skill_md: str, knowledge: str = "") -> SprintContract:
        knowledge_section = f"\n\nKnowledge Base (decisions, failures, conventions):\n{knowledge}" if knowledge else ""
        system_prompt = f"""You are a technical planner. Given a goal and project context, create a structured sprint contract.

Project Instructions:
{skill_md}{knowledge_section}

Respond ONLY in this exact format (no extra text):
STEPS:
1. [concrete step]
2. [concrete step]

SUCCESS_CRITERIA:
- [measurable criterion]

FORBIDDEN:
- [thing to never do]

VERIFY:
- <shell command that exits 0 when done, e.g. python3 -m pytest -q>"""

        response = self.execute(
            prompt=f"Create a sprint contract for: {goal}",
            system_prompt=system_prompt
        )
        return self._parse(goal, response)

    def _parse(self, goal: str, text: str) -> SprintContract:
        contract = SprintContract(goal=goal)
        section = None

        for line in text.splitlines():
            line = line.strip()
            if line.upper().startswith("STEPS:"):
                section = "steps"
            elif line.upper().startswith("SUCCESS_CRITERIA:"):
                section = "criteria"
            elif line.upper().startswith("FORBIDDEN:"):
                section = "forbidden"
            elif line.upper().startswith("VERIFY:"):
                section = "verify"
            elif line and section == "verify":
                command = _LIST_MARKER.sub("", line).strip().strip("`").strip()
                if command:
                    contract.verify_commands.append(command)
            elif line and section:
                clean = line.lstrip("0123456789.-) ").strip()
                if clean:
                    if section == "steps":
                        contract.steps.append(clean)
                    elif section == "criteria":
                        contract.success_criteria.append(clean)
                    elif section == "forbidden":
                        contract.forbidden.append(clean)

        return contract
