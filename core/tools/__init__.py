"""Tool layer for tool-calling agents (port of block/buzz `buzz-dev-mcp`).

Every tool returns a :class:`~core.tools.base.ToolResult` and never raises.
"""
from __future__ import annotations

from core.tools.base import MAX_RESULT_BYTES, Tool, ToolContext, ToolResult, truncate_middle
from core.tools.paths import PathEscapeError, resolve_in_workspace
from core.tools.registry import ToolRegistry, default_registry

__all__ = [
    "MAX_RESULT_BYTES",
    "PathEscapeError",
    "Tool",
    "ToolContext",
    "ToolRegistry",
    "ToolResult",
    "default_registry",
    "resolve_in_workspace",
    "truncate_middle",
]
