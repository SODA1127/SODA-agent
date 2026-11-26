"""Wire messages between soda-runner and the RunnerHub Durable Object (JSON text frames).

Runner → hub::

    {"type": "hello", "version": "0.1.0"}
    {"type": "ping"}                                   # every 30 s; hub auto-answers {"type":"pong"}
    {"type": "sessions", "items": [SessionItem, …]}    # on connect, then when the list changes
    {"type": "transcript", "sessionId", "events": [Event, …], "cursor": <last line read>,
     "reset"?: true,     # line numbers restarted (file truncated/replaced): drop what you have
     "backlog"?: true}   # answer to a subscribe (recent history), not a live append
    # events: transcript.py; plus {seq, sub: 1000, kind: "tasks", items} (tasks.py), a full snapshot
    # of the background tasks, sent with every subscribe answer and whenever the set changes
    {"type": "unavailable", "sessionId", "reason": "unknown_session" | "no_transcript"}
    {"type": "catalog", "sessionId", "items": [{name, description, source, interactive?, hint?}, …]}
                         # on subscribe: slash commands and skills (catalog.py), ≤ 500 items, ≤ 64 KiB

    {"type": "status", "remote": {"disabled": bool}}   # when remote.disabled appears/goes
    {"type": "projects", "items": [ProjectItem, …]}    # every 30 s when changed, and on list_projects
    {"type": "workspaces", "items": [WorkspaceItem, …]}  # cmux sidebar mirror, every 5 s when changed
    {"type": "command_result", "reqId", "ok", "error"?, "data"?}
    {"type": "permission_ask", "askId", "sessionId", "cwd", "tool", "input", "reason", "ts", "title"?}
    {"type": "permission_closed", "askId", "by": "console" | "timeout" | "local" | "runner_offline" | "error"}

``hello`` also carries ``"remote": {"disabled": bool, "roots": [...]}``.

Hub → runner::

    {"type": "subscribe", "sessionId", "since"?: <seq>}  # since omitted: the last 200 lines
    {"type": "unsubscribe", "sessionId"}
    {"type": "pong"}
    {"type": "send_message", "reqId", "sessionId", "text"}
    {"type": "send_slash", "reqId", "sessionId", "text"}  # "/name args" typed into the prompt (slash.py)
                         # data: {sessionId, command, confirmed, screen?, screenAt?} (screen: interactive commands)
    {"type": "read_screen", "reqId", "sessionId"}      # the visible screen, redacted, ≤ 16 KiB
    {"type": "send_key", "reqId", "sessionId", "key"}  # key: "escape" only; then the screen again
    {"type": "create_project", "reqId", "name", "description"?, "initPrompt"?}
    {"type": "create_session", "reqId", "projectPath", "prompt", "name"?}
    {"type": "list_projects", "reqId"}
    {"type": "permission_decision", "reqId", "askId", "allow"}
    {"type": "trust_folder", "reqId", "sessionId"}      # answer Claude's folder trust prompt (checked on screen)
    {"type": "close_session", "reqId", "sessionId"}     # close a console-created session's workspace
    {"type": "attach_begin", "reqId", "uploadId", "sessionId", "name"?, "mime", "size", "sha256"}
    {"type": "attach_chunk", "reqId", "uploadId", "index", "data"}   # data: base64, ≤ 512 KiB raw
    {"type": "attach_end", "reqId", "uploadId"}
    {"type": "attach_abort", "reqId", "uploadId"}
    {"type": "catalog", "sessionId"}                   # answer with a fresh catalog frame
    {"type": "history", "reqId", "sessionId", "beforeSeq", "limit"}   # older lines → history_frames
    # (attachments.py; ``name`` is the user's file name and is never used or logged)
    {"type": "fetch_media", "reqId", "sessionId", "ref", "variant"?: "poster"}
    {"type": "media_ack", "reqId", "index"}
    {"type": "media_cancel", "reqId"}
    {"type": "fetch_file", "reqId", "sessionId", "ref", "stepUp": true}   # download; the hub sets stepUp

Media (media.py; viewing, no reply but the frames below)::

    runner → hub: media_begin{reqId, ref, mime, size} → media_chunk{reqId, index, data} × N
                  → media_end{reqId, sha256}  |  media_error{reqId, reason}

Write commands are checked again here (remote.py); the runner does not trust the hub.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .mediarefs import is_ref
from .sessions import SESSION_ID_RE
from .subagents import STREAM_ID_RE  # a session, or `<id>.agent.<agentId>` (view-only)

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


def history_frames(session_id: str, req_id: str, events: list[dict[str, Any]], *, from_seq: int, to_seq: int,
                   has_more: bool, target_bytes: int = TARGET_FRAME_BYTES, error: str | None = None) -> list[str]:
    """One older page as ``transcript`` frames with ``history: true``. Every frame carries the page
    range; the last one has ``final: true``. The hub sends them only to the console that asked and
    never into its live buffer."""
    frames: list[str] = []
    batch: list[dict[str, Any]] = []
    size = 0

    def emit(final: bool) -> None:
        msg: dict[str, Any] = {"type": "transcript", "sessionId": session_id, "events": batch, "history": True,
                               "reqId": req_id, "fromSeq": from_seq, "toSeq": to_seq, "hasMore": has_more,
                               "cursor": batch[-1]["seq"] if batch else 0, "final": final}
        if error and final:
            msg["error"] = error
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
    emit(final=True)
    return frames


def hello(version: str, remote: dict[str, Any] | None = None) -> str:
    msg: dict[str, Any] = {"type": "hello", "version": version}
    if remote is not None:
        msg["remote"] = remote
    return _dump(msg)


def workspaces_frame(items: list[Any]) -> str:
    return _dump({"type": "workspaces", "items": items})


def status_frame(remote: dict[str, Any]) -> str:
    return _dump({"type": "status", "remote": remote})


def projects_frame(items: list[Any]) -> str:
    return _dump({"type": "projects", "items": items})


def command_result(req_id: str, ok: bool, *, error: str | None = None, data: Any = None) -> str:
    msg: dict[str, Any] = {"type": "command_result", "reqId": req_id, "ok": ok}
    if error:
        msg["error"] = error
    if data is not None:
        msg["data"] = data
    return _dump(msg)


REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}\Z")
ASK_ID_RE = re.compile(r"^[a-f0-9]{24}\Z")
_COMMAND_FIELDS: dict[str, dict[str, type]] = {
    "send_message": {"sessionId": str, "text": str},
    "send_slash": {"sessionId": str, "text": str},
    "read_screen": {"sessionId": str},
    "send_key": {"sessionId": str, "key": str},
    "create_project": {"name": str},
    "create_session": {"projectPath": str, "prompt": str},
    "list_projects": {},
    "permission_decision": {"askId": str, "allow": bool},
    "trust_folder": {"sessionId": str},
    "close_session": {"sessionId": str},
    "attach_begin": {"uploadId": str, "sessionId": str, "mime": str, "size": int, "sha256": str},
    "attach_chunk": {"uploadId": str, "index": int, "data": str},
    "attach_end": {"uploadId": str},
    "attach_abort": {"uploadId": str},
    "history": {"sessionId": str, "beforeSeq": int, "limit": int},
}
_OPTIONAL_STR = {"create_project": ("description", "initPrompt"), "create_session": ("name",)}
ATTACH_COMMANDS = ("attach_begin", "attach_chunk", "attach_end", "attach_abort")
UPLOAD_ID_RE = re.compile(r"^[a-f0-9]{32}\Z")


def _parse_command(msg: dict[str, Any]) -> dict[str, Any] | None:
    t = msg["type"]
    req = msg.get("reqId")
    if not isinstance(req, str) or not REQ_ID_RE.match(req):
        return None
    out: dict[str, Any] = {"type": t, "reqId": req}
    for key, typ in _COMMAND_FIELDS[t].items():
        v = msg.get(key)
        if not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
            return None
        out[key] = v
    for key in _OPTIONAL_STR.get(t, ()):
        v = msg.get(key)
        if v is None:
            continue
        if not isinstance(v, str):
            return None
        out[key] = v
    if t == "history" and not (STREAM_ID_RE.match(out["sessionId"]) and 1 <= out["beforeSeq"] <= 10**12
                               and 1 <= out["limit"] <= 200):
        return None
    if t in ATTACH_COMMANDS and not UPLOAD_ID_RE.match(out["uploadId"]):
        return None
    if t in ("send_message", "send_slash", "read_screen", "send_key", "trust_folder", "close_session", "attach_begin") and not SESSION_ID_RE.match(out["sessionId"]):
        return None
    if t == "permission_decision" and not ASK_ID_RE.match(out["askId"]):
        return None
    return out


def _window(msg: dict[str, Any], out: dict[str, Any]) -> None:
    """The hub's chunk credit for this transfer, 1..4 (more is cut to 4)."""
    w = msg.get("window")
    if isinstance(w, int) and not isinstance(w, bool) and w >= 1:
        out["window"] = min(w, 4)


def _parse_media(msg: dict[str, Any]) -> dict[str, Any] | None:
    t = msg["type"]
    req = msg.get("reqId")
    if not isinstance(req, str) or not REQ_ID_RE.match(req):
        return None
    out: dict[str, Any] = {"type": t, "reqId": req}
    if t == "fetch_media":
        sid, ref, variant = msg.get("sessionId"), msg.get("ref"), msg.get("variant")
        if not isinstance(sid, str) or not SESSION_ID_RE.match(sid) or not is_ref(ref):
            return None
        if variant is not None and variant != "poster":
            return None
        out.update(sessionId=sid, ref=ref, **({"variant": variant} if variant else {}))
        _window(msg, out)
    elif t == "fetch_file":
        sid, ref = msg.get("sessionId"), msg.get("ref")
        if not isinstance(sid, str) or not SESSION_ID_RE.match(sid) or not is_ref(ref):
            return None
        out.update(sessionId=sid, ref=ref, stepUp=msg.get("stepUp") is True)
        _window(msg, out)
    elif t == "media_ack":
        index = msg.get("index")
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index <= 10_000:
            return None
        out["index"] = index
    return out


def sessions_frame(items: list[Any]) -> str:
    return _dump({"type": "sessions", "items": items})


def catalog_frame(session_id: str, items: list[Any]) -> str:
    return _dump({"type": "catalog", "sessionId": session_id, "items": items})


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
    if t in _COMMAND_FIELDS:
        return _parse_command(msg)
    if t in ("fetch_media", "fetch_file", "media_ack", "media_cancel"):
        return _parse_media(msg)
    if t == "catalog":  # a console has no `/` menu for this session: send one now
        sid = msg.get("sessionId")
        return {"type": "catalog", "sessionId": sid} if isinstance(sid, str) and SESSION_ID_RE.match(sid) else None
    if t in ("subscribe", "unsubscribe"):
        sid = msg.get("sessionId")
        if not isinstance(sid, str) or not STREAM_ID_RE.match(sid):
            return None
        out: dict[str, Any] = {"type": t, "sessionId": sid}
        since = msg.get("since")
        if t == "subscribe" and isinstance(since, int) and not isinstance(since, bool) and since >= 0:
            out["since"] = since
        return out
    return None
