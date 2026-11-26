"""Tool base types and the output truncation helper."""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.tools.sandbox import SandboxRoots

MAX_RESULT_BYTES = 16 * 1024


@dataclass
class ToolResult:
    ok: bool
    text: str


@dataclass
class ToolContext:
    cwd: Path  # workspace directory (absolute, already resolved)
    max_result_bytes: int = MAX_RESULT_BYTES
    state: dict[str, Any] = field(default_factory=dict)  # session state (todo, ...)
    # Run shell commands under the OS sandbox (core/tools/sandbox.py).
    sandbox: bool = False
    sandbox_extra_writes: tuple[Path, ...] = ()  # more writable dirs, e.g. a build cache
    # Per-sprint temp dir: shell gets TMPDIR/TMP/TEMP set to it, and it is the
    # only temp dir the sandbox lets the command write. None: no temp writes
    # under the sandbox (shared /tmp and $TMPDIR are not writable).
    tmp_dir: Path | None = None
    # The sandbox write roots (cwd, tmp_dir, sandbox_extra_writes), resolved
    # once at the start of the sprint or session. Callers that build several
    # contexts for one sprint must pass the same object. None: the shell
    # resolves them on its first sandboxed command and keeps them here.
    sandbox_roots: SandboxRoots | None = None
    # Set → a running shell command is killed (process group) and reports "cancelled".
    cancel: threading.Event | None = None
    # Extra environment for shell commands, added after the whitelist. Only
    # human-written callers set it (workflow shell steps: jobs/.env); the
    # agent's tool loop never does.
    env: dict[str, str] = field(default_factory=dict)


class Tool(ABC):
    name: str
    description: str
    input_schema: dict  # JSON Schema (type: object)
    read_only: bool = False

    @abstractmethod
    def _run(self, args: dict, ctx: ToolContext) -> ToolResult: ...

    def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        """Never raises. Result text is truncated to ``ctx.max_result_bytes``."""
        try:
            r = self._run(args or {}, ctx)
        except Exception as e:  # noqa: BLE001 — tool boundary
            r = ToolResult(False, f"{self.name} error: {type(e).__name__}: {e}")
        try:
            text = truncate_middle(str(r.text), ctx.max_result_bytes)
        except Exception as e:  # noqa: BLE001 — must never raise
            text = f"{self.name} error: bad result text: {type(e).__name__}"
        return ToolResult(bool(r.ok), text)


def _is_continuation(byte: int) -> bool:
    return (byte & 0xC0) == 0x80


def truncate_middle(text: str, max_bytes: int) -> str:
    """Cut the middle of ``text`` so it fits in ``max_bytes`` UTF-8 bytes.

    Keeps the first and last halves and inserts ``\\n[...N bytes elided...]\\n``.
    Cuts only on character boundaries, so no character is broken. Characters
    that UTF-8 cannot encode (lone surrogates from non-UTF-8 file names or
    output) become ``?``, so the result always encodes.
    """
    data = text.encode("utf-8", errors="replace")
    total = len(data)
    if total <= max_bytes:
        return data.decode("utf-8")

    elided = total
    marker = f"\n[...{elided} bytes elided...]\n"
    head_end, tail_start = 0, total
    # The marker length depends on N; iterate until it is stable.
    for _ in range(5):
        budget = max_bytes - len(marker.encode("utf-8"))
        if budget <= 0:
            return f"\n[...{total} bytes elided...]\n"
        head_end = budget // 2
        tail_start = total - (budget - head_end)
        while head_end > 0 and _is_continuation(data[head_end]):
            head_end -= 1
        while tail_start < total and _is_continuation(data[tail_start]):
            tail_start += 1
        elided = tail_start - head_end
        new_marker = f"\n[...{elided} bytes elided...]\n"
        if new_marker == marker:
            break
        marker = new_marker
    head = data[:head_end].decode("utf-8")
    tail = data[tail_start:].decode("utf-8")
    return f"{head}{marker}{tail}"
