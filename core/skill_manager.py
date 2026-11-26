import logging
import yaml
from pathlib import Path
from typing import Dict, List, Optional

from pydantic import ValidationError

from core.skill_manifest import (
    BACKENDS,
    CATEGORIES,
    ManifestError,
    ResolvedSkill,
    SkillManifest,
    build_index,
    format_validation_error,
    resolve,
)

logger = logging.getLogger(__name__)

VALID_BACKENDS = set(BACKENDS)
VALID_CATEGORIES = set(CATEGORIES)


class SkillValidationError(ValueError):
    """Raised when a skill's configuration is invalid."""


class Skill:
    """A skill directory. ``name`` is the directory name, ``id`` the path
    under ``skills/`` (``android/code-review``). ``manifest`` is set when the
    skill was resolved by :class:`SkillManager` (``extends`` merged); then
    ``config`` is the manifest as a dict and ``skill_md`` the merged text."""

    def __init__(self, name: str, path: Path, skill_id: Optional[str] = None):
        self.name = name
        self.path = path
        self.id = skill_id or name
        self.manifest: Optional[SkillManifest] = None
        self.config = self._load_config()
        self.skill_md = self._load_skill_md()

    @classmethod
    def from_resolved(cls, path: Path, resolved: ResolvedSkill) -> "Skill":
        skill = cls.__new__(cls)
        skill.name = Path(path).name
        skill.path = Path(path)
        skill.id = resolved.manifest.id
        skill.manifest = resolved.manifest
        skill.config = resolved.manifest.as_config()
        skill.skill_md = resolved.skill_md
        return skill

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
        """Validate SKILL.md and config.yaml against the manifest schema
        (core/skill_manifest.py). Returns a list of error messages.

        A Skill built by :meth:`SkillManager.discover_skills` is already
        resolved (``extends`` merged); this method checks only this
        directory's own files.
        """
        errors: List[str] = []
        if not self.skill_md.strip():
            errors.append("SKILL.md is missing or empty")
        if self.manifest is not None:
            return errors
        try:
            SkillManifest(**self.config)
        except ValidationError as e:
            errors.extend(format_validation_error(e))
        except (TypeError, ValueError) as e:
            errors.append(str(e))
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
    """Finds skills under ``skills/``, keyed by id (``android/code-review``).

    ``get_skill`` also accepts the directory name (``code-review``) when only
    one skill has it.
    """

    def __init__(self, skills_dir: str = "skills"):
        # Determine the project root based on this file's location (core/skill_manager.py)
        project_root = Path(__file__).parent.parent.absolute()
        self.skills_dir = project_root / skills_dir
        self.skills: Dict[str, Skill] = {}

    def discover_skills(self):
        """Load every valid skill (manifest checked, ``extends`` merged).
        Invalid skills are logged and skipped."""
        index = build_index(self.skills_dir)
        for skill_id in sorted(index):
            try:
                resolved = resolve(skill_id, index)
            except ManifestError as e:
                logger.warning("Skipping invalid skill '%s': %s", skill_id, e)
                continue
            self.skills[skill_id] = Skill.from_resolved(index[skill_id].path, resolved)

    def load_all(self) -> Dict[str, Skill]:
        """Discover and load all skills. Returns the skills dictionary."""
        self.discover_skills()
        return self.skills

    def get_skill(self, name: str) -> Optional[Skill]:
        """A skill by id, or by directory name if exactly one skill has it."""
        if name in self.skills:
            return self.skills[name]
        matches = [s for s in self.skills.values() if s.name == name]
        if len(matches) == 1:
            return matches[0]
        if len(matches) > 1:
            logger.warning("Skill name '%s' is ambiguous: %s", name, sorted(s.id for s in matches))
        return None

    def list_skills(self) -> List[str]:
        """Return a sorted list of loaded skill ids."""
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
