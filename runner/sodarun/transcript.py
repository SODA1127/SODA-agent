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
    {seq, sub, ts, kind: "media", ref, mime, source: "inline" | "file", role, name?, toolId?}
    {seq, sub, ts, kind: "file", ref, name, ext, toolId?}   # any other file: a download chip

Media events never carry bytes (see ``mediarefs.py`` for the refs). ``inline``: a base64 image
block (a user's pasted image, or one inside tool_result content, nested or not). ``file``: an
image or video path in a Read/Write/Edit ``file_path``, a Bash command or its output, or assistant
text, once per path per line (at most 8). The console fetches the bytes with ``fetch_media``.
``file``: any other path from the same places that looks like a file (an extension, or a
``file_path`` input); no file system check here. Downloads use ``fetch_file`` (step-up).

Not sent: thinking, system lines, meta/sidechain/compact-summary user lines,
attachments, API bookkeeping lines, image data.

``cmux agent message`` text reaches Claude through hooks (Stop hook feedback, a wake
reminder, prompt context), so it lands in a user line wrapped in hook boilerplate. Only the
message blocks are sent from such a text, each as its own event; the wrapper is dropped.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .mediarefs import (
    FILE_TOOLS, MAX_PATHS_PER_LINE, ext_mime, file_ext, find_file_paths, find_paths, inline_ref, iter_images,
    normalize_file_path, normalize_path, path_ref,
)
from .subagents import AGENT_ID_RE
from .redact import (
    MESSAGE_EDGE_BYTES,
    TOOL_RESULT_EDGE_BYTES,
    cut_head,
    redact_secrets,
    safe_text as _safe_text,
    tool_input_summary as _tool_input_summary,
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
        "text": _safe_text(body, MESSAGE_EDGE_BYTES),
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
    events = _map_line(seq, obj, sidechain=sidechain)
    if sidechain:  # a subagent chat has no ref map: its images and files are not fetchable, so not shown
        events = [e for e in events if e.get("kind") not in ("media", "file")]
        for i, e in enumerate(events):
            e["sub"] = i
    return [{k: v for k, v in e.items() if k != "_target"} for e in events]


def media_targets(seq: int, obj: Any) -> list[tuple[str, tuple[str, Any]]]:
    """``(ref, target)`` for each media event of a line. Target: ``("inline", index)`` or ``("file", path)``.

    Main transcripts only: subagent (sidechain) lines never add refs, so nothing can be fetched for them.
    """
    return [(e["ref"], e["_target"]) for e in _map_line(seq, obj, refs_only=True) if e.get("kind") in ("media", "file")]


def _no_text(*_a: Any) -> str:
    return ""


def _media_name(path: str) -> str:
    return cut_head(redact_secrets(path.rsplit("/", 1)[-1]), 200)


def _map_line(seq: int, obj: Any, refs_only: bool = False, *, sidechain: bool = False) -> list[dict[str, Any]]:
    """``refs_only``: texts are not redacted or cut (the caller keeps only the media refs)."""
    safe_text = _no_text if refs_only else _safe_text
    tool_input_summary = _no_text if refs_only else _tool_input_summary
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
    image_index = {id(b): i for i, b in enumerate(iter_images(content))}
    # Paths in tool output are taken from Bash output only (Claude Code keeps ``stdout`` in
    # ``toolUseResult``); a Read of a text file that lists image names is not media.
    tur = obj.get("toolUseResult")
    bash_output = isinstance(tur, dict) and "stdout" in tur

    events: list[dict[str, Any]] = []
    pending_text: list[str] = []
    text_paths: list[str] = []
    text_files: list[str] = []
    paths_seen: set[str] = set()
    files_seen: set[str] = set()

    def inline_media(b: dict[str, Any], role: str, tool_id: str | None = None) -> dict[str, Any]:
        i = image_index[id(b)]
        e: dict[str, Any] = {"kind": "media", "ref": inline_ref(seq, i), "mime": b["source"]["media_type"],
                             "source": "inline", "role": role, "_target": ("inline", i)}
        if tool_id:
            e["toolId"] = tool_id
        return e

    def file_media(paths: list[str], role: str, tool_id: str | None = None) -> None:
        for p in paths:
            if p in paths_seen or len(paths_seen) >= MAX_PATHS_PER_LINE:
                continue
            paths_seen.add(p)
            e: dict[str, Any] = {"kind": "media", "ref": path_ref(p), "mime": ext_mime(p), "source": "file",
                                 "role": role, "name": _media_name(p), "_target": ("file", p)}
            if tool_id:
                e["toolId"] = tool_id
            events.append(e)

    def other_files(paths: list[str], tool_id: str | None = None) -> None:
        for p in paths:
            if p in files_seen or len(files_seen) >= MAX_PATHS_PER_LINE:
                continue
            files_seen.add(p)
            e: dict[str, Any] = {"kind": "file", "ref": path_ref(p), "name": _media_name(p),
                                 "ext": (file_ext(p) or "")[:12], "_target": ("file", p)}
            if tool_id:
                e["toolId"] = tool_id
            events.append(e)

    def flush_text() -> None:
        if pending_text:
            text = "\n\n".join(pending_text)
            events.append({"kind": "message", "role": kind, "text": safe_text(text, MESSAGE_EDGE_BYTES)})
            pending_text.clear()
        if text_paths:
            file_media(text_paths, "assistant")
            text_paths.clear()
        if text_files:
            other_files(text_files)
            text_files.clear()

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
                if kind == "assistant":
                    text_paths.extend(find_paths(b["text"]))
                    text_files.extend(find_file_paths(b["text"]))
        elif cmux_only:
            continue
        elif btype == "image" and kind == "user":
            if id(b) in image_index:
                flush_text()
                events.append(inline_media(b, "user"))
            else:
                pending_text.append(IMAGE_PLACEHOLDER)
        elif btype == "tool_use" and kind == "assistant":
            flush_text()
            tool_id = cut_head(str(b.get("id") or ""), 128)
            name = cut_head(str(b.get("name") or "tool"), 128)
            events.append({
                "kind": "tool_call",
                "id": tool_id,
                "name": name,
                "input": tool_input_summary(b.get("input")),
            })
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            if name in FILE_TOOLS and (path := normalize_path(inp.get("file_path"))):
                file_media([path], "assistant", tool_id)
            elif name in FILE_TOOLS and (path := normalize_file_path(inp.get("file_path"), need_ext=False)):
                other_files([path], tool_id)
            elif name == "Bash":
                file_media(find_paths(inp.get("command")), "assistant", tool_id)
                other_files(find_file_paths(inp.get("command")), tool_id)
        elif btype == "tool_result" and kind == "user":
            flush_text()
            tool_id = cut_head(str(b.get("tool_use_id") or ""), 128)
            text = _result_text(b.get("content"))
            result: dict[str, Any] = {
                "kind": "tool_result",
                "id": tool_id,
                "ok": not b.get("is_error", False),
                "text": safe_text(text, TOOL_RESULT_EDGE_BYTES),
            }
            extra = obj.get("toolUseResult")
            agent = extra.get("agentId") if isinstance(extra, dict) else None
            if isinstance(agent, str) and AGENT_ID_RE.match(agent):
                result["agentId"] = agent  # an Agent call: its transcript opens as a sub-session
            events.append(result)
            for img in iter_images(b.get("content")):
                events.append(inline_media(img, "assistant", tool_id))
            if bash_output:
                file_media(find_paths(text), "assistant", tool_id)
                other_files(find_file_paths(text), tool_id)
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
