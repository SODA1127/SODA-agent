"""Provider for the Anthropic Messages API (``tool_use`` / ``tool_result``).

Calls the HTTP API with ``requests``; the ``anthropic`` SDK is not needed.
"""
from __future__ import annotations

import os
from typing import Any

from core.llm import http
from core.llm.types import Completion, ContextOverflowError, LLMError, Message, ToolCall

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"
OVERFLOW_MARKERS = (
    "prompt is too long",
    "input length and `max_tokens` exceed context limit",
)
EMPTY_TEXT = "(no content)"  # the API rejects empty assistant turns
_FINISH = {"tool_use": "tool_calls", "max_tokens": "length"}


def _blocks(m: Message) -> list[dict]:
    if m.role == "tool":
        return [{"type": "tool_result", "tool_use_id": m.tool_call_id,
                 "content": m.text, "is_error": not m.ok}]
    blocks: list[dict] = []
    # The API rejects text blocks that are empty or only whitespace.
    if m.text.strip():
        blocks.append({"type": "text", "text": m.text})
    for c in m.tool_calls:
        blocks.append({"type": "tool_use", "id": c.id, "name": c.name, "input": c.args})
    if not blocks:
        blocks.append({"type": "text", "text": EMPTY_TEXT})
    return blocks


def to_wire(messages: list[Message]) -> tuple[str, list[dict]]:
    """Split out the system prompt and merge same-role turns.

    Tool messages become ``tool_result`` blocks in a user turn, so consecutive
    tool messages (and any user text after them) share one user message.
    """
    system = "\n\n".join(m.text for m in messages if m.role == "system" and m.text)
    out: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        role = "assistant" if m.role == "assistant" else "user"
        blocks = _blocks(m)
        if out and out[-1]["role"] == role:
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": blocks})
    return system, out


class AnthropicProvider:
    def __init__(self, model: str, api_key: str | None = None, timeout_s: float = 240,
                 max_context_tokens: int = 200_000) -> None:
        key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise ValueError("ANTHROPIC_API_KEY not set")
        self.model = model
        self.api_key = key
        self.timeout_s = timeout_s
        self.max_context_tokens = max_context_tokens

    def tool_schemas(self, registry: Any) -> list[dict]:
        return registry.anthropic_schemas()

    def complete(self, messages: list[Message], tools: list[dict],
                 max_output_tokens: int = 4096) -> Completion:
        system, wire = to_wire(messages)
        payload: dict[str, Any] = {"model": self.model, "max_tokens": max_output_tokens, "messages": wire}
        if system:
            payload["system"] = system
        if tools:
            payload["tools"] = tools
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": ANTHROPIC_VERSION,
            "content-type": "application/json",
        }
        status, body = http.post_json(ANTHROPIC_URL, payload, headers, self.timeout_s)
        if status != 200:
            if status == 400 and any(k in body.lower() for k in OVERFLOW_MARKERS):
                raise ContextOverflowError(f"HTTP 400: {body[:http.ERROR_PREVIEW_CHARS]}")
            raise http.http_error(status, body)
        return self._parse(http.parse_json(body))

    @staticmethod
    def _parse(data: Any) -> Completion:
        try:
            content = data["content"]
            texts: list[str] = []
            calls: list[ToolCall] = []
            for block in content:
                if block.get("type") == "text":
                    texts.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    args = block.get("input")
                    calls.append(ToolCall(block["id"], block["name"], args if isinstance(args, dict) else {}))
        except (KeyError, TypeError, AttributeError) as e:
            raise LLMError(f"malformed message: {type(e).__name__}: {e}") from e
        finish = _FINISH.get(data.get("stop_reason") or "", "stop")
        return Completion("".join(texts), calls, finish, data.get("usage") or {})
