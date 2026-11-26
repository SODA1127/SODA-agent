"""Workspace path guard shared by every file tool."""
from __future__ import annotations

from pathlib import Path

MAX_FILE_BYTES = 10 * 1024 * 1024


class PathEscapeError(ValueError):
    """The path resolves to a location outside the workspace directory."""


def resolve_in_workspace(path: str, cwd: Path) -> Path:
    """Resolve ``path`` against ``cwd`` and refuse anything outside ``cwd``.

    Relative paths are joined to ``cwd``. ``Path.resolve()`` follows symbolic
    links (also for a path that does not exist yet: its existing parents are
    resolved), so a link that points outside the workspace is refused.
    """
    root = Path(cwd).resolve()
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    resolved = candidate.resolve()
    if resolved != root and not resolved.is_relative_to(root):
        raise PathEscapeError(f"path escapes workspace: {path}")
    return resolved
