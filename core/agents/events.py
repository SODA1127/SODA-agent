"""Events a tool loop emits for UIs (CLI, ACP, web console) to follow."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class AgentEvent:
    kind: str  # "message" | "tool_call" | "tool_update" | "permission_ask" | "handoff" | "done"
    data: dict = field(default_factory=dict)
