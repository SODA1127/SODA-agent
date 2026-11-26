"""Provider-neutral chat types shared by every LLM provider and the tool loop.

Tool results live in ``Message(role="tool", tool_call_id=..., text=..., ok=...)``;
the tool-level result type is :class:`core.tools.base.ToolResult`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


@dataclass
class Message:
    role: str  # "system" | "user" | "assistant" | "tool"
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)  # assistant
    tool_call_id: str | None = None  # tool
    ok: bool = True  # tool


@dataclass
class Completion:
    text: str
    tool_calls: list[ToolCall]
    finish: str  # "stop" | "tool_calls" | "length"
    usage: dict = field(default_factory=dict)


class LLMError(RuntimeError):
    """A provider call failed (HTTP error, network error, bad response)."""


class ContextOverflowError(LLMError):
    """The request did not fit the model's context window."""


@runtime_checkable
class LLMProvider(Protocol):
    max_context_tokens: int

    def complete(self, messages: list[Message], tools: list[dict],
                 max_output_tokens: int = 4096) -> Completion: ...

    def tool_schemas(self, registry: Any) -> list[dict]: ...
