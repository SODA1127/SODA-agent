import os
import time
import socket
import logging
import functools
import urllib.error
import requests
from typing import Dict, Optional, Any, Tuple, Type

try:
    import anthropic as _anthropic
    # APITimeoutError is a subclass of APIConnectionError; listed for clarity.
    ANTHROPIC_TRANSIENT_ERRORS: Tuple[Type[Exception], ...] = (
        _anthropic.APIConnectionError,
        _anthropic.RateLimitError,
        _anthropic.InternalServerError,
        _anthropic.APITimeoutError,
    )
except ImportError:  # anthropic SDK is optional; only needed for the claude backend
    ANTHROPIC_TRANSIENT_ERRORS = ()

# HTTPError is a subclass of URLError, so it is covered here too. Whether a
# given HTTPError is actually transient (429 / >=500) is decided at raise time
# inside _execute_gemini; 4xx errors are returned as strings and never raised.
GEMINI_TRANSIENT_ERRORS: Tuple[Type[Exception], ...] = (
    urllib.error.URLError,
    socket.timeout,
    TimeoutError,
)

# Everything a backend may deliberately re-raise so @with_retry can see it.
# execute() converts these to strings once retries are exhausted.
TRANSIENT_BACKEND_ERRORS: Tuple[Type[Exception], ...] = (
    (requests.exceptions.RequestException,)
    + ANTHROPIC_TRANSIENT_ERRORS
    + GEMINI_TRANSIENT_ERRORS
)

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
    """Guardrail decorator to prevent running out of context window."""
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
        # ⚠️ 백엔드는 일시적 네트워크/API 예외를 **일부러 위로 던진다** — 안 그러면
        #    @with_retry 가 잡을 게 없어 재시도가 돌지 않는다. 재시도까지 전부
        #    실패한 뒤에야 여기서 문자열로 바꾼다. 호출부 계약은 그대로다:
        #    execute() 는 예외를 던지지 않고 항상 문자열을 준다.
        try:
            if self.backend == "claude":
                return self._execute_claude(prompt, system_prompt)
            if self.backend == "gemini":
                return self._execute_gemini(prompt, system_prompt)
            return self._execute_lm_studio(prompt, system_prompt)
        except TRANSIENT_BACKEND_ERRORS as e:
            logger.error("[%s] %s 백엔드 호출이 재시도까지 모두 실패했다: %s",
                         self.name, self.backend, e)
            return f"[{self.name}] {self.backend} error: {e}"

    # ── Backend implementations ─────────────────────────────────────────────

    @with_retry(max_attempts=3, backoff_base=2.0, retriable=(requests.exceptions.RequestException,))
    def _execute_lm_studio(self, prompt: str, system_prompt: str) -> str:
        logger.info("[%s] LM Studio (%s)...", self.name, self.model)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.3,
        }
        # ⚠️ 이 호출은 **일부러 try 로 감싸지 않는다.** 예전엔 전체가
        #    `except Exception: return f"...error: {e}"` 안에 들어 있었는데,
        #    그러면 위의 @with_retry 가 잡으려던 RequestException 을 안쪽에서
        #    먼저 삼켜 버려 **재시도가 단 한 번도 돌지 않았다.** 연결 실패 한
        #    번에 그냥 에러 문자열이 나가고 끝났다는 뜻이다.
        #    네트워크 예외는 데코레이터까지 올려 보내고, 전부 실패했을 때만
        #    아래에서 문자열로 바꾼다.
        try:
            response = requests.post(
                f"{self.api_base}/chat/completions", json=payload, timeout=180
            )
            response.raise_for_status()
            data = response.json()
        except requests.exceptions.RequestException:
            raise
        except Exception as e:
            return f"[{self.name}] LM Studio error: {e}"

        try:
            usage = data.get("usage", {})
            logger.info("[%s] Tokens: %d in, %d out", self.name, usage.get('prompt_tokens', 0), usage.get('completion_tokens', 0))
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            return f"[{self.name}] LM Studio malformed response: {e}"

    @with_retry(max_attempts=3, backoff_base=2.0, retriable=ANTHROPIC_TRANSIENT_ERRORS)
    def _execute_claude(self, prompt: str, system_prompt: str) -> str:
        model = self.model if self.model.startswith("claude") else CLAUDE_DEFAULT_MODEL
        logger.info("[%s] Claude API (%s)...", self.name, model)
        # ⚠️ 일시적 SDK 에러(연결/레이트리밋/5xx/타임아웃)는 **다시 던져야**
        #    @with_retry 가 재시도한다. 나머지(인증, 잘못된 요청 등)는 재시도해도
        #    소용없으므로 문자열로 바꾼다.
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
        except ANTHROPIC_TRANSIENT_ERRORS:
            raise
        except Exception as e:
            return f"[{self.name}] Claude API error: {e}"

    @with_retry(max_attempts=3, backoff_base=2.0, retriable=GEMINI_TRANSIENT_ERRORS)
    def _execute_gemini(self, prompt: str, system_prompt: str) -> str:
        """Gemini API 직접 REST 호출 (google.genai SDK 불필요)."""
        import json
        import urllib.request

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
        # ⚠️ 일시적 실패(URLError, 소켓 타임아웃, HTTP 429/5xx)는 다시 던져서
        #    @with_retry 가 재시도하게 한다. 그 외 4xx 등은 문자열로 반환한다.
        #    HTTPError 는 URLError 의 하위 클래스이므로 반드시 먼저 처리한다.
        try:
            with urllib.request.urlopen(req, timeout=180) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                # Gemini format: candidates[0].content.parts[0].text
                text = data["candidates"][0]["content"]["parts"][0]["text"]
                logger.info("[%s] Gemini (%s) — %d chars returned", self.name, model_name, len(text))
                return text
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                raise
            return f"[{self.name}] Gemini HTTP {e.code}: {e.read().decode('utf-8')}"
        except GEMINI_TRANSIENT_ERRORS:
            raise
        except Exception as e:
            return f"[{self.name}] Gemini error: {e}"

    def _get_claude_client(self):
        if self._claude_client is None:
            import anthropic
            self._claude_client = anthropic.Anthropic(api_key=os.environ.get("ANTHROPIC_API_KEY", ""))
        return self._claude_client
