"""Secret redaction and size caps for everything that leaves the Mac.

The patterns are a port of ``core/tools/permission.py`` (feat/buzz-harness):
``_SECRET_RULES``, ``_SECRET_KEY``, ``redact_secrets`` and ``redact_args``.
Keep the two in step when one changes.
"""

from __future__ import annotations

import json
import re
from typing import Any

REDACTED = "«redacted»"

_SECRET_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(://)[^/\s:@]+:[^/\s@]+@"), rf"\1{REDACTED}@"),  # URL user:password@
    (re.compile(r"\b(bearer)\s+[A-Za-z0-9._~+/=-]+", re.IGNORECASE), rf"\1 {REDACTED}"),
    (re.compile(r"\b([\w.-]*(?:token|password|passwd|secret|api[_-]?key))="
                r"(?:\"[^\"]*\"|'[^']*'|[^\s&;\"']+)", re.IGNORECASE), rf"\1={REDACTED}"),
    (re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{8,}"), REDACTED),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{16,}"), REDACTED),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}"), REDACTED),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{8,}"), REDACTED),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), REDACTED),
]
_SECRET_KEY = re.compile(r"(?:token|password|passwd|secret|api[_-]?key|authorization)$", re.IGNORECASE)

TOOL_INPUT_MAX_BYTES = 2 * 1024
TOOL_RESULT_EDGE_BYTES = 4 * 1024
MESSAGE_EDGE_BYTES = 16 * 1024
# Very large strings are cut to this many bytes per edge before the regexes run.
# The final head/tail is always inside this window, so nothing visible is skipped.
_PRECUT_EDGE_BYTES = 64 * 1024


def redact_secrets(text: str) -> str:
    """Replace values that look like secrets with :data:`REDACTED`."""
    for rx, repl in _SECRET_RULES:
        text = rx.sub(repl, text)
    return text


def redact_args(value: Any) -> Any:
    """A copy of tool args with every string redacted and secret-named keys blanked."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, dict):
        return {k: REDACTED if isinstance(k, str) and _SECRET_KEY.search(k) and isinstance(v, (str, int, float))
                else redact_args(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_args(v) for v in value]
    return value


def _utf8_head(data: bytes, n: int) -> str:
    return data[:n].decode("utf-8", errors="ignore")


def _utf8_tail(data: bytes, n: int) -> str:
    return data[-n:].decode("utf-8", errors="ignore") if n > 0 else ""


def cut_head(text: str, max_bytes: int) -> str:
    """First ``max_bytes`` of UTF-8, never splitting a character. Adds ``…`` when cut."""
    data = text.encode("utf-8")
    if len(data) <= max_bytes:
        return text
    return _utf8_head(data, max_bytes - 3) + "…"


def cut_edges(text: str, edge_bytes: int) -> str:
    """Keep the first and last ``edge_bytes`` of UTF-8 and mark how much was left out."""
    data = text.encode("utf-8")
    if len(data) <= 2 * edge_bytes:
        return text
    omitted = len(data) - 2 * edge_bytes
    return f"{_utf8_head(data, edge_bytes)}\n… ({omitted} bytes omitted) …\n{_utf8_tail(data, edge_bytes)}"


def safe_text(text: str, edge_bytes: int) -> str:
    """Redact, then cut to head + tail. Redacting first keeps a cut from splitting a secret."""
    data = text.encode("utf-8")
    if len(data) > 2 * _PRECUT_EDGE_BYTES:
        head = redact_secrets(_utf8_head(data, _PRECUT_EDGE_BYTES)).encode("utf-8")
        tail = redact_secrets(_utf8_tail(data, _PRECUT_EDGE_BYTES)).encode("utf-8")
        h = _utf8_head(head, edge_bytes)
        t = _utf8_tail(tail, edge_bytes)
        omitted = len(data) - len(h.encode("utf-8")) - len(t.encode("utf-8"))  # approximate after redaction
        return f"{h}\n… ({omitted} bytes omitted) …\n{t}"
    return cut_edges(redact_secrets(text), edge_bytes)


_PRIMARY_INPUT_KEYS = ("command", "file_path", "path", "pattern", "url", "query", "description", "prompt")


def tool_input_summary(tool_input: Any) -> str:
    """One readable line for a tool call input: redacted, at most 2 KiB.

    Uses the main argument when there is one (``command`` for Bash, ``file_path``
    for Read/Edit/Write, ...), otherwise compact JSON of the whole input.
    """
    safe = redact_args(tool_input)
    if isinstance(safe, dict):
        for key in _PRIMARY_INPUT_KEYS:
            v = safe.get(key)
            if isinstance(v, str) and v:
                return cut_head(v, TOOL_INPUT_MAX_BYTES)
    try:
        text = json.dumps(safe, ensure_ascii=False, separators=(",", ":"), default=str)
    except (TypeError, ValueError):
        text = str(safe)
    # JSON-encoding can expose a secret that was split across keys; scan the text once more.
    return cut_head(redact_secrets(text), TOOL_INPUT_MAX_BYTES)
