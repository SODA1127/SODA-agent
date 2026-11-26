"""soda-mcp: SODA's built-in tools as an MCP server over stdio.

Hand-rolled MCP subset (JSON-RPC 2.0, one JSON value per line):

- ``initialize`` → ``{protocolVersion, capabilities: {tools}, serverInfo}``
  (the client's version if known, else :data:`DEFAULT_PROTOCOL_VERSION`)
- ``notifications/initialized`` (ignored), ``ping`` → ``{}``
- ``tools/list`` → every tool of ``default_registry()`` (read-only profile:
  only read-only tools). Descriptions and schemas are capped like the
  registry caps them for providers (1 KiB / 4 KiB).
- ``tools/call {name, arguments}`` → ``{content: [{type: text, text}], isError}``.
  An unknown tool or bad ``arguments`` is a JSON-RPC error (-32602).

Every call passes the permission gate first. The server is unattended:
ASK is DENY. Settings come from the environment:

- the workspace is the directory the server starts in;
- ``SODA_PROFILE``: read-only | workspace-write (default) | full;
- ``SODA_SANDBOX``: shell runs under sandbox-exec unless ``0`` (only with full);
- ``SODA_AUDIT_LOG``: permission audit file (default ``logs/permissions.jsonl``);
- ``SODA_LOG_LEVEL``: stderr log level (default WARNING).

Requests run one at a time, in order. stdout carries only protocol frames.
"""
from __future__ import annotations

import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any, BinaryIO

from core.llm.types import ToolCall
from core.protocols import SODA_VERSION
from core.protocols.jsonrpc import INVALID_PARAMS, METHOD_NOT_FOUND, Incoming, JsonRpcError, Peer
from core.protocols.settings import audit_path_from_env, settings_from_env, setup_stdio_server
from core.tools.base import ToolContext
from core.tools.permission import PermissionGate
from core.tools.registry import ToolRegistry, cap_description, cap_schema, default_registry
from core.tools.sandbox import SandboxRoots

logger = logging.getLogger(__name__)

SUPPORTED_PROTOCOL_VERSIONS = ("2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25")
DEFAULT_PROTOCOL_VERSION = "2025-06-18"
SERVER_NAME = "soda-mcp"


def negotiate_version(requested: Any) -> str:
    return requested if requested in SUPPORTED_PROTOCOL_VERSIONS else DEFAULT_PROTOCOL_VERSION


def server_registry(profile: str) -> ToolRegistry:
    reg = default_registry()
    if profile == "read-only":
        reg = reg.subset([n for n in reg.names() if reg.get(n).read_only])
    return reg


class McpToolServer:
    """Request handler for one stdio connection."""

    def __init__(self, cwd: Path, profile: str, sandbox: bool, *,
                 audit_path: Path | None = None, tmp_dir: Path | None = None) -> None:
        self.registry = server_registry(profile)
        self.gate = PermissionGate(profile, interactive=False, audit_path=audit_path)
        roots = None
        if sandbox:  # resolved once for the connection (core/tools/sandbox.py)
            roots = SandboxRoots.resolve(cwd.resolve(), (tmp_dir,) if tmp_dir else ())
        self.ctx = ToolContext(cwd=cwd.resolve(), sandbox=sandbox, tmp_dir=tmp_dir, sandbox_roots=roots)
        self.profile = profile

    def handle(self, req: Incoming) -> Any:
        method = req.method
        if method == "initialize":
            params = req.params if isinstance(req.params, dict) else {}
            return {
                "protocolVersion": negotiate_version(params.get("protocolVersion")),
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": SODA_VERSION},
            }
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": [
                {"name": t.name, "description": cap_description(t.description),
                 "inputSchema": cap_schema(t.input_schema)}
                for t in (self.registry.get(n) for n in self.registry.names())
            ]}
        if method == "tools/call":
            return self._call(req)
        raise JsonRpcError(METHOD_NOT_FOUND, f"method not found: {method}")

    def _call(self, req: Incoming) -> dict:
        params = req.params if isinstance(req.params, dict) else {}
        name = params.get("name")
        args = params.get("arguments")
        if args is None:
            args = {}
        if not isinstance(name, str) or not isinstance(args, dict):
            raise JsonRpcError(INVALID_PARAMS, "tools/call needs a string 'name' and an object 'arguments'")
        tool = self.registry.get(name)
        if tool is None:
            raise JsonRpcError(INVALID_PARAMS, f"unknown tool: {name}")
        call = ToolCall(id=f"mcp-{req.id}", name=name, args=args)
        auth = self.gate.authorize(call, tool)
        if not auth.allowed:
            return _text_result(f"permission denied: {auth.reason}", is_error=True)
        result = tool.run(args, self.ctx)
        return _text_result(result.text, is_error=not result.ok)


def _text_result(text: str, *, is_error: bool) -> dict:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def notification(method: str, params: Any) -> None:
    logger.debug("notification %s", method)


def serve(rfile: BinaryIO, wfile: BinaryIO, cwd: Path, profile: str, sandbox: bool, *,
          audit_path: Path | None = None) -> int:
    """Run until EOF. Returns 0, or 1 when the connection broke (oversized frame)."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="soda-mcp-")).resolve()
    try:
        server = McpToolServer(cwd, profile, sandbox, audit_path=audit_path, tmp_dir=tmp_dir)
        peer = Peer(rfile, wfile, on_request=server.handle, on_notification=notification, name="soda-mcp")
        logger.info("soda-mcp: cwd=%s profile=%s sandbox=%s", server.ctx.cwd, profile, sandbox)
        peer.start()
        peer.wait_closed()
        peer.join_writer(5)
        return 0 if peer.close_reason == "eof" else 1
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main(env: Mapping[str, str] | None = None) -> int:
    env = os.environ if env is None else env
    rfile, wfile = setup_stdio_server(env)
    try:
        profile, sandbox = settings_from_env(env)
    except ValueError as e:
        logger.error("soda-mcp: %s", e)
        sys.stderr.write(f"soda-mcp: {e}\n")
        return 2
    return serve(rfile, wfile, Path.cwd(), profile, sandbox, audit_path=audit_path_from_env(env))
