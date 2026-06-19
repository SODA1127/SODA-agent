from pathlib import Path
from typing import Optional


class KnowledgeRepository:
    """지식 저장소 — docs/ 디렉토리에서 결정 기록, 실패 기록, 컨벤션을 로드."""

    def __init__(self, project_root: Optional[Path] = None):
        self.root = project_root or Path(__file__).parent.parent
        self.docs = self.root / "docs"
        self._cache: Optional[str] = None

    def load_all(self) -> str:
        if self._cache is not None:
            return self._cache
        sections = []
        for label, subdir in [
            ("Architecture Decisions", "decisions"),
            ("Known Failures (Do Not Repeat)", "failures"),
            ("Conventions", "conventions"),
            ("Domain Knowledge", "domain"),
        ]:
            content = self._load_dir(self.docs / subdir)
            if content:
                sections.append(f"## {label}\n{content}")
        self._cache = "\n\n".join(sections)
        return self._cache

    def invalidate_cache(self) -> None:
        self._cache = None

    def record_failure(self, title: str, reason: str, alternative: str) -> Path:
        """에이전트가 같은 실수를 반복하지 않도록 실패 기록 저장."""
        failures_dir = self.docs / "failures"
        failures_dir.mkdir(parents=True, exist_ok=True)

        existing = list(failures_dir.glob("*.md"))
        num = len(existing) + 1
        slug = title.lower().replace(" ", "-")[:40]
        path = failures_dir / f"{num:03d}-{slug}.md"

        path.write_text(
            f"# {num:03d}. {title}\n\n"
            f"## 실패 원인\n{reason}\n\n"
            f"## 현재 대안\n{alternative}\n\n"
            f"## 에이전트 지침\n이 방법은 시도하지 않는다.\n",
            encoding="utf-8",
        )
        self.invalidate_cache()
        return path

    def record_decision(self, title: str, decision: str, reason: str, alternatives: str = "") -> Path:
        """기술 결정(ADR) 기록."""
        decisions_dir = self.docs / "decisions"
        decisions_dir.mkdir(parents=True, exist_ok=True)

        existing = list(decisions_dir.glob("*.md"))
        num = len(existing) + 1
        slug = title.lower().replace(" ", "-")[:40]
        path = decisions_dir / f"{num:03d}-{slug}.md"

        alt_section = f"\n## 포기한 대안\n{alternatives}\n" if alternatives else ""
        path.write_text(
            f"# {num:03d}. {title}\n\n"
            f"## 결정\n{decision}\n\n"
            f"## 이유\n{reason}\n"
            f"{alt_section}",
            encoding="utf-8",
        )
        self.invalidate_cache()
        return path

    def _load_dir(self, directory: Path) -> str:
        if not directory.exists():
            return ""
        files = sorted(directory.glob("*.md"))
        parts = []
        for f in files:
            try:
                parts.append(f"### {f.stem}\n{f.read_text(encoding='utf-8')}")
            except Exception:
                pass
        return "\n\n".join(parts)