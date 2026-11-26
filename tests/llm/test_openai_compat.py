from __future__ import annotations

import json

import pytest
import requests

from core.llm.openai_compat import OpenAICompatProvider
from core.llm.types import Completion, ContextOverflowError, LLMError, Message, ToolCall
from core.llm import http as llm_http
from core.tools.registry import default_registry
from tests.fakes import FakeHTTPResponse, PostRecorder


def _ok(message: dict, finish: str = "stop", usage: dict | None = None) -> FakeHTTPResponse:
    return FakeHTTPResponse(200, {
        "choices": [{"message": message, "finish_reason": finish}],
        "usage": usage or {"prompt_tokens": 10, "completion_tokens": 2},
    })


@pytest.fixture
def post(monkeypatch):
    def install(*responses):
        rec = PostRecorder(*responses)
        monkeypatch.setattr(requests, "post", rec)
        return rec
    return install


def _provider(**kw) -> OpenAICompatProvider:
    return OpenAICompatProvider("http://llm.test/v1", "m1", **kw)


def test_defaults():
    p = _provider()
    assert p.timeout_s == 240
    assert p.max_context_tokens == 32_000
    assert p.model == "m1"


def test_request_shape(post):
    rec = post(_ok({"role": "assistant", "content": "hi"}))
    msgs = [
        Message("system", "sys"),
        Message("user", "do it"),
        Message("assistant", "", tool_calls=[ToolCall("c1", "shell", {"command": "ls"})]),
        Message("tool", "a.txt", tool_call_id="c1", ok=True),
        Message("assistant", "thinking", tool_calls=[ToolCall("c2", "tree", {})]),
        Message("tool", "boom", tool_call_id="c2", ok=False),
    ]
    tools = [{"type": "function", "function": {"name": "shell"}}]
    _provider(api_key="k").complete(msgs, tools, max_output_tokens=123)

    call = rec.calls[0]
    assert call["url"] == "http://llm.test/v1/chat/completions"
    assert call["timeout"] == 240
    assert call["headers"]["Authorization"] == "Bearer k"
    body = call["json"]
    assert body["model"] == "m1"
    assert body["max_tokens"] == 123
    assert body["tools"] == tools
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1] == {"role": "user", "content": "do it"}
    a = body["messages"][2]
    assert a["role"] == "assistant"
    assert a["content"] is None
    assert a["tool_calls"] == [{"id": "c1", "type": "function",
                                "function": {"name": "shell", "arguments": json.dumps({"command": "ls"})}}]
    assert body["messages"][3] == {"role": "tool", "tool_call_id": "c1", "content": "a.txt"}
    assert body["messages"][4]["content"] == "thinking"
    # ok=False has no field in the OpenAI format, so the text carries it.
    assert body["messages"][5] == {"role": "tool", "tool_call_id": "c2", "content": "[error] boom"}


def test_no_tools_and_no_key_omits_fields(post):
    rec = post(_ok({"role": "assistant", "content": "x"}))
    _provider().complete([Message("user", "hi")], [])
    assert "tools" not in rec.last_json
    assert "Authorization" not in rec.calls[0]["headers"]
    # assistant without tool calls must not send an empty tool_calls list
    rec = post(_ok({"role": "assistant", "content": "x"}))
    _provider().complete([Message("user", "hi"), Message("assistant", "ok"), Message("user", "more")], [])
    assert "tool_calls" not in rec.last_json["messages"][1]


def test_parse_text_completion(post):
    post(_ok({"role": "assistant", "content": "hello"}, usage={"prompt_tokens": 5}))
    c = _provider().complete([Message("user", "hi")], [])
    assert isinstance(c, Completion)
    assert c.text == "hello"
    assert c.tool_calls == []
    assert c.finish == "stop"
    assert c.usage == {"prompt_tokens": 5}


def test_parse_tool_calls(post):
    post(_ok({"role": "assistant", "content": None, "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "shell", "arguments": '{"command": "ls"}'}},
        {"id": "b", "type": "function", "function": {"name": "tree", "arguments": "{not json"}},
        {"id": "c", "type": "function", "function": {"name": "todo", "arguments": {"action": "list"}}},
        {"id": "d", "type": "function", "function": {"name": "tree", "arguments": ""}},
        {"id": "e", "type": "function", "function": {"name": "tree", "arguments": "[1, 2]"}},
    ]}, finish="tool_calls"))
    c = _provider().complete([Message("user", "hi")], [])
    assert c.text == ""
    assert c.finish == "tool_calls"
    assert [t.id for t in c.tool_calls] == ["a", "b", "c", "d", "e"]
    assert c.tool_calls[0].args == {"command": "ls"}
    assert c.tool_calls[1].args == {"_raw": "{not json"}
    assert c.tool_calls[2].args == {"action": "list"}
    assert c.tool_calls[3].args == {}
    assert c.tool_calls[4].args == {"_raw": "[1, 2]"}


def test_missing_tool_call_ids_are_generated_unique(post):
    post(_ok({"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "tree", "arguments": "{}"}},
        {"id": "", "function": {"name": "tree", "arguments": "{}"}},
    ]}, finish="tool_calls"))
    c = _provider().complete([Message("user", "hi")], [])
    ids = [t.id for t in c.tool_calls]
    assert all(ids) and len(set(ids)) == 2


@pytest.mark.parametrize("raw,expected", [
    ("stop", "stop"), ("tool_calls", "tool_calls"), ("function_call", "tool_calls"),
    ("length", "length"), ("content_filter", "stop"), (None, "stop"),
])
def test_finish_mapping(post, raw, expected):
    post(_ok({"role": "assistant", "content": "x"}, finish=raw))
    assert _provider().complete([Message("user", "hi")], []).finish == expected


def test_finish_is_tool_calls_when_calls_present_with_stop(post):
    # Some OpenAI-compatible servers (Gemini) report "stop" with tool calls.
    post(_ok({"role": "assistant", "content": "", "tool_calls": [
        {"id": "a", "function": {"name": "tree", "arguments": "{}"}}]}, finish="stop"))
    assert _provider().complete([Message("user", "hi")], []).finish == "tool_calls"


@pytest.mark.parametrize("msg", [
    "This model's maximum context length is 8192 tokens",
    "Trying to keep the first 9000 tokens when context the overflows",
    "too many tokens in request",
])
def test_context_overflow(post, msg):
    post(FakeHTTPResponse(400, {"error": {"message": msg}}))
    with pytest.raises(ContextOverflowError):
        _provider().complete([Message("user", "hi")], [])


def test_other_http_error_is_llm_error_not_overflow(post):
    post(FakeHTTPResponse(400, {"error": {"message": "bad tool schema"}}))
    with pytest.raises(LLMError) as ei:
        _provider().complete([Message("user", "hi")], [])
    assert not isinstance(ei.value, ContextOverflowError)
    post(FakeHTTPResponse(500, {"error": "context server down"}))
    with pytest.raises(LLMError) as ei:
        _provider().complete([Message("user", "hi")], [])
    assert not isinstance(ei.value, ContextOverflowError)
    assert "500" in str(ei.value)


def test_network_error_wrapped(post):
    post(requests.exceptions.ConnectTimeout("no route"))
    with pytest.raises(LLMError):
        _provider().complete([Message("user", "hi")], [])


def test_malformed_body(post):
    post(FakeHTTPResponse(200, raw=b"not json"))
    with pytest.raises(LLMError):
        _provider().complete([Message("user", "hi")], [])
    post(FakeHTTPResponse(200, {"choices": []}))
    with pytest.raises(LLMError):
        _provider().complete([Message("user", "hi")], [])


def test_response_size_cap(post, monkeypatch):
    monkeypatch.setattr(llm_http, "MAX_RESPONSE_BYTES", 100)
    resp = FakeHTTPResponse(200, raw=b"x" * 500, chunk_size=64)
    post(resp)
    with pytest.raises(LLMError, match="MiB|bytes"):
        _provider().complete([Message("user", "hi")], [])
    assert resp.closed


def test_response_size_cap_default():
    assert llm_http.MAX_RESPONSE_BYTES == 16 * 1024 * 1024


def test_tool_schemas_uses_openai_format():
    reg = default_registry()
    assert _provider().tool_schemas(reg) == reg.openai_schemas()


def test_for_backend_lm_studio():
    p = OpenAICompatProvider.for_backend("lm_studio", "qwen")
    assert p.base_url == "http://localhost:1234/v1"
    assert p.model == "qwen"
    assert p.max_context_tokens == 32_000


def test_for_backend_gemini(monkeypatch, post):
    monkeypatch.setenv("GEMINI_API_KEY", "gk")
    p = OpenAICompatProvider.for_backend("gemini", "gemini-2.5-flash")
    assert p.base_url == "https://generativelanguage.googleapis.com/v1beta/openai"
    assert p.max_context_tokens == 200_000  # cost cap, not the model's 1M window
    rec = post(_ok({"role": "assistant", "content": "x"}))
    p.complete([Message("user", "hi")], [])
    assert rec.calls[0]["headers"]["Authorization"] == "Bearer gk"


def test_for_backend_gemini_context_override(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "gk")
    p = OpenAICompatProvider.for_backend("gemini", "g", max_context_tokens=500_000)
    assert p.max_context_tokens == 500_000


def test_for_backend_gemini_needs_key(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    with pytest.raises(ValueError):
        OpenAICompatProvider.for_backend("gemini", "g")


def test_for_backend_unknown():
    with pytest.raises(ValueError):
        OpenAICompatProvider.for_backend("claude", "x")
