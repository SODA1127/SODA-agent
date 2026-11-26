"""Typing a slash command into a Claude Code prompt through cmux. Pure helpers.

``cmux send`` types its text as keystrokes and turns ``\\n``, ``\\r`` and ``\\t`` escape
sequences into Enter and Tab, so the text must be one line without control characters
and without backslashes. Enter is pressed separately with ``cmux send-key``.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any, Iterable

from .remote import RemoteError
from .trust import check_surface_ref, check_workspace_ref

MAX_SLASH_BYTES = 2048
#: Pause between typing the text and pressing Enter (the TUI draws the text first).
SLASH_TYPE_SETTLE_SECONDS = 0.15
SLASH_CONFIRM_SECONDS = 2.0
SLASH_POLL_SECONDS = 0.4
_SLASH_RE = re.compile(r"/([A-Za-z0-9][A-Za-z0-9._:-]{0,127})(?: (.*))?\Z", re.DOTALL)
#: Sidebar ``work=`` values (and Claude Code status words) that mean the prompt takes input.
READY_WORDS = frozenset({"idle", "waiting", "done", "complete", "completed", "needs input", "needs_input"})
_PROMPT = re.compile(r"^[\s│|]*[>❯]\s?")


def _bad_char(ch: str) -> bool:
    return ch == "\\" or ch in "  " or unicodedata.category(ch) == "Cc"


def slash_name(text: str) -> str:
    """The command name of ``/name args`` ("" when it is not one)."""
    m = _SLASH_RE.match(text) if isinstance(text, str) else None
    return m.group(1) if m else ""


def check_slash(text: Any, names: Iterable[str]) -> str:
    """``/name`` or ``/name args``: one line, ≤ 2 KiB, no control characters or backslashes,
    ``name`` in the session's catalog. Trailing spaces are dropped."""
    if not isinstance(text, str) or not text.strip():
        raise RemoteError("bad_input", "text is required")
    if len(text.encode("utf-8")) > MAX_SLASH_BYTES:
        raise RemoteError("too_large", f"a command is at most {MAX_SLASH_BYTES} bytes")
    if any(_bad_char(ch) for ch in text):
        raise RemoteError("bad_input", "one line without control characters or backslashes")
    text = text.rstrip(" ")
    m = _SLASH_RE.match(text)
    if not m:
        raise RemoteError("bad_input", "a command starts with /name")
    if m.group(1) not in set(names):
        raise RemoteError("unknown_command", "not a command or skill of this session")
    return text


def send_text_argv(cmux: str, workspace: str, surface: str, text: str) -> list[str]:
    """Type ``text`` into one named surface (never the focused one). No ``--force``: cmux
    refuses when the prompt holds a draft or a dialog is open."""
    if any(_bad_char(ch) for ch in text):
        raise ValueError("text must be one plain line")
    return [cmux, "send", "--workspace", check_workspace_ref(workspace),
            "--surface", check_surface_ref(surface), "--", text]


def sidebar_state_argv(cmux: str, workspace: str) -> list[str]:
    return [cmux, "sidebar-state", "--workspace", check_workspace_ref(workspace)]


def work_state(statuses: Iterable[dict[str, Any]]) -> str:
    """``running``, ``ready`` (idle / waiting / done), ``needs_trust`` or ``unknown``.

    From the sidebar status lines: a ``work=`` value, else Claude Code's own ``claude_code=``
    word (Running, Idle, Waiting …). Any sign of running wins.
    """
    words: list[str] = []
    for s in statuses:
        work = str(s.get("work") or "").lower()
        if work:
            words.append(work)
        if s.get("key") == "claude_code":
            words.append(str(s.get("text") or "").strip().lower())
    if any(w == "running" or w.startswith("running") for w in words):
        return "running"
    if "needs_trust" in words:
        return "needs_trust"
    if any(w in READY_WORDS for w in words):
        return "ready"
    return "unknown"


def prompt_shows(screen: str, text: str) -> bool:
    """The input prompt (``>`` or ``❯``, maybe inside a box) still holds ``text``."""
    want = text.strip()[:60]
    for ln in screen.splitlines()[-30:]:
        m = _PROMPT.match(ln)
        if m and ln[m.end():].strip().rstrip("│|").strip().startswith(want):
            return True
    return False
