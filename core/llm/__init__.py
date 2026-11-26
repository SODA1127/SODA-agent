"""LLM providers with native tool calling (port of block/buzz `buzz-agent` providers)."""
from __future__ import annotations

from core.llm.anthropic import AnthropicProvider
from core.llm.openai_compat import OpenAICompatProvider
from core.llm.types import Completion, ContextOverflowError, LLMError, LLMProvider, Message, ToolCall

DEFAULT_MODELS = {
    "lm_studio": "qwen3-coder-30b-a3b-instruct-mlx",
    "claude": "claude-sonnet-4-6",
    "gemini": "gemini-2.0-flash",
}


def provider_for(backend: str, model: str | None = None) -> LLMProvider:
    """The tool-calling provider for a SODA backend name.

    ``model`` None uses :data:`DEFAULT_MODELS`. For ``claude`` a model name
    that does not start with ``claude`` (e.g. an LM Studio default) is
    replaced by the Claude default, like ``BaseAgent`` does.
    """
    if backend not in DEFAULT_MODELS:
        raise ValueError(f"unknown backend {backend!r}; use one of {', '.join(DEFAULT_MODELS)}")
    name = model or DEFAULT_MODELS[backend]
    if backend == "claude":
        if not name.startswith("claude"):
            name = DEFAULT_MODELS["claude"]
        return AnthropicProvider(name)
    return OpenAICompatProvider.for_backend(backend, name)


__all__ = [
    "AnthropicProvider",
    "Completion",
    "ContextOverflowError",
    "DEFAULT_MODELS",
    "LLMError",
    "LLMProvider",
    "Message",
    "OpenAICompatProvider",
    "ToolCall",
    "provider_for",
]
