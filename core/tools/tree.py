"""tree tool: show the directory structure of the workspace."""
from __future__ import annotations

import os
from pathlib import Path

from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.paths import PathEscapeError, resolve_in_workspace

DEFAULT_TREE_DEPTH = 3
MAX_TREE_DEPTH = 50
MAX_TREE_LINES = 2000
EXCLUDED_DIRS = frozenset({".git", "node_modules", "__pycache__", ".soda-worktrees"})


class TreeTool(Tool):
    name = "tree"
    description = (
        "Show the directory tree of a workspace path. Skips .git, node_modules, "
        f"__pycache__ and .soda-worktrees. depth defaults to {DEFAULT_TREE_DEPTH} (max {MAX_TREE_DEPTH})."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Directory, relative to the workspace. Default '.'."},
            "depth": {"type": "integer", "minimum": 1, "description": "Maximum depth to show."},
        },
    }
    read_only = True

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        path = args.get("path") or "."
        depth = max(1, min(int(args.get("depth", DEFAULT_TREE_DEPTH)), MAX_TREE_DEPTH))
        try:
            root = resolve_in_workspace(str(path), ctx.cwd)
        except PathEscapeError as e:
            return ToolResult(False, f"tree: {e}")
        if not root.is_dir():
            return ToolResult(False, f"tree: not a directory: {path}")

        max_lines = MAX_TREE_LINES
        lines: list[str] = [f"{path.rstrip('/') or '.'}/"]
        truncated = False

        def walk(directory: Path, level: int) -> None:
            nonlocal truncated
            try:
                with os.scandir(directory) as it:
                    entries = sorted(it, key=lambda e: e.name)
            except OSError as e:
                lines.append(f"{'  ' * level}[unreadable: {e.strerror}]")
                return
            for entry in entries:
                if len(lines) >= max_lines:
                    truncated = True
                    return
                indent = "  " * level
                is_link = entry.is_symlink()
                is_dir = entry.is_dir(follow_symlinks=False)
                if is_dir and entry.name in EXCLUDED_DIRS:
                    continue
                if is_link:
                    lines.append(f"{indent}{entry.name}@")
                elif is_dir:
                    lines.append(f"{indent}{entry.name}/")
                    if level < depth:
                        walk(Path(entry.path), level + 1)
                else:
                    lines.append(f"{indent}{entry.name}")
                if truncated:
                    return

        walk(root, 1)
        if truncated:
            lines.append(f"[... truncated at {max_lines} lines]")
        return ToolResult(True, "\n".join(lines))
