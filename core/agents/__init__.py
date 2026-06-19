from .base import BaseAgent

class PlannerAgent(BaseAgent):
    def __init__(self, model: str = "qwen3.5-9b-claude-4.6-opus-reasoning-distilled-v2"):
        super().__init__("Planner", "Technical Architect & Strategist", model)

class GeneratorAgent(BaseAgent):
    def __init__(self, model: str = "qwen3-coder-30b-a3b-instruct-mlx"):
        super().__init__("Generator", "Expert Software Engineer", model)

class EvaluatorAgent(BaseAgent):
    def __init__(self, model: str = "qwen3-coder-30b-a3b-instruct-mlx"):
        super().__init__("Evaluator", "QA & Security Auditor", model)
