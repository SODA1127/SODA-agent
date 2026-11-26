"""rg tool: search file contents with ripgrep."""
from __future__ import annotations

import shutil
import subprocess

from core.tools.base import Tool, ToolContext, ToolResult, truncate_middle
from core.tools.paths import PathEscapeError, resolve_in_workspace
from core.tools.process import Capture, kill_group, reap, wait_for_exit

RG_TIMEOUT_S = 30
MAX_RG_OUTPUT_BYTES = 50 * 1024
MAX_RG_LINES = 2000
MAX_RG_CONTEXT = 100
MAX_RG_STDERR_BYTES = 8 * 1024
NO_FILES_SEARCHED = "No files were searched"  # rg exit 2 on an empty/filtered tree
MAX_RG_COLUMNS = 1000  # long lines (minified files) are shown as a preview


class RgTool(Tool):
    name = "rg"
    description = (
        "Search file contents in the workspace with ripgrep (regex). Returns "
        "'path:line:text'. Respects .gitignore. Optional glob filter (e.g. '*.py'), "
        f"context lines (max {MAX_RG_CONTEXT}) and ignore_case."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regular expression to search for."},
            "path": {"type": "string", "description": "File or directory, relative to the workspace. Default '.'."},
            "glob": {"type": "string", "description": "Only search files matching this glob."},
            "context": {"type": "integer", "minimum": 0, "description": "Lines of context around each match."},
            "ignore_case": {"type": "boolean", "description": "Case-insensitive search."},
        },
        "required": ["pattern"],
    }
    read_only = True

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        pattern = args.get("pattern")
        if not isinstance(pattern, str) or pattern == "":
            return ToolResult(False, "rg: 'pattern' is required")
        path = args.get("path") or "."
        try:
            target = resolve_in_workspace(str(path), ctx.cwd)
        except PathEscapeError as e:
            return ToolResult(False, f"rg: {e}")
        if not target.exists():
            return ToolResult(False, f"rg: path not found: {path}")
        rg_bin = shutil.which("rg")
        if rg_bin is None:
            return ToolResult(False, "rg: ripgrep is not installed (brew install ripgrep)")

        context = max(0, min(int(args.get("context", 0) or 0), MAX_RG_CONTEXT))
        cmd = [
            rg_bin, "--no-config", "--line-number", "--no-heading", "--color", "never",
            "--max-columns", str(MAX_RG_COLUMNS), "--max-columns-preview",
        ]
        if args.get("ignore_case"):
            cmd.append("--ignore-case")
        if context:
            cmd += ["--context", str(context)]
        glob = args.get("glob")
        if glob:
            cmd += ["--glob", str(glob)]
        cmd += ["--regexp", pattern]
        rel = target.relative_to(ctx.cwd.resolve())
        if str(rel) != ".":
            cmd += ["--", str(rel)]

        proc = subprocess.Popen(
            cmd, cwd=ctx.cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True,
        )
        out_cap = Capture(proc.stdout, MAX_RG_OUTPUT_BYTES)
        err_cap = Capture(proc.stderr, MAX_RG_STDERR_BYTES)
        try:
            finished = wait_for_exit(proc, [out_cap, err_cap], RG_TIMEOUT_S)
        except BaseException:
            kill_group(proc)
            reap(proc, [out_cap, err_cap])
            raise
        if not finished:
            kill_group(proc)
            reap(proc, [out_cap, err_cap])
            return ToolResult(False, f"rg: timed out after {RG_TIMEOUT_S}s; narrow the path or pattern")
        stderr = err_cap.text().strip()
        if proc.returncode == 1 or (proc.returncode == 2 and NO_FILES_SEARCHED in stderr):
            return ToolResult(True, "no matches")
        if proc.returncode != 0:
            return ToolResult(False, f"rg: exit {proc.returncode}: {stderr}")

        lines = out_cap.text().splitlines()
        max_lines = MAX_RG_LINES
        out = "\n".join(lines[:max_lines])
        if len(lines) > max_lines:
            out += f"\n[... truncated: {len(lines) - max_lines} more lines]"
        return ToolResult(True, truncate_middle(out, MAX_RG_OUTPUT_BYTES))
