"""Provider for OpenAI-compatible ``/chat/completions`` endpoints (LM Studio, Gemini)."""
from __future__ import annotations

import json
import os
import uuid
from typing import Any

from core.llm import http
from core.llm.types import Completion, ContextOverflowError, LLMError, Message, ToolCall

LM_STUDIO_BASE_URL = "http://localhost:1234/v1"
GEMINI_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai"
# Gemini accepts ~1M tokens, but a full window per round is costly. Hand off
# at 200k instead; pass max_context_tokens to raise it.
GEMINI_CONTEXT_TOKENS = 200_000
ERROR_PREFIX = "[error] "
OVERFLOW_MARKERS = ("context", "maximum context", "too many tokens")
_FINISH = {"stop": "stop", "tool_calls": "tool_calls", "function_call": "tool_calls", "length": "length"}


def _to_wire(m: Message) -> dict:
    if m.role == "tool":
        # The OpenAI format has no error flag on tool results; mark it in the text.
        text = m.text if m.ok else ERROR_PREFIX + m.text
        return {"role": "tool", "tool_call_id": m.tool_call_id, "content": text}
    if m.role == "assistant" and m.tool_calls:
        return {
            "role": "assistant",
            "content": m.text or None,
            "tool_calls": [
                {"id": c.id, "type": "function",
                 "function": {"name": c.name, "arguments": json.dumps(c.args, ensure_ascii=False)}}
                for c in m.tool_calls
            ],
        }
    return {"role": m.role, "content": m.text}


def _parse_args(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if raw is None or raw == "":
        return {}
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return {"_raw": str(raw)}
    return parsed if isinstance(parsed, dict) else {"_raw": str(raw)}


def _parse_tool_calls(raw_calls: Any) -> list[ToolCall]:
    calls: list[ToolCall] = []
    for raw in raw_calls or []:
        fn = raw.get("function") or {}
        # The tool loop pairs results by id, so every call needs a unique one.
        call_id = raw.get("id") or f"call_{uuid.uuid4().hex[:24]}"
        calls.append(ToolCall(call_id, str(fn.get("name", "")), _parse_args(fn.get("arguments"))))
    return calls


class OpenAICompatProvider:
    def __init__(self, base_url: str, model: str, api_key: str | None = None,
                 timeout_s: float = 240, max_context_tokens: int = 32_000) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.max_context_tokens = max_context_tokens

    @classmethod
    def for_backend(cls, backend: str, model: str, **kwargs: Any) -> OpenAICompatProvider:
        if backend == "lm_studio":
            return cls(LM_STUDIO_BASE_URL, model, **kwargs)
        if backend == "gemini":
            key = kwargs.pop("api_key", None) or os.environ.get("GEMINI_API_KEY", "")
            if not key:
                raise ValueError("GEMINI_API_KEY not set")
            kwargs.setdefault("max_context_tokens", GEMINI_CONTEXT_TOKENS)
            return cls(GEMINI_BASE_URL, model, api_key=key, **kwargs)
        raise ValueError(f"not an OpenAI-compatible backend: {backend!r}")

    def tool_schemas(self, registry: Any) -> list[dict]:
        return registry.openai_schemas()

    def complete(self, messages: list[Message], tools: list[dict],
                 max_output_tokens: int = 4096) -> Completion:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [_to_wire(m) for m in messages],
            "max_tokens": max_output_tokens,
        }
        if tools:
            payload["tools"] = tools
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        status, body = http.post_json(f"{self.base_url}/chat/completions", payload, headers, self.timeout_s)
        if status != 200:
            if status == 400 and any(k in body.lower() for k in OVERFLOW_MARKERS):
                raise ContextOverflowError(f"HTTP 400: {body[:http.ERROR_PREVIEW_CHARS]}")
            raise http.http_error(status, body)
        return self._parse(http.parse_json(body))

    @staticmethod
    def _parse(data: Any) -> Completion:
        try:
            choice = data["choices"][0]
            msg = choice["message"]
        except (KeyError, IndexError, TypeError) as e:
            raise LLMError(f"malformed completion: {type(e).__name__}: {e}") from e
        calls = _parse_tool_calls(msg.get("tool_calls"))
        finish = _FINISH.get(choice.get("finish_reason") or "", "stop")
        if calls:
            finish = "tool_calls"
        usage = data.get("usage") or {}
        return Completion(msg.get("content") or "", calls, finish, usage)
