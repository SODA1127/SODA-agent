from __future__ import annotations

import pytest

from core.llm.types import Completion, LLMError, LLMProvider, Message
from tests.fakes import ScriptedProvider


def test_scripted_provider_returns_in_order_and_records():
    p = ScriptedProvider([Completion("a", [], "stop"), Completion("b", [], "stop")])
    msgs = [Message("user", "hi")]
    assert p.complete(msgs, []).text == "a"
    msgs.append(Message("assistant", "a"))
    assert p.complete(msgs, []).text == "b"
    assert [len(c) for c in p.calls] == [1, 2]  # snapshot, not the live list
    with pytest.raises(AssertionError):
        p.complete(msgs, [])


def test_scripted_provider_raises_exception_items():
    p = ScriptedProvider([LLMError("down")])
    with pytest.raises(LLMError):
        p.complete([Message("user", "hi")], [])


def test_scripted_provider_satisfies_protocol():
    assert isinstance(ScriptedProvider([]), LLMProvider)
