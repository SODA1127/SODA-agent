import os
import time
import logging
import functools
import requests
from typing import Dict, Optional, Any, Tuple, Type

CLAUDE_DEFAULT_MODEL = "claude-sonnet-4-6"

logger = logging.getLogger(__name__)

# Rough per-character token weights. Korean syllables/jamo are dense
# (~1.5 tokens each); ASCII/Latin text averages ~4 chars per token (~0.25).
KOREAN_TOKEN_WEIGHT = 1.5
OTHER_TOKEN_WEIGHT = 0.25

TRUNCATION_NOTICE = "\n\n[WARNING: Prompt truncated by Context Window Guardrail]"
MIN_PROMPT_CHARS = 100


class ContextWindowExceededError(ValueError):
    """Raised when prompt + system prompt exceeds the allowed token budget."""
    pass


def estimate_tokens(text: str) -> int:
    """Estimate the token count of ``text`` with a character-class heuristic.

    Korean characters (완성형 음절 + 자모) count as ~1.5 tokens each, every
    other character as ~0.25 tokens. The result is monotonic in the length of
    the string, which lets :func:`_truncate_to_token_budget` binary-search a
    prefix that fits a budget.
    """
    if not text:
        return 0
    korean_count = 0
    for c in text:
        if "가" <= c <= "힣" or "ᄀ" <= c <= "ᇿ":
            korean_count += 1
    other = len(text) - korean_count
    return int(korean_count * KOREAN_TOKEN_WEIGHT + other * OTHER_TOKEN_WEIGHT)


def _truncate_to_token_budget(text: str, budget: int) -> str:
    """Return the longest prefix of ``text`` whose estimate fits ``budget``."""
    if budget <= 0:
        return ""
    if estimate_tokens(text) <= budget:
        return text
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if estimate_tokens(text[:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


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
    """Guardrail decorator to prevent running out of context windowwindow."""
    def decorator(func):
        @functools.wraps(func)
        def wrapper(self, prompt: str, system_prompt: str, *args, **kwargs):
            system_tokens = estimate_tokens(system_prompt)
            estimated_tokens = estimate_tokens(prompt) + system_tokens
            if estimated_tokens > max_tokens:
                logger.warning("[%s Guardrail] Estimated tokens (%d) exceeds context limit (%d).", self.name, estimated_tokens, max_tokens)
                # Truncate with the same heuristic used for the estimate, so the
                # post-truncation estimate is genuinely under the budget.
                budget = max_tokens - system_tokens - estimate_tokens(TRUNCATION_NOTICE)
                truncated = _truncate_to_token_budget(prompt, budget)
                # Rounding in estimate_tokens() can leave the concatenated
                # prompt a token over; shave characters until it fits.
                while truncated and estimate_tokens(truncated + TRUNCATION_NOTICE) + system_tokens > max_tokens:
                    truncated = truncated[:-1]
                if len(truncated) <= MIN_PROMPT_CHARS:
                    raise ContextWindowExceededError(
                        f"System prompt itself ({len(system_prompt)} chars, ~{system_tokens} tokens) "
                        f"is too large for the context limit ({max_tokens} tokens)."
                    )
                prompt = truncated + TRUNCATION_NOTICE
                final_tokens = estimate_tokens(prompt) + system_tokens
                logger.warning(
                    "[%s Guardrail] Prompt truncated to %d characters (~%d tokens total, limit %d).",
                    self.name, len(truncated), final_tokens, max_tokens,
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