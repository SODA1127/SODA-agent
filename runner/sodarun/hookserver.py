"""Unix socket for ``soda-hook`` (Claude Code PermissionRequest hook of remote sessions).

Socket: ``~/.config/soda-console/runner.sock``, mode 600, in a 700 directory. On macOS the
peer's uid is also checked with ``LOCAL_PEERCRED`` (Linux: ``SO_PEERCRED``); where neither
works the file modes are the only guard (same user only).

Wire (one JSON line each way)::

    hook → runner  {"v":1, "sessionId", "cwd", "tool", "input": {...}}
    runner → hook  {"behavior": "allow"} | {"behavior": "deny", "message": "..."}

Every path that does not end in a console "allow" is a deny: remote control off, hub not
connected, 120 s without an answer, the hub link dropping, a bad request.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import socket
import stat
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable

from .redact import redact_secrets
from .remote import ASK_TIMEOUT_SECONDS, AuditLog, private_dir, remote_disabled

log = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 1024 * 1024
#: The console shows the whole input (no redaction), capped so the frame stays small.
MAX_INPUT_CHARS = 64 * 1024

# macOS <sys/un.h>: SOL_LOCAL = 0, LOCAL_PEERCRED = 1, struct xucred {u_int version; uid_t uid; ...}
_SOL_LOCAL = 0
_LOCAL_PEERCRED = 0x001
_XUCRED_SIZE = 76


def peer_uid(sock: socket.socket) -> int | None:
    """Uid of the process on the other end of a unix socket, or None when the OS cannot say."""
    if hasattr(socket, "SO_PEERCRED"):  # Linux
        try:
            raw = sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
            return struct.unpack("3i", raw)[1]
        except OSError:
            return None
    try:
        raw = sock.getsockopt(_SOL_LOCAL, _LOCAL_PEERCRED, _XUCRED_SIZE)
    except OSError:
        return None
    if len(raw) < 8:
        return None
    version, uid = struct.unpack_from("=II", raw, 0)
    return uid if version == 0 else None


def decision(allow: bool, message: str = "") -> dict[str, Any]:
    if allow:
        return {"behavior": "allow"}
    return {"behavior": "deny", "message": message or "SODA 콘솔에서 거부했습니다."}


def parse_hook_request(line: bytes) -> dict[str, Any] | None:
    if not line or len(line) > MAX_REQUEST_BYTES:
        return None
    try:
        req = json.loads(line)
    except ValueError:
        return None
    if not isinstance(req, dict):
        return None
    sid, tool = req.get("sessionId"), req.get("tool")
    if not isinstance(sid, str) or not (0 < len(sid) <= 64) or not isinstance(tool, str) or not (0 < len(tool) <= 128):
        return None
    cwd = req.get("cwd") if isinstance(req.get("cwd"), str) else ""
    return {"sessionId": sid, "cwd": cwd[:1024], "tool": tool, "input": req.get("input")}


def format_input(tool_input: Any) -> str:
    """The full tool input for the approval sheet: Bash gets its command, others pretty JSON."""
    if isinstance(tool_input, dict) and isinstance(tool_input.get("command"), str) and len(tool_input) <= 3:
        text = tool_input["command"]
        desc = tool_input.get("description")
        if isinstance(desc, str) and desc:
            text = f"{text}\n\n# {desc}"
    else:
        text = json.dumps(tool_input, ensure_ascii=False, indent=2)
    if len(text) > MAX_INPUT_CHARS:
        text = text[:MAX_INPUT_CHARS] + f"\n… ({len(text) - MAX_INPUT_CHARS} more characters cut)"
    return text


@dataclass
class Pending:
    ask_id: str
    frame: dict[str, Any]
    future: asyncio.Future[tuple[bool, str]] = field(repr=False)


SendFn = Callable[[str], Awaitable[None]]


class PermissionBroker:
    """Turns hook requests into ``permission_ask`` frames and console decisions into answers."""

    def __init__(self, *, send: SendFn, connected: Callable[[], bool], disable_file: Path, audit: AuditLog,
                 title_of: Callable[[str], str | None] = lambda _sid: None,
                 timeout: float = ASK_TIMEOUT_SECONDS) -> None:
        self.send = send
        self.connected = connected
        self.disable_file = disable_file
        self.audit = audit
        self.title_of = title_of
        self.timeout = timeout
        self.pending: dict[str, Pending] = {}

    def open_frames(self) -> list[dict[str, Any]]:
        return [p.frame for p in self.pending.values()]

    async def ask(self, req: dict[str, Any], hook_gone: Callable[[], Awaitable[Any]] | None = None) -> dict[str, Any]:
        """``hook_gone()`` resolves when the hook process hangs up (Claude Code answered locally)."""
        target = f"{req['sessionId']} {req['tool']}"
        if remote_disabled(self.disable_file):
            self.audit.write("permission", target, "denied", detail="remote.disabled")
            return decision(False, "원격 제어가 꺼져 있어 거부했습니다 (remote.disabled).")
        if not self.connected():
            self.audit.write("permission", target, "denied", detail="hub not connected")
            return decision(False, "SODA 콘솔에 연결되어 있지 않아 거부했습니다.")
        ask_id = secrets.token_hex(12)
        frame: dict[str, Any] = {
            "type": "permission_ask",
            "askId": ask_id,
            "sessionId": req["sessionId"],
            "cwd": req["cwd"],
            "tool": req["tool"],
            "input": format_input(req["input"]),
            "reason": f"Claude Code가 {req['tool']} 도구를 쓰려고 승인을 요청합니다.",
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
        title = self.title_of(req["sessionId"])
        if title:
            frame["title"] = title
        fut: asyncio.Future[tuple[bool, str]] = asyncio.get_running_loop().create_future()
        self.pending[ask_id] = Pending(ask_id, frame, fut)
        by = "timeout"
        allow = False
        try:
            await self.send(json.dumps(frame, ensure_ascii=False, separators=(",", ":")))
            waiters: list[asyncio.Future[Any]] = [fut]
            gone_task = asyncio.ensure_future(hook_gone()) if hook_gone is not None else None
            if gone_task:
                waiters.append(gone_task)
            done, _ = await asyncio.wait(waiters, timeout=self.timeout, return_when=asyncio.FIRST_COMPLETED)
            if gone_task and not gone_task.done():
                gone_task.cancel()
            if fut in done:
                allow, by = fut.result()
            elif gone_task in done:
                by = "local"
        except Exception as e:  # sending failed: fail closed
            log.warning("permission ask failed: %s", type(e).__name__)
            by = "error"
        finally:
            self.pending.pop(ask_id, None)
            with contextlib.suppress(Exception):
                await self.send(json.dumps({"type": "permission_closed", "askId": ask_id, "by": by}))
        result = "allowed" if allow else "denied"
        self.audit.write("permission", target, result, detail=f"by={by} {redact_secrets(frame['input'])[:200]}")
        if allow:
            return decision(True)
        return decision(False, {
            "console": "SODA 콘솔에서 거부했습니다.",
            "timeout": "120초 안에 응답이 없어 거부했습니다.",
            "runner_offline": "SODA 콘솔 연결이 끊겨 거부했습니다.",
        }.get(by, "승인되지 않아 거부했습니다."))

    def decide(self, ask_id: str, allow: bool) -> bool:
        """A console decision. False when the ask is already closed."""
        p = self.pending.get(ask_id)
        if not p or p.future.done():
            return False
        p.future.set_result((allow, "console"))
        return True

    def hub_lost(self) -> None:
        """The hub link dropped: nobody can answer, deny everything open."""
        for p in list(self.pending.values()):
            if not p.future.done():
                p.future.set_result((False, "runner_offline"))


class HookServer:
    def __init__(self, path: Path, broker: PermissionBroker) -> None:
        self.path = path
        self.broker = broker
        self.server: asyncio.AbstractServer | None = None

    async def start(self) -> bool:
        private_dir(self.path.parent)
        if os.path.lexists(self.path):
            st = os.lstat(self.path)
            if not stat.S_ISSOCK(st.st_mode):
                log.error("%s exists and is not a socket; hook server not started", self.path)
                return False
            if await self._alive():
                log.error("another runner listens on %s; hook server not started", self.path)
                return False
            os.unlink(self.path)
        old = os.umask(0o077)
        try:
            self.server = await asyncio.start_unix_server(self._client, path=str(self.path), limit=MAX_REQUEST_BYTES + 1)
        finally:
            os.umask(old)
        os.chmod(self.path, 0o600)
        log.info("hook socket %s", self.path)
        return True

    async def _alive(self) -> bool:
        try:
            _r, w = await asyncio.wait_for(asyncio.open_unix_connection(str(self.path)), 1.0)
        except (OSError, TimeoutError):
            return False
        w.close()
        with contextlib.suppress(Exception):
            await w.wait_closed()
        return True

    async def close(self) -> None:
        if self.server:
            self.server.close()
            if hasattr(self.server, "close_clients"):  # Python 3.13+: also drop open hook connections
                self.server.close_clients()
            with contextlib.suppress(Exception):
                await self.server.wait_closed()
            with contextlib.suppress(OSError):
                os.unlink(self.path)

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        answer = decision(False, "잘못된 요청이라 거부했습니다.")
        try:
            sock = writer.get_extra_info("socket")
            uid = peer_uid(sock) if sock is not None else None
            if uid is not None and hasattr(os, "getuid") and uid != os.getuid():
                log.warning("hook socket: refused a peer with uid %s", uid)
                return
            try:
                line = await asyncio.wait_for(reader.readline(), 10)
            except (ValueError, asyncio.LimitOverrunError, TimeoutError):
                line = b""
            req = parse_hook_request(line)
            if req is not None:
                answer = await self.broker.ask(req, hook_gone=lambda: reader.read(1))
        except Exception as e:
            log.warning("hook client error: %s", type(e).__name__)
            answer = decision(False, "실행기 오류로 거부했습니다.")
        finally:
            with contextlib.suppress(Exception):
                writer.write((json.dumps(answer, ensure_ascii=False) + "\n").encode("utf-8"))
                await writer.drain()
            with contextlib.suppress(Exception):
                writer.close()
