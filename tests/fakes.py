"""Test doubles shared by LLM and agent tests. No network."""
from __future__ import annotations

import json
from typing import Any

from core.llm.types import Completion, Message


class ScriptedProvider:
    """Returns the scripted completions in order and records every call.

    An item that is an exception instance is raised instead of returned.
    """

    def __init__(self, completions: list[Completion | BaseException],
                 max_context_tokens: int = 32_000) -> None:
        self.completions = list(completions)
        self.max_context_tokens = max_context_tokens
        self.model = "scripted"
        self.calls: list[list[Message]] = []
        self.tools_seen: list[list[dict]] = []

    def complete(self, messages: list[Message], tools: list[dict],
                 max_output_tokens: int = 4096) -> Completion:
        self.calls.append(list(messages))
        self.tools_seen.append(list(tools))
        if not self.completions:
            raise AssertionError("ScriptedProvider: no completions left")
        item = self.completions.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def tool_schemas(self, registry: Any) -> list[dict]:
        return registry.openai_schemas()


class FakeHTTPResponse:
    """Minimal stand-in for a streamed ``requests.Response``."""

    def __init__(self, status_code: int = 200, body: Any = None, raw: bytes | None = None,
                 chunk_size: int = 1024 * 1024) -> None:
        self.status_code = status_code
        if raw is None:
            raw = json.dumps(body if body is not None else {}).encode("utf-8")
        self._raw = raw
        self._chunk = chunk_size
        self.closed = False

    def iter_content(self, chunk_size: int = 1) -> Any:
        step = self._chunk
        for i in range(0, len(self._raw), step):
            yield self._raw[i:i + step]

    def close(self) -> None:
        self.closed = True


class PostRecorder:
    """Replacement for ``requests.post``: records calls, returns queued responses."""

    def __init__(self, *responses: FakeHTTPResponse | BaseException) -> None:
        self.responses = list(responses)
        self.calls: list[dict] = []

    def __call__(self, url: str, **kwargs: Any) -> FakeHTTPResponse:
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    @property
    def last_json(self) -> dict:
        return self.calls[-1]["json"]
