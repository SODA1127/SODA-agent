import os
import time
import functools
import requests
from typing import Dict, Optional, Any, Tuple, Type

CLAUDE_DEFAULT_MODEL = "claude-sonnet-4-6"


class ContextWindowExceededError(ValueError):
    """Raised when prompt + system prompt exceeds the allowed token budget."""
    pass


def log_execution(func):
    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        start_time = time.time()
        result = func(self, *args, **kwargs)
        duration = time.time() - start_time
        print(f"[{self.name}] Task completed in {duration:.2f}s")
        return result
    return wrapper


def check_context_window(max_tokens: int = 8192):
    """Guardrail decorator to prevent running out of context window."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, prompt: str, system_prompt: str, *args, **kwargs):
            # Estimate tokens: 1 token ~= 3 characters for conservative Korean/English estimation.
            estimated_tokens = (len(prompt) + len(system_prompt)) // 3
            if estimated_tokens > max_tokens:
                print(f"⚠️ [{self.name} Guardrail] Estimated tokens ({estimated_tokens}) exceeds context limit ({max_tokens}).")
                # Truncate prompt to fit within max_tokens (conservatively)
                allowed_chars = (max_tokens - (len(system_prompt) // 3)) * 3
                if allowed_chars > 100:
                    prompt = prompt[:allowed_chars] + "\n\n[WARNING: Prompt truncated by Context Window Guardrail]"
                    print(f"⚠️ [{self.name} Guardrail] Prompt truncated to {allowed_chars} characters.")
                else:
                    raise ContextWindowExceededError(
                        f"System prompt itself ({len(system_prompt)} chars) is too large for the context limit ({max_tokens} tokens)."
                    )
            return func(self, prompt, system_prompt, *args, **kwargs)
        return wrapper
    return decorator


def prune_tokens(max_chars: int = 24000):
    """Prune oversized prompts by keeping head + tail and dropping the middle.

    Preserves beginning (context/instructions) and end (most recent content)
    which are typically the most important parts for LLM comprehension.
    """
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, prompt: str, system_prompt: str, *args, **kwargs):
            if len(prompt) > max_chars:
                head_chars = max_chars * 2 // 3
                tail_chars = max_chars // 3
                dropped = len(prompt) - head_chars - tail_chars
                prompt = (
                    prompt[:head_chars]
                    + f"\n\n[...{dropped} chars pruned by token pruner...]\n\n"
                    + prompt[-tail_chars:]
                )
                print(f"⚠️ [{self.name}] Pruned prompt: dropped {dropped} middle chars")
            return func(self, prompt, system_prompt, *args, **kwargs)
        return wrapper
    return decorator


def with_retry(
    max_attempts: int = 3,
    backoff_base: float = 2.0,
    retriable: Tuple[Type[Exception], ...] = (Exception,),
):
    """Exponential backoff retry decorator for LLM backend calls."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, *args, **kwargs):
            for attempt in range(max_attempts):
                try:
                    return func(self, *args, **kwargs)
                except retriable as e:
                    if attempt == max_attempts - 1:
                        raise
                    wait = backoff_base ** attempt
                    print(f"[{self.name}] Retry {attempt + 1}/{max_attempts} in {wait:.1f}s — {e}")
                    time.sleep(wait)
        return wrapper
    return decorator


class BaseAgent:
    """에이전트 기반 클래스.

    backend 옵션:
    - "lm_studio" (기본값): 로컬 LM Studio (http://localhost:1234/v1)
    - "claude": Anthropic Claude API (ANTHROPIC_API_KEY 환경변수 필요)
    """

    def __init__(
        self,
        name: str,
        role: str,
        model: str,
        backend: str = "lm_studio",
        metadata: Optional[Dict[str, Any]] = None,
    ):
        self.name = name
        self.role = role
        self.model = model
        self.backend = backend
        self.api_base = "http://localhost:1234/v1"
        self._claude_client = None
        self.metadata = metadata or {}

    @log_execution
    @prune_tokens(max_chars=24000)
    @check_context_window(max_tokens=8192)
    def execute(self, prompt: str, system_prompt: str, context: Optional[Dict] = None) -> str:
        if self.backend == "claude":
            return self._execute_claude(prompt, system_prompt)
        return self._execute_lm_studio(prompt, system_prompt)

    # ── Backend implementations ─────────────────────────────────────────────

    @with_retry(max_attempts=3, backoff_base=2.0, retriable=(requests.exceptions.RequestException,))
    def _execute_lm_studio(self, prompt: str, system_prompt: str) -> str:
        print(f"[{self.name}] LM Studio ({self.model})...")
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": f"{system_prompt}\nYour specific role: {self.role}"},
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.3,
            }
            response = requests.post(
                f"{self.api_base}/chat/completions", json=payload, timeout=180
            )
            response.raise_for_status()
            data = response.json()
            usage = data.get("usage", {})
            print(f"[{self.name}] Tokens: {usage.get('prompt_tokens', 0)} in, {usage.get('completion_tokens', 0)} out")
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            return f"[{self.name}] LM Studio error: {e}"

    def _get_claude_client(self):
        if self._claude_client is None:
            import anthropic
            self._claude_client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
        return self._claude_client

    @with_retry(max_attempts=3, backoff_base=2.0)
    def _execute_claude(self, prompt: str, system_prompt: str) -> str:
        model = self.model if self.model.startswith("claude") else CLAUDE_DEFAULT_MODEL
        print(f"[{self.name}] Claude API ({model})...")
        try:
            client = self._get_claude_client()
            message = client.messages.create(
                model=model,
                max_tokens=8096,
                system=f"{system_prompt}\nYour specific role: {self.role}",
                messages=[{"role": "user", "content": prompt}],
            )
            usage = message.usage
            print(f"[{self.name}] Tokens: {usage.input_tokens} in, {usage.output_tokens} out")
            return message.content[0].text
        except Exception as e:
            return f"[{self.name}] Claude API error: {e}"
