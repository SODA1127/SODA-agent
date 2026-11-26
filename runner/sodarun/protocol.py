"""Wire messages between soda-runner and the RunnerHub Durable Object (JSON text frames).

Runner → hub::

    {"type": "hello", "version": "0.1.0"}
    {"type": "ping"}                                   # every 30 s; hub auto-answers {"type":"pong"}
    {"type": "sessions", "items": [SessionItem, …]}    # on connect, then when the list changes
    {"type": "transcript", "sessionId", "events": [Event, …], "cursor": <last line read>,
     "reset"?: true,     # line numbers restarted (file truncated/replaced): drop what you have
     "backlog"?: true}   # answer to a subscribe (recent history), not a live append
    {"type": "unavailable", "sessionId", "reason": "unknown_session" | "no_transcript"}

Hub → runner::

    {"type": "subscribe", "sessionId", "since"?: <seq>}  # since omitted: the last 200 lines
    {"type": "unsubscribe", "sessionId"}
    {"type": "pong"}
"""

from __future__ import annotations

import json
from typing import Any

from .sessions import SESSION_ID_RE

MAX_FRAME_BYTES = 1024 * 1024  # the hub drops anything larger
TARGET_FRAME_BYTES = 256 * 1024  # transcript batches are split around this size
PING = '{"type":"ping"}'  # exact text: the hub answers it without waking up
PONG = '{"type":"pong"}'


def _dump(obj: dict[str, Any]) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def transcript_frames(session_id: str, events: list[dict[str, Any]], cursor: int, *,
                      reset: bool = False, backlog: bool = False,
                      target_bytes: int = TARGET_FRAME_BYTES) -> list[str]:
    """Split one transcript update into frames of about ``target_bytes``.

    ``reset`` goes on the first frame only. ``cursor`` of each frame is the last
    seq it carries; the final frame carries the real cursor. An event that alone
    exceeds :data:`MAX_FRAME_BYTES` is dropped (the mapper caps sizes, so this
    should not happen).
    """
    frames: list[str] = []
    batch: list[dict[str, Any]] = []
    size = 0

    def emit(final: bool) -> None:
        msg: dict[str, Any] = {"type": "transcript", "sessionId": session_id, "events": batch,
                               "cursor": cursor if final else batch[-1]["seq"]}
        if reset and not frames:
            msg["reset"] = True
        if backlog:
            msg["backlog"] = True
        frames.append(_dump(msg))

    for ev in events:
        n = len(_dump(ev).encode("utf-8")) + 1
        if n > MAX_FRAME_BYTES - 1024:
            continue
        if batch and size + n > target_bytes:
            emit(final=False)
            batch = []
            size = 0
        batch.append(ev)
        size += n
    if batch or not frames:
        emit(final=True)
    return frames


def hello(version: str) -> str:
    return _dump({"type": "hello", "version": version})


def sessions_frame(items: list[Any]) -> str:
    return _dump({"type": "sessions", "items": items})


def unavailable(session_id: str, reason: str) -> str:
    return _dump({"type": "unavailable", "sessionId": session_id, "reason": reason})


def parse_hub_message(raw: str | bytes) -> dict[str, Any] | None:
    """A validated hub → runner message, or ``None`` for anything unexpected."""
    if isinstance(raw, bytes | bytearray):
        if len(raw) > MAX_FRAME_BYTES:
            return None
        raw = raw.decode("utf-8", errors="replace")
    if len(raw) > MAX_FRAME_BYTES:
        return None
    try:
        msg = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(msg, dict):
        return None
    t = msg.get("type")
    if t == "pong":
        return {"type": "pong"}
    if t in ("subscribe", "unsubscribe"):
        sid = msg.get("sessionId")
        if not isinstance(sid, str) or not SESSION_ID_RE.match(sid):
            return None
        out: dict[str, Any] = {"type": t, "sessionId": sid}
        since = msg.get("since")
        if t == "subscribe" and isinstance(since, int) and not isinstance(since, bool) and since >= 0:
            out["since"] = since
        return out
    return None
