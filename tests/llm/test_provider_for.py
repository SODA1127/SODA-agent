from __future__ import annotations

import pytest

from core.llm import AnthropicProvider, OpenAICompatProvider, provider_for
from core.llm.openai_compat import LM_STUDIO_BASE_URL


def test_lm_studio(monkeypatch):
    p = provider_for("lm_studio", "my-model")
    assert isinstance(p, OpenAICompatProvider)
    assert p.model == "my-model" and p.base_url == LM_STUDIO_BASE_URL.rstrip("/")


def test_lm_studio_default_model():
    assert provider_for("lm_studio", None).model


def test_gemini(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    p = provider_for("gemini", None)
    assert isinstance(p, OpenAICompatProvider) and p.model.startswith("gemini")


def test_claude(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    p = provider_for("claude", None)
    assert isinstance(p, AnthropicProvider) and p.model.startswith("claude")
    # an LM Studio model name is not sent to Anthropic
    assert provider_for("claude", "qwen3-coder").model.startswith("claude")
    assert provider_for("claude", "claude-x").model == "claude-x"


def test_unknown_backend():
    with pytest.raises(ValueError):
        provider_for("ollama", "m")
