"""todo tool: a short task list kept in the session state (no files)."""
from __future__ import annotations

from core.tools.base import Tool, ToolContext, ToolResult

MAX_TODOS = 50
MAX_TODO_CHARS = 200
ACTIONS = ("add", "done", "list", "clear")


def render_todos(todos: list[dict]) -> str:
    """``[x] 1. text`` lines; also used by the context handoff."""
    if not todos:
        return "(no todos)"
    return "\n".join(f"[{'x' if t['done'] else ' '}] {t['id']}. {t['text']}" for t in todos)


class TodoTool(Tool):
    name = "todo"
    description = (
        "Keep a short task list for this session. action: add (text), done (id), "
        f"list, clear. Max {MAX_TODOS} items, {MAX_TODO_CHARS} chars each."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": list(ACTIONS)},
            "text": {"type": "string", "description": "Item text (for add)."},
            "id": {"type": "integer", "description": "Item id (for done)."},
        },
        "required": ["action"],
    }
    read_only = True  # touches only session state, never files

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        todos: list[dict] = ctx.state.setdefault("todos", [])
        action = args.get("action")
        if action == "list":
            return ToolResult(True, render_todos(todos))
        if action == "clear":
            todos.clear()
            ctx.state["todo_next_id"] = 1
            return ToolResult(True, render_todos(todos))
        if action == "add":
            text = str(args.get("text") or "").strip()
            if not text:
                return ToolResult(False, "todo: 'text' is required for add")
            if len(text) > MAX_TODO_CHARS:
                return ToolResult(False, f"todo: text too long ({len(text)} > {MAX_TODO_CHARS} chars)")
            if len(todos) >= MAX_TODOS:
                return ToolResult(False, f"todo: list is full ({MAX_TODOS} items); clear or finish items first")
            next_id = ctx.state.get("todo_next_id", len(todos) + 1)
            todos.append({"id": next_id, "text": text, "done": False})
            ctx.state["todo_next_id"] = next_id + 1
            return ToolResult(True, render_todos(todos))
        if action == "done":
            if args.get("id") is None:
                return ToolResult(False, "todo: 'id' is required for done")
            item_id = int(args["id"])
            for t in todos:
                if t["id"] == item_id:
                    t["done"] = True
                    return ToolResult(True, render_todos(todos))
            return ToolResult(False, f"todo: no item with id {item_id}")
        return ToolResult(False, f"todo: unknown action {action!r}; use one of {', '.join(ACTIONS)}")
