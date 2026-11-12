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
        # ⚠️ config.yaml 은 exists() 를 통과해도 읽기가 실패할 수 있다 — 권한 없음,
        #    깨진 심볼릭 링크, UTF-8 이 아닌 바이트. 또 파싱이 성공해도 최상위가
        #    매핑이 아닐 수 있다(문자열, 리스트). 그러면 validate() 의
        #    self.config.get(...) 이 AttributeError 로 터진다.
        #    Skill() 은 discover_skills 의 try 밖에서 만들어지므로 스킬 하나 때문에
        #    **나머지 멀쩡한 스킬의 발견까지 전부 중단된다.**
        #    어느 경우든 경고만 남기고 빈 설정으로 취급한다.
        #
        #    인코딩도 못 박는다. 기본값은 로케일을 타서 같은 파일이 환경에 따라
        #    다르게 읽힌다.
        config_path = self.path / "config.yaml"
        if not config_path.exists():
            return {}
        try:
            with open(config_path, "r", encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except (yaml.YAMLError, OSError, UnicodeDecodeError) as e:
            logger.warning("Failed to read %s: %s", config_path, e)
            return {}
        if data is None:
            return {}
        if not isinstance(data, dict):
            logger.warning(
                "Ignoring %s: top-level must be a mapping, got %s",
                config_path, type(data).__name__,
            )
            return {}
        return data

    def _load_skill_md(self) -> str:
        # ⚠️ 옆의 _load_config 는 실패를 잡아 경고만 남기는데 여기는 맨몸이었다.
        #    exists() 를 통과해도 읽기는 실패할 수 있다 — 권한 없음, 깨진 심볼릭
        #    링크, UTF-8 이 아닌 바이트. 그러면 스킬 하나 때문에 Skill 생성 자체가
        #    터져 **나머지 멀쩡한 스킬까지 같이 죽는다.**
        #    읽기 실패는 "SKILL.md 가 비어 있다" 와 같게 다룬다 — validate() 가
        #    그 경우를 이미 오류로 잡아 준다.
        #
        #    인코딩도 못 박는다. 기본값은 로케일을 타서 같은 파일이 환경에 따라
        #    다르게 읽힌다.
        skill_md_path = self.path / "SKILL.md"
        if not skill_md_path.exists():
            return ""
        try:
            return skill_md_path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as e:
            logger.warning("Failed to read %s: %s", skill_md_path, e)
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
        """Return a sorted list of loaded skills names."""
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
