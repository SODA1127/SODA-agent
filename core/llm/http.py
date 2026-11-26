"""Bounded JSON POST shared by the providers."""
from __future__ import annotations

import json
from typing import Any

import requests

from core.llm.types import LLMError

MAX_RESPONSE_BYTES = 16 * 1024 * 1024
_CHUNK = 64 * 1024
ERROR_PREVIEW_CHARS = 500


def post_json(url: str, payload: dict, headers: dict, timeout_s: float) -> tuple[int, str]:
    """POST ``payload`` and return ``(status, body)``.

    The body is read in chunks and capped at :data:`MAX_RESPONSE_BYTES`.
    Network failures become :class:`LLMError`.
    """
    try:
        resp = requests.post(url, json=payload, headers=headers, timeout=timeout_s, stream=True)
    except requests.exceptions.RequestException as e:
        raise LLMError(f"request failed: {type(e).__name__}: {e}") from e
    try:
        size = 0
        chunks: list[bytes] = []
        for chunk in resp.iter_content(chunk_size=_CHUNK):
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise LLMError(f"response exceeds {MAX_RESPONSE_BYTES} bytes (16 MiB cap)")
            chunks.append(chunk)
    except requests.exceptions.RequestException as e:
        raise LLMError(f"reading response failed: {type(e).__name__}: {e}") from e
    finally:
        resp.close()
    return resp.status_code, b"".join(chunks).decode("utf-8", errors="replace")


def parse_json(body: str) -> Any:
    try:
        return json.loads(body)
    except ValueError as e:
        raise LLMError(f"response is not JSON: {body[:ERROR_PREVIEW_CHARS]!r}") from e


def http_error(status: int, body: str) -> LLMError:
    return LLMError(f"HTTP {status}: {body[:ERROR_PREVIEW_CHARS]}")
