"""MCP client: run a skill's ``mcp_servers`` and expose their tools as
:class:`RemoteTool` s (port of block/buzz ``buzz-agent`` MCP handling).

Each server is a stdio child process speaking the MCP subset in
:mod:`core.protocols.mcp_server` (``initialize`` → ``notifications/initialized``
→ ``tools/list`` → ``tools/call``). One :class:`~core.protocols.jsonrpc.Peer`
per server: its reader thread correlates answers, so :meth:`McpToolset.call`
is a plain blocking call with a timeout.

Rules (from buzz):

- Tool names are ``<server>__<tool>``. A remote name must match
  ``[A-Za-z0-9_-]{1,64}``, must not contain ``__``, and the full name must
  fit in 64 characters; others are skipped with a warning.
- At most :data:`MAX_SERVERS` servers (more is a config error) and
  :data:`MAX_TOOLS` tools in total (the rest are dropped with a warning).
  Descriptions and schemas are capped like built-in tools (1 KiB / 4 KiB).
- Child env: :data:`ENV_WHITELIST` from our environment plus the spec's
  ``env``. API keys in our environment do not reach the child.
- Each child runs in its own process group (``start_new_session``). On
  close, timeout or a broken connection the whole group gets SIGKILL.
- A server that timed out or broke is marked dead. The next call restarts it
  after an exponential backoff (``backoff_base_s * 2**n``), at most
  ``max_restarts`` times; after that its tools fail fast.
- A cancelled call (``ctx.cancel``) returns at once; the server keeps
  running and its late answer is dropped.

Permissions: a :class:`RemoteTool` is never read-only, so the gate treats it
like any non-built-in tool: read-only → DENY, workspace-write → ASK (DENY in
unattended runs), full → ALLOW. Servers are human-configured (skill manifest,
ACP client) and run OUTSIDE the OS sandbox. So they never start in the
workspace: the cwd is :data:`NEUTRAL_CWD` (``/``) unless the caller passes
one, and the command is resolved to an absolute path once, at
:meth:`McpToolset.start` (relative commands and relative ``PATH`` entries
are refused). A restart runs that same file, so code the agent writes in
the workspace (``./server``, a planted binary on a relative ``PATH`` entry,
a local ``node_modules``) is never what runs. Skill sprints start servers
only under the ``full`` profile (core/harness.py).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.protocols import SODA_VERSION
from core.protocols.jsonrpc import (
    ConnectionClosed,
    JsonRpcError,
    Peer,
    RequestCancelled,
    RequestTimeout,
)
from core.protocols.mcp_server import DEFAULT_PROTOCOL_VERSION
from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.registry import FALLBACK_SCHEMA, ToolRegistry, cap_description, cap_schema

logger = logging.getLogger(__name__)

MAX_SERVERS = 16
MAX_TOOLS = 128
MAX_TOOL_NAME = 64
MAX_LIST_PAGES = 10
SEPARATOR = "__"
ENV_WHITELIST = ("PATH", "HOME", "TERM", "LANG", "LC_ALL", "TMPDIR")
CALL_TIMEOUT_S = 120.0
START_TIMEOUT_S = 10.0
MAX_RESTARTS = 3
BACKOFF_BASE_S = 1.0
STOP_GRACE_S = 0.5
STDERR_LINE_MAX = 1000
NEUTRAL_CWD = "/"

SERVER_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
TOOL_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class ServerSpec:
    name: str
    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def of(cls, obj: Any) -> ServerSpec:
        """From a dict, a ``core.skill_manifest.McpServer`` or a ServerSpec."""
        if isinstance(obj, ServerSpec):
            return obj
        if hasattr(obj, "model_dump"):
            obj = obj.model_dump()
        if not isinstance(obj, Mapping):
            raise ValueError(f"MCP server spec must be a mapping, got {type(obj).__name__}")
        name, command = obj.get("name"), obj.get("command")
        if not isinstance(name, str) or not SERVER_NAME_RE.match(name) or SEPARATOR in name:
            raise ValueError(f"bad MCP server name {name!r}: use [A-Za-z0-9_-]{{1,32}} without '__'")
        if not isinstance(command, str) or not command:
            raise ValueError(f"MCP server {name}: 'command' is required")
        args = obj.get("args") or []
        env = obj.get("env") or {}
        if not isinstance(args, (list, tuple)) or not isinstance(env, Mapping):
            raise ValueError(f"MCP server {name}: 'args' must be a list and 'env' a mapping")
        return cls(name, command, tuple(str(a) for a in args), {str(k): str(v) for k, v in env.items()})


def child_env(extra: Mapping[str, str]) -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_WHITELIST if k in os.environ}
    env.update(extra)
    return env


def resolve_command(command: str, env: Mapping[str, str]) -> str:
    """``command`` as an absolute, executable path, or ``ValueError``.

    A command with a slash must be absolute. A bare name is looked up in
    the absolute entries of the child's ``PATH`` only (``.`` or ``bin`` would
    depend on the cwd)."""
    if os.sep in command:
        if not os.path.isabs(command):
            raise ValueError(f"command {command!r} must be absolute or a bare name on PATH")
        found = command if os.path.isfile(command) and os.access(command, os.X_OK) else None
    else:
        dirs = [d for d in env.get("PATH", "").split(os.pathsep) if d and os.path.isabs(d)]
        found = shutil.which(command, path=os.pathsep.join(dirs)) if dirs else None
    if found is None:
        raise ValueError(f"command {command!r} not found or not executable")
    return os.path.realpath(found)


def result_text(result: Any) -> tuple[bool, str]:
    """``(ok, text)`` from an MCP ``CallToolResult``."""
    if not isinstance(result, dict):
        return False, f"bad tools/call result: {type(result).__name__}"
    parts: list[str] = []
    for item in result.get("content") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource" and isinstance(item.get("resource"), dict):
            res = item["resource"]
            parts.append(str(res["text"]) if "text" in res else f"[resource: {res.get('uri', '?')}]")
        elif kind == "resource_link":
            parts.append(f"[resource: {item.get('uri', '?')}]")
        else:
            parts.append(f"[{kind} content: {item.get('mimeType', 'unknown type')}]")
    if not parts and "structuredContent" in result:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False, default=str))
    return not bool(result.get("isError")), "\n".join(parts)


class RemoteTool(Tool):
    """A tool of an MCP server, named ``<server>__<tool>``."""

    read_only = False

    def __init__(self, toolset: McpToolset, server: str, remote_name: str,
                 description: str, input_schema: Any) -> None:
        self.toolset = toolset
        self.server = server
        self.remote_name = remote_name
        self.name = f"{server}{SEPARATOR}{remote_name}"
        self.description = cap_description(f"[{server}] {description}".strip())
        schema = input_schema if isinstance(input_schema, dict) and input_schema.get("type") == "object" \
            else dict(FALLBACK_SCHEMA)
        try:
            self.input_schema = cap_schema(schema)
        except (TypeError, ValueError):
            self.input_schema = dict(FALLBACK_SCHEMA)

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return self.toolset.call(self.server, self.remote_name, args, cancel=ctx.cancel)


class _Server:
    def __init__(self, spec: ServerSpec) -> None:
        self.spec = spec
        self.command: str | None = None  # absolute path, resolved once at start
        self.proc: subprocess.Popen | None = None
        self.peer: Peer | None = None
        self.tools: list[dict] = []
        self.dead = True
        self.dead_reason = "not started"
        self.restarts = 0
        self.next_start_at = 0.0
        self.lock = threading.RLock()  # start/restart/kill; RLock: peer.close() calls _on_close

    @property
    def label(self) -> str:
        return f"mcp:{self.spec.name}"


class McpToolset:
    """The MCP servers of one session or sprint. Use as a context manager,
    or call :meth:`close` (always, e.g. in ``finally``)."""

    def __init__(self, servers: Iterable[Any], *, call_timeout_s: float = CALL_TIMEOUT_S,
                 start_timeout_s: float = START_TIMEOUT_S, max_restarts: int = MAX_RESTARTS,
                 backoff_base_s: float = BACKOFF_BASE_S) -> None:
        specs = [ServerSpec.of(s) for s in servers]
        if len(specs) > MAX_SERVERS:
            raise ValueError(f"too many MCP servers: {len(specs)} (max {MAX_SERVERS})")
        names = [s.name for s in specs]
        dupes = sorted({n for n in names if names.count(n) > 1})
        if dupes:
            raise ValueError(f"duplicate MCP server names: {', '.join(dupes)}")
        self._servers = {s.name: _Server(s) for s in specs}
        self.call_timeout_s = call_timeout_s
        self.start_timeout_s = start_timeout_s
        self.max_restarts = max_restarts
        self.backoff_base_s = backoff_base_s
        self.cwd: Path | None = None
        self.closed = False
        self._tools: list[RemoteTool] = []

    def __enter__(self) -> McpToolset:
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ── lifecycle ────────────────────────────────────────────────────────

    def start(self, cwd: Path | str = NEUTRAL_CWD) -> list[RemoteTool]:
        """Resolve each command to an absolute path, start every server in
        ``cwd`` (default: ``/``, never the workspace) and collect their
        tools. A server that fails to start is logged and marked dead (no
        tools from it)."""
        self.cwd = Path(cwd)
        for srv in self._servers.values():
            with srv.lock:
                try:
                    srv.command = resolve_command(srv.spec.command, child_env(srv.spec.env))
                    self._spawn(srv)
                except Exception as e:  # noqa: BLE001 — one bad server must not stop the rest
                    logger.warning("[%s] did not start: %s", srv.label, e)
                    self._mark_dead(srv, f"start failed: {e}", backoff=False)
        self._tools = self._collect_tools()
        return list(self._tools)

    def tools(self) -> list[RemoteTool]:
        return list(self._tools)

    def register_into(self, registry: ToolRegistry) -> int:
        """Add every remote tool; a name the registry already has is skipped."""
        n = 0
        for tool in self._tools:
            if tool.name in registry:
                logger.warning("MCP tool %s clashes with a registered tool; skipped", tool.name)
                continue
            registry.register(tool)
            n += 1
        return n

    def command_path(self, name: str) -> str | None:
        """The absolute command path resolved at start (None if it failed)."""
        return self._servers[name].command

    def is_dead(self, name: str) -> bool:
        return self._servers[name].dead

    def close(self) -> None:
        self.closed = True
        for srv in self._servers.values():
            with srv.lock:
                self._stop(srv, graceful=True)
                srv.dead, srv.dead_reason = True, "closed"

    # ── calls ────────────────────────────────────────────────────────────

    def call(self, server: str, tool: str, args: dict, *, timeout: float | None = None,
             cancel: threading.Event | None = None) -> ToolResult:
        srv = self._servers.get(server)
        if srv is None:
            return ToolResult(False, f"unknown MCP server: {server}")
        label = f"{server}{SEPARATOR}{tool}"
        if self.closed:
            return ToolResult(False, f"{label}: MCP servers are closed")
        with srv.lock:
            problem = self._ensure_alive(srv)
            peer = srv.peer
        if problem is not None or peer is None:
            return ToolResult(False, f"{label}: {problem or 'server is not running'}")
        timeout = self.call_timeout_s if timeout is None else timeout
        try:
            result = peer.request("tools/call", {"name": tool, "arguments": args or {}},
                                  timeout=timeout, cancel=cancel)
        except RequestCancelled:
            return ToolResult(False, f"{label}: cancelled")
        except RequestTimeout:
            with srv.lock:
                if srv.peer is peer:
                    self._mark_dead(srv, f"call to {tool} timed out")
            return ToolResult(False, f"{label}: timed out after {timeout:g}s; the server was stopped "
                                     "and restarts on the next call")
        except ConnectionClosed as e:
            with srv.lock:
                if srv.peer is peer:
                    self._mark_dead(srv, f"connection closed: {e}")
            return ToolResult(False, f"{label}: the server stopped ({e}); it restarts on the next call")
        except JsonRpcError as e:
            return ToolResult(False, f"{label}: error {e.code}: {e.message}")
        ok, text = result_text(result)
        return ToolResult(ok, text)

    def _ensure_alive(self, srv: _Server) -> str | None:
        """Restart a dead server if allowed now. Returns a problem or None. Caller holds the lock."""
        if not srv.dead:
            return None
        if self.cwd is None or srv.command is None:
            return "server was never started"
        if srv.restarts >= self.max_restarts:
            return f"server is dead ({srv.dead_reason}); gave up after {srv.restarts} restart(s)"
        wait = srv.next_start_at - time.monotonic()
        if wait > 0:
            return f"server is dead ({srv.dead_reason}); restart allowed in {wait:.1f}s"
        srv.restarts += 1
        logger.info("[%s] restarting (%d/%d)", srv.label, srv.restarts, self.max_restarts)
        try:
            self._spawn(srv)
        except Exception as e:  # noqa: BLE001
            self._mark_dead(srv, f"restart failed: {e}")
            return f"server restart failed: {e}"
        return None

    # ── process handling (caller holds srv.lock) ─────────────────────────

    def _spawn(self, srv: _Server) -> None:
        self._stop(srv, graceful=False)
        spec = srv.spec
        if srv.command is None:
            raise ValueError("command was not resolved")
        proc = subprocess.Popen(
            [srv.command, *spec.args], cwd=str(self.cwd), env=child_env(spec.env),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            start_new_session=True,
        )
        srv.proc = proc
        threading.Thread(target=_drain_stderr, args=(proc, srv.label), daemon=True).start()
        peer = Peer(proc.stdout, proc.stdin, name=srv.label,  # type: ignore[arg-type]
                    on_close=lambda reason, s=srv, p=proc: self._on_close(s, p, reason))
        srv.peer = peer
        peer.start()
        try:
            peer.request("initialize", {"protocolVersion": DEFAULT_PROTOCOL_VERSION, "capabilities": {},
                                        "clientInfo": {"name": "soda-agent", "version": SODA_VERSION}},
                         timeout=self.start_timeout_s)
            peer.notify("notifications/initialized")
            srv.tools = self._list_tools(peer)
        except Exception:
            self._stop(srv, graceful=False)
            raise
        srv.dead, srv.dead_reason = False, ""
        logger.info("[%s] started (pid %d, %d tools)", srv.label, proc.pid, len(srv.tools))

    def _list_tools(self, peer: Peer) -> list[dict]:
        tools: list[dict] = []
        cursor = None
        for _ in range(MAX_LIST_PAGES):
            res = peer.request("tools/list", {"cursor": cursor} if cursor else {}, timeout=self.start_timeout_s)
            page = res.get("tools") if isinstance(res, dict) else None
            tools.extend(t for t in (page or []) if isinstance(t, dict))
            cursor = res.get("nextCursor") if isinstance(res, dict) else None
            if not cursor or len(tools) > MAX_TOOLS:
                break
        return tools

    def _on_close(self, srv: _Server, proc: subprocess.Popen, reason: str) -> None:
        """The connection broke (EOF, oversized frame): mark the server dead."""
        if self.closed:
            return
        with srv.lock:
            if srv.proc is proc and not srv.dead:
                logger.warning("[%s] connection closed: %s", srv.label, reason)
                self._mark_dead(srv, f"connection closed: {reason}")

    def _mark_dead(self, srv: _Server, reason: str, *, backoff: bool = True) -> None:
        self._stop(srv, graceful=False)
        srv.dead, srv.dead_reason = True, reason
        delay = self.backoff_base_s * (2 ** srv.restarts) if backoff else 0.0
        srv.next_start_at = time.monotonic() + delay

    def _stop(self, srv: _Server, *, graceful: bool) -> None:
        proc, peer = srv.proc, srv.peer
        srv.proc = srv.peer = None
        if peer is not None:
            peer.close("stopped")  # closes the child's stdin once queued frames are out
        if proc is None:
            return
        if graceful:
            try:
                proc.wait(timeout=STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                pass
        try:
            os.killpg(proc.pid, signal.SIGKILL)  # the group: grandchildren too
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            logger.warning("[%s] pid %d did not exit after SIGKILL", srv.label, proc.pid)

    # ── tools ────────────────────────────────────────────────────────────

    def _collect_tools(self) -> list[RemoteTool]:
        out: list[RemoteTool] = []
        seen: set[str] = set()
        dropped = 0
        for srv in self._servers.values():
            for raw in srv.tools:
                name = raw.get("name")
                if not isinstance(name, str) or not TOOL_NAME_RE.match(name) or SEPARATOR in name:
                    logger.warning("[%s] skipping tool with a bad name: %r", srv.label, name)
                    continue
                full = f"{srv.spec.name}{SEPARATOR}{name}"
                if len(full) > MAX_TOOL_NAME or full in seen:
                    logger.warning("[%s] skipping tool %r (name too long or duplicate)", srv.label, full)
                    continue
                if len(out) >= MAX_TOOLS:
                    dropped += 1
                    continue
                seen.add(full)
                desc = raw.get("description")
                out.append(RemoteTool(self, srv.spec.name, name, desc if isinstance(desc, str) else "",
                                      raw.get("inputSchema")))
        if dropped:
            logger.warning("MCP tool cap %d reached: %d tool(s) dropped", MAX_TOOLS, dropped)
        return out


def _drain_stderr(proc: subprocess.Popen, label: str) -> None:
    """Child stderr → our log (debug), so a chatty server cannot block on a full pipe."""
    stream = proc.stderr
    if stream is None:
        return
    try:
        for line in stream:
            logger.debug("[%s] %s", label, line[:STDERR_LINE_MAX].decode("utf-8", "replace").rstrip())
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass
