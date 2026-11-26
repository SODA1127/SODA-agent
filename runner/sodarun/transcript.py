"""Claude Code transcript JSONL → chat events for the console.

One JSONL line can give zero or more events. Each event carries ``seq`` (the
1-based line number) and ``sub`` (its index within that line), so the console
can drop duplicates and resume with ``since=<seq>``.

Event shapes (all text redacted and size-capped here, before it leaves the Mac)::

    {seq, sub, ts, kind: "message", role: "user" | "assistant", text}
    {seq, sub, ts, kind: "tool_call", id, name, input}      # input: summary ≤ 2 KiB
    {seq, sub, ts, kind: "tool_result", id, ok, text}       # text: first + last 4 KiB

Not sent: thinking, system lines, meta/sidechain/compact-summary user lines,
attachments, API bookkeeping lines, image data (a placeholder is sent instead).
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .redact import MESSAGE_EDGE_BYTES, TOOL_RESULT_EDGE_BYTES, cut_head, safe_text, tool_input_summary

IMAGE_PLACEHOLDER = "[이미지]"
_SKIP_FLAGS = ("isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly")
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_SKIP_TAGS = re.compile(
    r"^\s*<(local-command-stdout|local-command-stderr|local-command-caveat|task-notification|"
    r"bash-stdout|bash-stderr|user-prompt-submit-hook)>"
)
_COMMAND_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_BASH_INPUT = re.compile(r"^\s*<bash-input>(.*?)</bash-input>", re.DOTALL)


def find_transcript(session_id: str, projects_dir: Path | None = None) -> Path | None:
    """``~/.claude/projects/*/<session-id>.jsonl``. The project dir is not always derived from cwd."""
    root = projects_dir or (Path.home() / ".claude" / "projects")
    matches = sorted(root.glob(f"*/{session_id}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def _user_text(text: str) -> str | None:
    text = _REMINDER.sub("", text)
    if _SKIP_TAGS.match(text):
        return None
    name = _COMMAND_NAME.search(text)
    if name:
        args = _COMMAND_ARGS.search(text)
        return f"{name.group(1).strip()} {args.group(1).strip() if args else ''}".strip() or None
    bash = _BASH_INPUT.match(text)
    if bash:
        return f"! {bash.group(1).strip()}"
    text = text.strip()
    return text or None


def _result_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    parts: list[str] = []
    if isinstance(content, list):
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text" and isinstance(b.get("text"), str):
                parts.append(b["text"])
            elif b.get("type") == "image":
                parts.append(IMAGE_PLACEHOLDER)
    return "\n".join(parts)


def map_line(seq: int, obj: Any) -> list[dict[str, Any]]:
    """Events for one parsed JSONL line."""
    if not isinstance(obj, dict):
        return []
    kind = obj.get("type")
    if kind not in ("user", "assistant") or any(obj.get(f) for f in _SKIP_FLAGS):
        return []
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return []
    ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
    content = msg.get("content")
    blocks: list[Any] = [{"type": "text", "text": content}] if isinstance(content, str) else (
        content if isinstance(content, list) else []
    )

    events: list[dict[str, Any]] = []
    pending_text: list[str] = []

    def flush_text() -> None:
        if pending_text:
            text = "\n\n".join(pending_text)
            events.append({"kind": "message", "role": kind, "text": safe_text(text, MESSAGE_EDGE_BYTES)})
            pending_text.clear()

    for b in blocks:
        if not isinstance(b, dict):
            continue
        btype = b.get("type")
        if btype == "text" and isinstance(b.get("text"), str):
            t = _user_text(b["text"]) if kind == "user" else (b["text"].strip() or None)
            if t:
                pending_text.append(t)
        elif btype == "image" and kind == "user":
            pending_text.append(IMAGE_PLACEHOLDER)
        elif btype == "tool_use" and kind == "assistant":
            flush_text()
            events.append({
                "kind": "tool_call",
                "id": cut_head(str(b.get("id") or ""), 128),
                "name": cut_head(str(b.get("name") or "tool"), 128),
                "input": tool_input_summary(b.get("input")),
            })
        elif btype == "tool_result" and kind == "user":
            flush_text()
            events.append({
                "kind": "tool_result",
                "id": cut_head(str(b.get("tool_use_id") or ""), 128),
                "ok": not b.get("is_error", False),
                "text": safe_text(_result_text(b.get("content")), TOOL_RESULT_EDGE_BYTES),
            })
        # thinking, redacted_thinking, server tool blocks …: not sent
    flush_text()

    for i, e in enumerate(events):
        e["seq"] = seq
        e["sub"] = i
        if ts:
            e["ts"] = ts
    return events


def map_raw_line(seq: int, raw: bytes | str) -> list[dict[str, Any]]:
    """Parse and map one line. Lines that are not JSON give no events."""
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []
    return map_line(seq, obj)
