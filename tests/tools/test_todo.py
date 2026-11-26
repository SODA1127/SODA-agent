from __future__ import annotations

from pathlib import Path

import pytest

from core.tools.base import ToolContext
from core.tools.todo import MAX_TODO_CHARS, MAX_TODOS, TodoTool


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(cwd=tmp_path.resolve())


def todo(ctx: ToolContext, **args):
    return TodoTool().run(args, ctx)


def test_limits():
    assert MAX_TODOS == 50
    assert MAX_TODO_CHARS == 200
    t = TodoTool()
    assert t.name == "todo" and t.read_only is True
    assert t.input_schema["properties"]["action"]["enum"] == ["add", "done", "list", "clear"]


def test_empty_list(ctx: ToolContext):
    r = todo(ctx, action="list")
    assert r.ok
    assert "no todos" in r.text


def test_add_done_list(ctx: ToolContext):
    assert todo(ctx, action="add", text="write tests").ok
    assert todo(ctx, action="add", text="implement").ok
    r = todo(ctx, action="done", id=1)
    assert r.ok
    r = todo(ctx, action="list")
    assert r.text == "[x] 1. write tests\n[ ] 2. implement"
    assert ctx.state["todos"][0]["done"] is True


def test_done_unknown_id(ctx: ToolContext):
    todo(ctx, action="add", text="a")
    assert not todo(ctx, action="done", id=9).ok
    assert not todo(ctx, action="done").ok


def test_add_requires_text(ctx: ToolContext):
    assert not todo(ctx, action="add").ok
    assert not todo(ctx, action="add", text="   ").ok


def test_text_cap(ctx: ToolContext):
    assert todo(ctx, action="add", text="x" * MAX_TODO_CHARS).ok
    r = todo(ctx, action="add", text="x" * (MAX_TODO_CHARS + 1))
    assert not r.ok
    assert len(ctx.state["todos"]) == 1


def test_count_cap(ctx: ToolContext):
    for i in range(MAX_TODOS):
        assert todo(ctx, action="add", text=f"t{i}").ok
    r = todo(ctx, action="add", text="one too many")
    assert not r.ok
    assert len(ctx.state["todos"]) == MAX_TODOS


def test_clear(ctx: ToolContext):
    todo(ctx, action="add", text="a")
    assert todo(ctx, action="clear").ok
    assert ctx.state["todos"] == []
    todo(ctx, action="add", text="b")
    assert todo(ctx, action="list").text == "[ ] 1. b"


def test_bad_action(ctx: ToolContext):
    assert not todo(ctx, action="explode").ok
    assert not todo(ctx).ok


def test_surrogate_text_never_raises(ctx: ToolContext):
    r = todo(ctx, action="add", text="x\udc80y")
    assert r.ok
    r.text.encode("utf-8")
