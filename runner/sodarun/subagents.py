"""Subagent transcripts as read-only "sub-sessions" of a Claude Code session.

Claude Code writes each subagent's transcript next to its parent's::

    ~/.claude/projects/<proj>/<sessionId>.jsonl                       # the parent
    ~/.claude/projects/<proj>/<sessionId>/subagents/agent-<agentId>.jsonl
    ~/.claude/projects/<proj>/<sessionId>/subagents/agent-<agentId>.meta.json  # not read: the console
                                                         # takes the description from the parent's tasks

Every line of a subagent transcript has ``isSidechain: true``. The console streams one as
``<sessionId>.agent.<agentId>`` (dots need no URL encoding); write commands never accept that id,
so a sub-session is view-only end to end.

The agent id is checked as hex before it is used in a path, and the file must sit directly in the
parent's ``subagents/`` folder after ``realpath``, with no symlink on the way.
"""

from __future__ import annotations

import re
from pathlib import Path

AGENT_ID_RE = re.compile(r"^[0-9a-f]{8,40}\Z")
STREAM_ID_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9-]{7,63})(?:\.agent\.([0-9a-f]{8,40}))?\Z")


def split_stream_id(stream_id: str) -> tuple[str, str | None] | None:
    """``(sessionId, agentId | None)``, or ``None`` when the id is not a valid stream id."""
    m = STREAM_ID_RE.match(stream_id)
    return (m.group(1), m.group(2)) if m else None


def subagent_stream_id(session_id: str, agent_id: str) -> str:
    return f"{session_id}.agent.{agent_id}"


def _subagents_dir(parent: Path) -> Path | None:
    """The parent's real ``<sessionId>/subagents`` folder, or ``None`` (missing, a symlink, elsewhere)."""
    session_dir = parent.parent / parent.stem
    folder = session_dir / "subagents"
    try:
        if session_dir.is_symlink() or folder.is_symlink() or not folder.is_dir():
            return None
        real = folder.resolve(strict=True)
        if real != parent.resolve(strict=True).parent / parent.stem / "subagents":
            return None
    except OSError:
        return None
    return real


def subagent_transcript(parent: Path, agent_id: str) -> Path | None:
    """``…/<sessionId>/subagents/agent-<agentId>.jsonl`` of ``parent``, or ``None`` when it is not safe."""
    if not AGENT_ID_RE.match(agent_id):
        return None
    folder = _subagents_dir(parent)
    if folder is None:
        return None
    path = folder / f"agent-{agent_id}.jsonl"
    try:
        if path.is_symlink() or not path.is_file():
            return None
        real = path.resolve(strict=True)
    except OSError:
        return None
    return real if real.parent == folder else None
