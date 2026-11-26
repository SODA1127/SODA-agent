"""read_file tool: read a text file with line numbers."""
from __future__ import annotations

from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.paths import MAX_FILE_BYTES, PathEscapeError, resolve_in_workspace

DEFAULT_READ_OFFSET = 1
DEFAULT_READ_LIMIT = 2000


class ReadFileTool(Tool):
    name = "read_file"
    description = (
        "Read a text file in the workspace. Returns lines as '<n>\\t<line>'. "
        f"Use offset (1-based) and limit (default {DEFAULT_READ_LIMIT}) to page through long files."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path, relative to the workspace."},
            "offset": {"type": "integer", "minimum": 1, "description": "First line to read (1-based)."},
            "limit": {"type": "integer", "minimum": 1, "description": "Maximum number of lines."},
        },
        "required": ["path"],
    }
    read_only = True

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        path = args.get("path")
        if not isinstance(path, str) or not path:
            return ToolResult(False, "read_file: 'path' is required")
        offset = int(args.get("offset", DEFAULT_READ_OFFSET))
        limit = int(args.get("limit", DEFAULT_READ_LIMIT))
        if offset < 1:
            return ToolResult(False, "read_file: offset must be >= 1")
        if limit < 1:
            return ToolResult(False, "read_file: limit must be >= 1")
        try:
            target = resolve_in_workspace(path, ctx.cwd)
        except PathEscapeError as e:
            return ToolResult(False, f"read_file: {e}")
        if not target.exists():
            return ToolResult(False, f"read_file: file not found: {path}")
        if not target.is_file():
            return ToolResult(False, f"read_file: not a regular file: {path}")
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            return ToolResult(False, f"read_file: file too large ({size} bytes > {MAX_FILE_BYTES})")
        data = target.read_bytes()
        if b"\x00" in data:
            return ToolResult(False, f"read_file: binary file (contains NUL bytes): {path}")
        lines = data.decode("utf-8", errors="replace").split("\n")
        if lines and lines[-1] == "":
            lines.pop()
        if not lines:
            return ToolResult(True, "(empty file)")
        if offset > len(lines):
            return ToolResult(False, f"read_file: offset {offset} is past end of file ({len(lines)} lines)")
        end = min(offset - 1 + limit, len(lines))
        out = [f"{n}\t{lines[n - 1]}" for n in range(offset, end + 1)]
        if end < len(lines):
            out.append(f"[... more lines; use offset={end + 1}]")
        return ToolResult(True, "\n".join(out))
