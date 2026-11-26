"""Claude Code transcript JSONL → chat events for the console.

One JSONL line can give zero or more events. Each event carries ``seq`` (the
1-based line number) and ``sub`` (its index within that line), so the console
can drop duplicates and resume with ``since=<seq>``.

Event shapes (all text redacted and size-capped here, before it leaves the Mac)::

    {seq, sub, ts, kind: "message", role: "user" | "assistant", text}
    {seq, sub, ts, kind: "message", role: "user", text, via: "cmux", from, messageId}  # cmux agent message
    {seq, sub, ts, kind: "tool_call", id, name, input}      # input: summary ≤ 2 KiB
    {seq, sub, ts, kind: "tool_result", id, ok, text, agentId?}  # text: first + last 4 KiB;
                                                            # agentId: an Agent call (subagents.py)

Not sent: thinking, system lines, meta/sidechain/compact-summary user lines,
attachments, API bookkeeping lines, image data (a placeholder is sent instead).

``cmux agent message`` text reaches Claude through hooks (Stop hook feedback, a wake
reminder, prompt context), so it lands in a user line wrapped in hook boilerplate. Only the
message blocks are sent from such a text, each as its own event; the wrapper is dropped.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .subagents import AGENT_ID_RE
from .redact import (
    MESSAGE_EDGE_BYTES,
    TOOL_RESULT_EDGE_BYTES,
    cut_head,
    redact_secrets,
    safe_text,
    tool_input_summary,
)

IMAGE_PLACEHOLDER = "[이미지]"
_SKIP_FLAGS = ("isMeta", "isSidechain", "isCompactSummary", "isVisibleInTranscriptOnly")
# Hook-made lines that may still carry a cmux agent message (only its blocks are sent).
_CMUX_ONLY_FLAGS = ("isMeta", "isVisibleInTranscriptOnly")
_REMINDER = re.compile(r"<system-reminder>.*?</system-reminder>", re.DOTALL)
_SKIP_TAGS = re.compile(
    r"^\s*<(local-command-stdout|local-command-stderr|local-command-caveat|task-notification|"
    r"bash-stdout|bash-stderr|user-prompt-submit-hook)>"
)
_COMMAND_NAME = re.compile(r"<command-name>(.*?)</command-name>", re.DOTALL)
_COMMAND_ARGS = re.compile(r"<command-args>(.*?)</command-args>", re.DOTALL)
_BASH_INPUT = re.compile(r"^\s*<bash-input>(.*?)</bash-input>", re.DOTALL)

# Rendered by cmux (AgentMessagePromptRenderer.swift): header, ``Message id:``, metadata lines,
# ``---``, the body, then a footer that repeats the id. The footer is searched for by id and
# parsing resumes after it, so a header quoted inside a body is never read as its own message.
_CMUX_HEADER = re.compile(
    r"\[cmux agent message(?: \(\d+ of \d+\))?\] from ([^\n]+)\nMessage id: ([A-Za-z0-9][A-Za-z0-9._:-]{0,127})[ \t]*\n"
)
_CMUX_SEPARATOR = "\n---\n"
# Quoted tool / task output inside a user line must not turn into a delivered message.
_QUOTED_OUTPUT = re.compile(r"<(task-result|tool_result|tool-result|result)(?:\s[^>]*)?>.*?</\1>", re.DOTALL)
_ID_BYTES = 128
_FROM_BYTES = 256


def find_transcript(session_id: str, projects_dir: Path | None = None) -> Path | None:
    """``~/.claude/projects/*/<session-id>.jsonl``. The project dir is not always derived from cwd."""
    root = projects_dir or (Path.home() / ".claude" / "projects")
    matches = sorted(root.glob(f"*/{session_id}.jsonl"), key=lambda p: p.stat().st_mtime, reverse=True)
    return matches[0] if matches else None


def cmux_messages(text: str) -> list[tuple[str, str, str]] | None:
    """``(from, message id, body)`` for each well-formed cmux agent message block in ``text``.

    ``None`` when the text has no cmux header at all (an ordinary user text). A block whose
    footer is missing or carries another id gives nothing.
    """
    text = _QUOTED_OUTPUT.sub(lambda q: "" if "[cmux agent message" in q.group(0) else q.group(0), text)
    if not _CMUX_HEADER.search(text):
        return None
    out: list[tuple[str, str, str]] = []
    pos = 0
    while (m := _CMUX_HEADER.search(text, pos)) is not None:
        sender, mid = m.group(1).strip(), m.group(2)
        sep = text.find(_CMUX_SEPARATOR, m.end() - 1)
        footer = f"\n--- end of message {mid} ---"
        end = text.find(footer, sep + len(_CMUX_SEPARATOR) - 1) if sep >= 0 else -1
        if end < 0 or not sender:
            pos = m.end()
            continue
        out.append((sender, mid, text[sep + len(_CMUX_SEPARATOR):end]))
        pos = end + len(footer)
    return out


def _cmux_events(text: str) -> list[dict[str, Any]] | None:
    found = cmux_messages(text)
    if found is None:
        return None
    return [{
        "kind": "message",
        "role": "user",
        "text": safe_text(body, MESSAGE_EDGE_BYTES),
        "via": "cmux",
        "from": cut_head(redact_secrets(sender), _FROM_BYTES),
        "messageId": cut_head(mid, _ID_BYTES),
    } for sender, mid, body in found]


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


def map_line(seq: int, obj: Any, *, sidechain: bool = False) -> list[dict[str, Any]]:
    """Events for one parsed JSONL line. ``sidechain``: a subagent transcript (every line is one)."""
    if not isinstance(obj, dict):
        return []
    kind = obj.get("type")
    if kind == "attachment":
        return _number(seq, obj, _attachment_events(obj.get("attachment")))
    skip = _SKIP_FLAGS if not sidechain else tuple(f for f in _SKIP_FLAGS if f != "isSidechain")
    if kind not in ("user", "assistant") or any(obj.get(f) for f in skip if f not in _CMUX_ONLY_FLAGS):
        return []
    cmux_only = any(obj.get(f) for f in _CMUX_ONLY_FLAGS)
    if cmux_only and kind != "user":
        return []
    msg = obj.get("message")
    if not isinstance(msg, dict):
        return []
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
            if kind == "user":
                cmux = _cmux_events(b["text"])
                if cmux is not None:
                    flush_text()
                    events.extend(cmux)
                    continue
                if cmux_only:
                    continue
            t = _user_text(b["text"]) if kind == "user" else (b["text"].strip() or None)
            if t:
                pending_text.append(t)
        elif cmux_only:
            continue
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
            result: dict[str, Any] = {
                "kind": "tool_result",
                "id": cut_head(str(b.get("tool_use_id") or ""), 128),
                "ok": not b.get("is_error", False),
                "text": safe_text(_result_text(b.get("content")), TOOL_RESULT_EDGE_BYTES),
            }
            extra = obj.get("toolUseResult")
            agent = extra.get("agentId") if isinstance(extra, dict) else None
            if isinstance(agent, str) and AGENT_ID_RE.match(agent):
                result["agentId"] = agent  # an Agent call: its transcript opens as a sub-session
            events.append(result)
        # thinking, redacted_thinking, server tool blocks …: not sent
    flush_text()
    return _number(seq, obj, events)


def _attachment_events(att: Any) -> list[dict[str, Any]]:
    """cmux agent messages in attachments, and nothing else from them.

    - ``hook_*`` (e.g. ``hook_additional_context``): delivered with a prompt the human submitted.
    - ``queued_command``: delivered while Claude was busy; the block is in ``prompt``.

    The same message id may also show up through another path; the console keeps one bubble per id.
    """
    if not isinstance(att, dict):
        return []
    kind = str(att.get("type") or "")
    if kind.startswith("hook_"):
        raw = att.get("content")
    elif kind == "queued_command":
        raw = att.get("prompt")
    else:
        return []
    return [e for t in _texts(raw) for e in (_cmux_events(t) or [])]


def _texts(raw: Any) -> list[str]:
    """Strings of an attachment field: a string, a list of strings, or text blocks."""
    if isinstance(raw, str):
        return [raw]
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for c in raw:
        if isinstance(c, str):
            out.append(c)
        elif isinstance(c, dict) and c.get("type") == "text" and isinstance(c.get("text"), str):
            out.append(c["text"])
    return out


def _number(seq: int, obj: dict[str, Any], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ts = obj.get("timestamp") if isinstance(obj.get("timestamp"), str) else None
    for i, e in enumerate(events):
        e["seq"] = seq
        e["sub"] = i
        if ts:
            e["ts"] = ts
    return events


def map_raw_line(seq: int, raw: bytes | str, *, sidechain: bool = False) -> list[dict[str, Any]]:
    """Parse and map one line. Lines that are not JSON give no events."""
    try:
        obj = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        return []
    return map_line(seq, obj, sidechain=sidechain)
