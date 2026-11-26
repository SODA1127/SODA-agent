"""Events a tool loop emits for UIs (CLI, ACP, web console) to follow."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Events go to the web console / ACP: keep each one small.
EVENT_TEXT_MAX_CHARS = 2000


@dataclass
class AgentEvent:
    kind: str  # "message" | "tool_call" | "tool_update" | "permission_ask" | "handoff" | "done"
    data: dict = field(default_factory=dict)


def compact(value: Any, max_chars: int = EVENT_TEXT_MAX_CHARS) -> Any:
    """JSON-safe copy with long strings cut in the middle."""
    if isinstance(value, str):
        if len(value) <= max_chars:
            return value
        half = max_chars // 2
        return f"{value[:half]}\n[...{len(value) - max_chars} chars cut...]\n{value[-half:]}"
    if isinstance(value, dict):
        return {str(k): compact(v, max_chars) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [compact(v, max_chars) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return compact(str(value), max_chars)
