import os
import time
import logging
import functools
import requests
from typing import Dict, Optional, Any, Tuple, Type

CLAUDE_DEFAULT_MODEL = "claude-sonnet-4-6"

logger = logging.getLogger(__name__)


class ContextWindowExceededError(ValueError):
    """Raised when prompt + system prompt exceeds the allowed token budget."""
    pass


def log_execution(func):
    @functools.wraps(func)
    def wrapper(self, *args, **kwargs):
        start_time = time.time()
        result = func(self, *args, **kwargs)
        duration = time.time() - start_time
        logger.info("[%s] Task completed in %.2fs", self.name, duration)
        return result
    return wrapper


def check_context_window(max_tokens: int = 8192):
    """Guardrail decorator to prevent running out of context window."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, prompt: str, system_prompt: str, *args, **kwargs):
            # Korean chars count as ~1.5 tokens each; ASCII/Latin as ~0.25 tokens each.
            def _count_tokens(text: str) -> int:
                korean = sum(1 for c in text if "가" <= c <= "힣" or "ᄀ" <= c <= "ᇿ")
                other = len(text) - korean
                return int(korean * 1.5 + other * 0.25)
            estimated_tokens = _count_tokens(prompt) + _count_tokens(system_prompt)
            if estimated_tokens > max_tokens:
                logger.warning("[%s Guardrail] Estimated tokens (%d) exceeds context limit (%d).", self.name, estimated_tokens, max_tokens)
                # Truncate prompt to fit within max_tokens (conservatively)
                allowed_chars = (max_tokens - (len(system_prompt) // 3)) * 3
                if allowed_chars > 100:
                    prompt = prompt[:allowed_chars] + "\n\n[WARNING: Prompt truncated by Context Window Guardrail]"
                    logger.warning("[%s Guardrail] Prompt truncated to %d characters.", self.name, allowed_chars)
                else:
                    raise ContextWindowExceededError(
                        f"System prompt itself ({len(system_prompt)} chars) is too large for the context limit ({max_tokens} tokens)."
                    )
            return func(self, prompt, system_prompt, *args, **kwargs)
        return wrapper
    return decorator


def prune_chars(max_chars: int = 24000):
    """Prune oversized prompts by keeping head + tail and dropping the middle.

    Trims by character count (not token count). Preserves beginning
    (context/instructions) and end (most recent content).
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
                    + f"\n\n[...{dropped} chars pruned by char pruner...]\n\n"
                    + prompt[-tail_chars:]
                )
                logger.warning("[%s] Pruned prompt: dropped %d middle chars", self.name, dropped)
            return func(self, prompt, system_prompt, *args, **kwargs)
        return wrapper
    return decorator


# Backward-compatible alias
prune_tokens = prune_chars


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
                    logger.warning("[%s] Retry %d/%d in %.1fs — %s", self.name, attempt + 1, max_attempts, wait, e)
                    time.sleep(wait)
        return wrapper
    return decorator


class BaseAgent:
    """에이전트 기반 클래스.

    backend 옵션:
    - "lm_studio" (기본값): 로컬 LM Studio (http://localhost:1234/v1)
    - "claude": Anthropic Claude API (ANTHROPIC_API_KEY 환경변수 필요)
    - "gemini": Google Gemini API (GEMINI_API_KEY 환경변수 필요)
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
    @prune_chars(max_chars=24000)
    @check_context_window(max_tokens=8192)
    def execute(self, prompt: str, system_prompt: str, context: Optional[Dict] = None) -> str:
        if self.backend == "claude":
            return self._execute_claude(prompt, system_prompt)
        if self.backend == "gemini":
            return self._execute_gemini(prompt, system_prompt)
        return self._execute_lm_studio(prompt, system_prompt)

    # ── Backend implementations ─────────────────────────────────────────────

    @with_retry(max_attempts=3, backoff_base=2.0, retriable=(requests.exceptions.RequestException,))
    def _execute_lm_studio(self, prompt: str, system_prompt: str) -> str:
        logger.info("[%s] LM Studio (%s)...", self.name, self.model)
        try:
            payload = {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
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
            logger.info("[%s] Tokens: %d in, %d out", self.name, usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0))
            return data["choices"][0]["message"]["content"]
        except Exception as e:
            return f"[{self.name}] LM Studio error: {e}"

    @with_retry(max_attempts=3, backoff_base=2.0)
    def _execute_claude(self, prompt: str, system_prompt: str) -> str:
        model = self.model if self.model.startswith("claude") else CLAUDE_DEFAULT_MODEL
        logger.info("[%s] Claude API (%s)...", self.name, model)
        try:
            client = self._get_claude_client()
            message = client.messages.create(
                model=model,
                max_tokens=8096,
                system=system_prompt,
                messages=[{"role": "user", "content": prompt}],
            )
            usage = message.usage
            logger.info("[%s] Tokens: %d in, %d out", self.name, usage.input_tokens, usage.output_tokens)
            return message.content[0].text
        except Exception as e:
            return f"[{self.name}] Claude API error: {e}"

    @with_retry(max_attempts=3, backoff_base=2.0)
    def _execute_gemini(self, prompt: str, system_prompt: str) -> str:
        """Gemini API 직접 REST 호출 (google.genai SDK 불필요)."""
        import json
        import urllib.request
        import urllib.error

        api_key = os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            return "[Gemini] GEMINI_API_KEY not set"

        model_name = self.model if self.model else "gemini-2.0-flash"
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"

        payload = {
            "contents": [
                {"role": "user", "parts": [{"text": system_prompt}]}
            ],
            "generationConfig": {
                "temperature": 0.3,
                "maxOutputTokens": 8192,
            },
        }
        # Append user prompt
        payload["contents"].append({"role": "user", "parts": [{"text": prompt}]})

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                # Gemini format: candidates[0].content.parts[0].text
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                logger.info("[%s] Gemini (%s) — %d chars returned", self.name, model_name, len(text))
                return text
        except urllib.error.HTTPError as e:
            return f"[{self.name}] Gemini HTTP {e.code}: {e.read().decode('utf-8')}"
        except Exception as e:
            return f"[{self.name}] Gemini error: {e}"

    def _get_claude_client(self):
        if self._claude_client is None:
            import anthropic
            self._claude_client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
        return self._claude_client
