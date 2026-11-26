from __future__ import annotations

import pytest
import requests

from core.llm.anthropic import ANTHROPIC_URL, AnthropicProvider
from core.llm.types import ContextOverflowError, LLMError, Message, ToolCall
from core.tools.registry import default_registry
from tests.fakes import FakeHTTPResponse, PostRecorder


def _ok(content: list[dict], stop: str = "end_turn", usage: dict | None = None) -> FakeHTTPResponse:
    return FakeHTTPResponse(200, {
        "id": "msg_1", "type": "message", "role": "assistant",
        "content": content, "stop_reason": stop,
        "usage": usage or {"input_tokens": 3, "output_tokens": 1},
    })


@pytest.fixture
def post(monkeypatch):
    def install(*responses):
        rec = PostRecorder(*responses)
        monkeypatch.setattr(requests, "post", rec)
        return rec
    return install


def _provider(**kw) -> AnthropicProvider:
    kw.setdefault("api_key", "sk-test")
    return AnthropicProvider("claude-sonnet-4-6", **kw)


def test_defaults_and_env_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "envkey")
    p = AnthropicProvider("claude-x")
    assert p.api_key == "envkey"
    assert p.max_context_tokens == 200_000
    assert p.timeout_s == 240


def test_missing_key_rejected(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ValueError):
        AnthropicProvider("claude-x")


def test_request_shape(post):
    rec = post(_ok([{"type": "text", "text": "done"}]))
    msgs = [
        Message("system", "be careful"),
        Message("user", "fix it"),
        Message("assistant", "looking", tool_calls=[
            ToolCall("t1", "shell", {"command": "ls"}),
            ToolCall("t2", "tree", {}),
        ]),
        Message("tool", "a.txt", tool_call_id="t1", ok=True),
        Message("tool", "denied", tool_call_id="t2", ok=False),
        Message("user", "Continue exactly where you stopped."),
    ]
    tools = [{"name": "shell", "description": "d", "input_schema": {"type": "object"}}]
    _provider().complete(msgs, tools, max_output_tokens=77)

    call = rec.calls[0]
    assert call["url"] == ANTHROPIC_URL == "https://api.anthropic.com/v1/messages"
    h = call["headers"]
    assert h["x-api-key"] == "sk-test"
    assert h["anthropic-version"] == "2023-06-01"
    assert call["timeout"] == 240
    body = call["json"]
    assert body["model"] == "claude-sonnet-4-6"
    assert body["max_tokens"] == 77
    assert body["system"] == "be careful"
    assert body["tools"] == tools
    m = body["messages"]
    assert [x["role"] for x in m] == ["user", "assistant", "user"]
    assert m[0]["content"] == [{"type": "text", "text": "fix it"}]
    assert m[1]["content"] == [
        {"type": "text", "text": "looking"},
        {"type": "tool_use", "id": "t1", "name": "shell", "input": {"command": "ls"}},
        {"type": "tool_use", "id": "t2", "name": "tree", "input": {}},
    ]
    # consecutive tool messages (and a following user text) share one user turn
    assert m[2]["content"] == [
        {"type": "tool_result", "tool_use_id": "t1", "content": "a.txt", "is_error": False},
        {"type": "tool_result", "tool_use_id": "t2", "content": "denied", "is_error": True},
        {"type": "text", "text": "Continue exactly where you stopped."},
    ]


def test_no_system_no_tools_omitted(post):
    rec = post(_ok([{"type": "text", "text": "x"}]))
    _provider().complete([Message("user", "hi")], [])
    assert "system" not in rec.last_json
    assert "tools" not in rec.last_json


def test_assistant_tool_only_has_no_empty_text_block(post):
    rec = post(_ok([{"type": "text", "text": "x"}]))
    _provider().complete([
        Message("user", "hi"),
        Message("assistant", "", tool_calls=[ToolCall("t1", "tree", {})]),
        Message("tool", "", tool_call_id="t1"),
    ], [])
    blocks = rec.last_json["messages"][1]["content"]
    assert blocks == [{"type": "tool_use", "id": "t1", "name": "tree", "input": {}}]


@pytest.mark.parametrize("text", ["\n\n", " ", "\t\n "])
def test_whitespace_only_text_is_not_sent_with_tool_use(post, text):
    rec = post(_ok([{"type": "text", "text": "x"}]))
    _provider().complete([
        Message("user", "hi"),
        Message("assistant", text, tool_calls=[ToolCall("t1", "tree", {})]),
        Message("tool", "r", tool_call_id="t1"),
    ], [])
    blocks = rec.last_json["messages"][1]["content"]
    assert blocks == [{"type": "tool_use", "id": "t1", "name": "tree", "input": {}}]


def test_whitespace_only_assistant_gets_placeholder_text(post):
    rec = post(_ok([{"type": "text", "text": "x"}]))
    _provider().complete([Message("user", "hi"), Message("assistant", "\n\n"), Message("user", "go")], [])
    blocks = rec.last_json["messages"][1]["content"]
    assert len(blocks) == 1 and blocks[0]["type"] == "text" and blocks[0]["text"].strip()


def test_empty_assistant_gets_placeholder_text(post):
    rec = post(_ok([{"type": "text", "text": "x"}]))
    _provider().complete([Message("user", "hi"), Message("assistant", ""), Message("user", "go")], [])
    blocks = rec.last_json["messages"][1]["content"]
    assert len(blocks) == 1 and blocks[0]["type"] == "text" and blocks[0]["text"]


def test_parse_text_and_tool_use(post):
    post(_ok([
        {"type": "text", "text": "Let me "},
        {"type": "text", "text": "look."},
        {"type": "tool_use", "id": "toolu_1", "name": "rg", "input": {"pattern": "x"}},
    ], stop="tool_use", usage={"input_tokens": 9, "output_tokens": 4}))
    c = _provider().complete([Message("user", "hi")], [])
    assert c.text == "Let me look."
    assert c.tool_calls == [ToolCall("toolu_1", "rg", {"pattern": "x"})]
    assert c.finish == "tool_calls"
    assert c.usage == {"input_tokens": 9, "output_tokens": 4}


@pytest.mark.parametrize("stop,expected", [
    ("tool_use", "tool_calls"), ("max_tokens", "length"), ("end_turn", "stop"),
    ("stop_sequence", "stop"), (None, "stop"),
])
def test_stop_reason_mapping(post, stop, expected):
    post(_ok([{"type": "text", "text": "x"}], stop=stop))
    assert _provider().complete([Message("user", "hi")], []).finish == expected


@pytest.mark.parametrize("msg", [
    "prompt is too long: 210000 tokens > 200000 maximum",
    "input length and `max_tokens` exceed context limit: 197000 + 4096 > 200000, "
    "decrease input length or `max_tokens` and try again",
])
def test_context_overflow(post, msg):
    post(FakeHTTPResponse(400, {"type": "error", "error": {
        "type": "invalid_request_error", "message": msg}}))
    with pytest.raises(ContextOverflowError):
        _provider().complete([Message("user", "hi")], [])


def test_other_errors(post):
    post(FakeHTTPResponse(400, {"error": {"message": "tools.0: bad schema"}}))
    with pytest.raises(LLMError) as ei:
        _provider().complete([Message("user", "hi")], [])
    assert not isinstance(ei.value, ContextOverflowError)
    post(FakeHTTPResponse(529, {"error": {"message": "overloaded"}}))
    with pytest.raises(LLMError, match="529"):
        _provider().complete([Message("user", "hi")], [])
    post(requests.exceptions.ReadTimeout("slow"))
    with pytest.raises(LLMError):
        _provider().complete([Message("user", "hi")], [])


def test_tool_schemas_uses_anthropic_format():
    reg = default_registry()
    assert _provider().tool_schemas(reg) == reg.anthropic_schemas()
