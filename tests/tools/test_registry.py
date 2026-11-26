from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.registry import (
    MAX_DESCRIPTION_BYTES,
    MAX_SCHEMA_BYTES,
    ToolRegistry,
    default_registry,
)


class _Echo(Tool):
    name = "echo"
    description = "echo back"
    input_schema = {"type": "object", "properties": {"x": {"type": "string"}}}
    read_only = True

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(True, str(args.get("x")))


def _tool(name: str, description: str = "d", schema: dict | None = None) -> Tool:
    cls = type(name.title(), (_Echo,), {"name": name, "description": description,
                                         "input_schema": schema or {"type": "object"}})
    return cls()


def test_limits():
    assert MAX_DESCRIPTION_BYTES == 1024
    assert MAX_SCHEMA_BYTES == 4096


def test_register_get_names():
    reg = ToolRegistry()
    reg.register(_Echo())
    reg.register(_tool("other"))
    assert reg.names() == ["echo", "other"]
    assert reg.get("echo").name == "echo"
    assert reg.get("missing") is None
    assert "echo" in reg
    assert len(reg) == 2


def test_duplicate_rejected():
    reg = ToolRegistry()
    reg.register(_Echo())
    with pytest.raises(ValueError):
        reg.register(_Echo())


def test_subset():
    reg = ToolRegistry()
    for n in ("a", "b", "c"):
        reg.register(_tool(n))
    sub = reg.subset(["c", "a"])
    assert sorted(sub.names()) == ["a", "c"]
    assert reg.names() == ["a", "b", "c"]
    with pytest.raises(KeyError):
        reg.subset(["zzz"])


def test_openai_schema_format():
    reg = ToolRegistry()
    reg.register(_Echo())
    assert reg.openai_schemas() == [{
        "type": "function",
        "function": {"name": "echo", "description": "echo back", "parameters": _Echo.input_schema},
    }]


def test_anthropic_schema_format():
    reg = ToolRegistry()
    reg.register(_Echo())
    assert reg.anthropic_schemas() == [
        {"name": "echo", "description": "echo back", "input_schema": _Echo.input_schema},
    ]


def test_oversized_schema_replaced():
    big = {"type": "object", "properties": {f"p{i}": {"type": "string", "description": "x" * 100}
                                             for i in range(60)}}
    assert len(json.dumps(big)) > MAX_SCHEMA_BYTES
    reg = ToolRegistry()
    reg.register(_tool("big", schema=big))
    assert reg.anthropic_schemas()[0]["input_schema"] == {"type": "object"}
    assert reg.openai_schemas()[0]["function"]["parameters"] == {"type": "object"}


def test_long_description_capped():
    reg = ToolRegistry()
    reg.register(_tool("long", description="가" * 1000))
    desc = reg.anthropic_schemas()[0]["description"]
    assert len(desc.encode("utf-8")) <= MAX_DESCRIPTION_BYTES
    assert desc.startswith("가")
    assert "�" not in desc


def test_default_registry_has_six_tools(tmp_path: Path):
    reg = default_registry()
    assert set(reg.names()) == {"shell", "read_file", "str_replace", "rg", "tree", "todo"}
    for schema in reg.anthropic_schemas():
        assert schema["input_schema"]["type"] == "object"
        assert len(json.dumps(schema["input_schema"])) <= MAX_SCHEMA_BYTES
        assert len(schema["description"].encode()) <= MAX_DESCRIPTION_BYTES
    # each call builds a fresh registry
    assert default_registry() is not reg
    ctx = ToolContext(cwd=tmp_path.resolve())
    assert reg.get("todo").run({"action": "list"}, ctx).ok
