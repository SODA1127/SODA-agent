import os
import yaml
from pathlib import Path
from typing import Dict, List, Optional

class Skill:
    def __init__(self, name: str, path: Path):
        self.name = name
        self.path = path
        self.config = self._load_config()
        self.skill_md = self._load_skill_md()

    def _load_config(self) -> Dict:
        config_path = self.path / "config.yaml"
        if config_path.exists():
            with open(config_path, "r") as f:
                return yaml.safe_load(f)
        return {}

    def _load_skill_md(self) -> str:
        skill_md_path = self.path / "SKILL.md"
        if skill_md_path.exists():
            with open(skill_md_path, "r") as f:
                return f.read()
        return ""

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
            self.skills[skill_name] = Skill(skill_name, parent_dir)
            print(f"Loaded skill: {skill_name}")

    def get_skill(self, name: str) -> Optional[Skill]:
        return self.skills.get(name)

    def list_skills(self) -> List[str]:
        return list(self.skills.keys())
