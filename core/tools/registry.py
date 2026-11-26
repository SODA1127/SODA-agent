"""ToolRegistry: holds tools and renders provider tool schemas."""
from __future__ import annotations

import json
from collections.abc import Iterable

from core.tools.base import Tool
from core.tools.read_file import ReadFileTool
from core.tools.rg import RgTool
from core.tools.shell import ShellTool
from core.tools.str_replace import StrReplaceTool
from core.tools.todo import TodoTool
from core.tools.tree import TreeTool

MAX_DESCRIPTION_BYTES = 1024
MAX_SCHEMA_BYTES = 4 * 1024
FALLBACK_SCHEMA: dict = {"type": "object"}


def cap_description(text: str) -> str:
    """At most :data:`MAX_DESCRIPTION_BYTES` UTF-8 bytes (cut on a character boundary)."""
    data = text.encode("utf-8")
    if len(data) <= MAX_DESCRIPTION_BYTES:
        return text
    return data[:MAX_DESCRIPTION_BYTES].decode("utf-8", errors="ignore")


def cap_schema(schema: dict) -> dict:
    """``schema``, or ``{"type": "object"}`` when it is over :data:`MAX_SCHEMA_BYTES`."""
    if len(json.dumps(schema, ensure_ascii=False).encode("utf-8")) > MAX_SCHEMA_BYTES:
        return dict(FALLBACK_SCHEMA)
    return schema


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"tool already registered: {tool.name}")
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return list(self._tools)

    def subset(self, names: Iterable[str]) -> ToolRegistry:
        sub = ToolRegistry()
        for name in names:
            if name not in self._tools:
                raise KeyError(f"unknown tool: {name}")
            sub.register(self._tools[name])
        return sub

    def __contains__(self, name: object) -> bool:
        return name in self._tools

    def __len__(self) -> int:
        return len(self._tools)

    def openai_schemas(self) -> list[dict]:
        return [
            {
                "type": "function",
                "function": {
                    "name": t.name,
                    "description": cap_description(t.description),
                    "parameters": cap_schema(t.input_schema),
                },
            }
            for t in self._tools.values()
        ]

    def anthropic_schemas(self) -> list[dict]:
        return [
            {
                "name": t.name,
                "description": cap_description(t.description),
                "input_schema": cap_schema(t.input_schema),
            }
            for t in self._tools.values()
        ]


def default_registry() -> ToolRegistry:
    """A fresh registry with the six built-in tools."""
    reg = ToolRegistry()
    for tool in (ShellTool(), ReadFileTool(), StrReplaceTool(), RgTool(), TreeTool(), TodoTool()):
        reg.register(tool)
    return reg
