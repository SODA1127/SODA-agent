"""str_replace tool: replace one exact occurrence of a string in a file."""
from __future__ import annotations

import difflib
import os
import stat
import tempfile
from pathlib import Path

from core.tools.base import Tool, ToolContext, ToolResult, truncate_middle
from core.tools.paths import MAX_FILE_BYTES, PathEscapeError, resolve_in_workspace

MAX_EDIT_INPUT_BYTES = 1024 * 1024  # per old_str / new_str
MAX_DIFF_BYTES = 64 * 1024
HINT_SCAN_LINES = 200
MAX_LISTED_MATCHES = 20


def _squash(s: str) -> str:
    return "".join(s.split())


def _near_match_lines(content: str, old_str: str) -> list[int]:
    """Lines in the first HINT_SCAN_LINES lines that match old_str's first
    non-blank line when all whitespace is ignored."""
    needle = next((_squash(line) for line in old_str.splitlines() if line.strip()), "")
    if not needle:
        return []
    hits = []
    for n, line in enumerate(content.splitlines()[:HINT_SCAN_LINES], start=1):
        if needle in _squash(line):
            hits.append(n)
    return hits


def _match_lines(content: str, old_str: str) -> list[int]:
    lines, start = [], 0
    while True:
        pos = content.find(old_str, start)
        if pos < 0:
            return lines
        lines.append(content.count("\n", 0, pos) + 1)
        start = pos + 1


def _diff(before: str, after: str, path: str, created: bool) -> str:
    diff = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="/dev/null" if created else f"a/{path}",
        tofile=f"b/{path}",
    )
    text = "".join(line if line.endswith("\n") else line + "\n" for line in diff)
    return truncate_middle(text.rstrip("\n"), MAX_DIFF_BYTES)


def _atomic_write(target: Path, data: bytes) -> None:
    """Write via a temp file in the same directory + os.replace.

    Readers never see a half-written file. The original file mode is kept.
    """
    mode = stat.S_IMODE(target.stat().st_mode)
    fd, tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _fmt_lines(nums: list[int]) -> str:
    shown = ", ".join(str(n) for n in nums[:MAX_LISTED_MATCHES])
    return shown + (", ..." if len(nums) > MAX_LISTED_MATCHES else "")


class StrReplaceTool(Tool):
    name = "str_replace"
    description = (
        "Edit a file by replacing old_str with new_str. old_str must occur exactly once; "
        "include enough surrounding lines to make it unique. To create a new file, "
        "pass old_str='' and the full content as new_str. Returns a unified diff."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File path, relative to the workspace."},
            "old_str": {"type": "string", "description": "Exact text to replace ('' to create a file)."},
            "new_str": {"type": "string", "description": "Replacement text."},
        },
        "required": ["path", "old_str", "new_str"],
    }
    read_only = False

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        path = args.get("path")
        old_str = args.get("old_str")
        new_str = args.get("new_str")
        if not isinstance(path, str) or not path:
            return ToolResult(False, "str_replace: 'path' is required")
        if not isinstance(old_str, str) or not isinstance(new_str, str):
            return ToolResult(False, "str_replace: 'old_str' and 'new_str' must be strings")
        for key, val in (("old_str", old_str), ("new_str", new_str)):
            if len(val.encode("utf-8")) > MAX_EDIT_INPUT_BYTES:
                return ToolResult(False, f"str_replace: {key} too large (> {MAX_EDIT_INPUT_BYTES} bytes)")
        try:
            target = resolve_in_workspace(path, ctx.cwd)
        except PathEscapeError as e:
            return ToolResult(False, f"str_replace: {e}")

        if not target.exists():
            if old_str != "":
                return ToolResult(False, f"str_replace: file not found: {path} (use old_str='' to create it)")
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "xb") as fh:  # new file: normal umask mode
                fh.write(new_str.encode("utf-8"))
            return ToolResult(True, f"created {path}\n" + _diff("", new_str, path, created=True))

        if not target.is_file():
            return ToolResult(False, f"str_replace: not a regular file: {path}")
        if old_str == "":
            return ToolResult(False, f"str_replace: {path} already exists; old_str must not be empty")
        if old_str == new_str:
            return ToolResult(False, "str_replace: old_str and new_str are identical")
        size = target.stat().st_size
        if size > MAX_FILE_BYTES:
            return ToolResult(False, f"str_replace: file too large ({size} bytes > {MAX_FILE_BYTES})")
        data = target.read_bytes()
        if b"\x00" in data:
            return ToolResult(False, f"str_replace: binary file (contains NUL bytes): {path}")
        try:
            content = data.decode("utf-8")
        except UnicodeDecodeError:
            return ToolResult(False, f"str_replace: file is not valid UTF-8: {path}")

        matches = _match_lines(content, old_str)
        if not matches:
            hints = _near_match_lines(content, old_str)
            msg = f"str_replace: old_str not found in {path}."
            if hints:
                msg += f" Similar text (ignoring whitespace) at lines {_fmt_lines(hints)}; re-read the file and copy it exactly."
            if "\r\n" in content and "\n" in old_str and "\r\n" not in old_str:
                msg += " Note: the file uses CRLF line endings; old_str uses LF (\\n) without \\r."
            return ToolResult(False, msg)
        if len(matches) > 1:
            return ToolResult(
                False,
                f"str_replace: old_str matches {len(matches)} times in {path} "
                f"(lines {_fmt_lines(matches)}); add surrounding context to make it unique.",
            )

        updated = content.replace(old_str, new_str, 1)
        try:
            _atomic_write(target, updated.encode("utf-8"))
        except OSError as e:
            return ToolResult(False, f"str_replace: write failed, file unchanged: {e}")
        return ToolResult(True, _diff(content, updated, path, created=False))
