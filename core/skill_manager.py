import logging
import os
import yaml
from pathlib import Path
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

VALID_BACKENDS = {"lm_studio", "claude", "gemini"}
VALID_CATEGORIES = {"android", "ios", "web", "devops", "general", "tools"}


class SkillValidationError(ValueError):
    """Raised when a skill's configuration is invalid."""


class Skill:
    def __init__(self, name: str, path: Path):
        self.name = name
        self.path = path
        self.config = self._load_config()
        self.skill_md = self._load_skill_md()

    def _load_config(self) -> Dict:
        config_path = self.path / "config.yaml"
        if config_path.exists():
            try:
                with open(config_path, "r") as f:
                    return yaml.safe_load(f) or {}
            except yaml.YAMLError as e:
                logger.warning("Failed to parse %s: %s", config_path, e)
                return {}
        return {}

    def _load_skill_md(self) -> str:
        skill_md_path = self.path / "SKILL.md"
        if skill_md_path.exists():
            with open(skill_md_path, "r") as f:
                return f.read()
        return ""

    def validate(self) -> List[str]:
        """Validate skill config and SKILL.md. Returns a list of error messages."""
        errors: List[str] = []

        if not self.skill_md.strip():
            errors.append("SKILL.md is missing or empty")

        category = self.config.get("category")
        if category and category not in VALID_CATEGORIES:
            errors.append(f"Unknown category '{category}'. Valid: {sorted(VALID_CATEGORIES)}")

        backend = self.config.get("backend")
        if backend and backend not in VALID_BACKENDS:
            errors.append(f"Unknown backend '{backend}'. Valid: {sorted(VALID_BACKENDS)}")

        max_tokens = self.config.get("max_tokens")
        if max_tokens is not None:
            if not isinstance(max_tokens, int) or max_tokens <= 0:
                errors.append(f"max_tokens must be a positive int, got {max_tokens!r}")

        return errors

    def validate_or_raise(self) -> None:
        """Raise SkillValidationError if validation fails."""
        errors = self.validate()
        if errors:
            raise SkillValidationError(
                f"Skill '{self.name}' has {len(errors)} config error(s):\n"
                + "\n".join(f"  - {e}" for e in errors)
            )


class SkillManager:
    def __init__(self, skills_dir: str = "skills"):
        # Determine the project root based on this file's location (core/skill_manager.py)
        project_root = Path(__file__).parent.parent.absolute()
        self.skills_dir = project_root / skills_dir
        self.skills: Dict[str, Skill] = {}

    def discover_skills(self):
        """Recursively discover skills in the skills directory."""
        for skill_path in self.skills_dir.rglob("SKILL.md"):
            parent_dir = skill_path.parent
            skill_name = parent_dir.name
            skill = Skill(skill_name, parent_dir)
            try:
                skill.validate_or_raise()
            except SkillValidationError as e:
                logger.warning("Skipping invalid skill: %s", e)
                continue
            self.skills[skill_name] = skill

    def load_all(self) -> Dict[str, Skill]:
        """Discover and load all skills. Returns the skills dictionary."""
        self.discover_skills()
        return self.skills

    def get_skill(self, name: str) -> Optional[Skill]:
        """Retrieve a skill by name."""
        return self.skills.get(name)

    def list_skills(self) -> List[str]:
        """Return a sorted list of loaded skill names."""
        return sorted(self.skills.keys())

    def get_by_category(self, category: str) -> List[Skill]:
        """Return all skills belonging to a given category."""
        return [
            s for s in self.skills.values()
            if s.config.get("category") == category
        ]

    def get_by_backend(self, backend: str) -> List[Skill]:
        """Return all skills using a given backend."""
        return [
            s for s in self.skills.values()
            if s.config.get("backend") == backend
        ]

    def __len__(self) -> int:
        return len(self.skills)

    def __contains__(self, name: str) -> bool:
        return name in self.skills

    def __repr__(self) -> str:
        return f"SkillManager(skills={self.list_skills()})"