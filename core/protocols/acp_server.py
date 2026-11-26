"""soda-acp: SODA's tool loop as an Agent Client Protocol (ACP) agent on stdio
(port of block/buzz ``buzz-agent``'s ACP server; wire shapes match it).

Client → agent requests: ``initialize``, ``session/new {cwd, mcpServers}``,
``session/prompt {sessionId, prompt}``. Client → agent notification:
``session/cancel {sessionId}``. Agent → client: ``session/update``
notifications (``agent_message_chunk``, ``tool_call``, ``tool_call_update``)
and the ``session/request_permission`` request when the permission gate says
ASK. The prompt answer is ``{stopReason}``: ``end_turn``,
``max_turn_requests``, ``max_tokens`` or ``cancelled``; a loop error is a
JSON-RPC error.

Threads: one reader (:class:`~core.protocols.jsonrpc.Peer`), one writer (the
only stdout writer), one per running prompt. A session runs one prompt at a
time. A session is a plain :class:`~core.agents.tool_loop.ToolLoopAgent` in
the session's ``cwd`` (no worktree, no planner/judge), with the built-in
tools plus the session's MCP servers, the permission gate of ``SODA_PROFILE``
(default workspace-write) and the OS sandbox on (``SODA_SANDBOX=0`` only
with full). The conversation carries over between prompts of a session.

ASK → ``session/request_permission`` with ``allow_once`` / ``reject_once``.
No answer in ``SODA_ACP_PERMISSION_TIMEOUT`` seconds (default 120), a
cancel, an error or any other answer is a denial.

Everything sent is redacted (``redact_args``) and long strings are cut
(tool input/output 2000 chars, agent messages 100 000). Inbound frames over
4 MiB close the connection (exit 1). Logs go to stderr.

``SODA_ACP_ROOTS``: a colon-separated list of absolute directories. When set,
``session/new`` ``cwd`` must resolve inside one of them (``-32602``
otherwise). Unset (the default): any existing absolute directory. A runner
that launches soda-acp for an editor sets it to the projects it may touch.

Lifecycle: :meth:`AcpServer.run` cleans up in ``finally``: on EOF, a broken
connection, an exception, SIGINT (KeyboardInterrupt) or SIGTERM it cancels
every session, kills the MCP process groups and removes the session temp
dirs.

Provider: ``SODA_BACKEND`` / ``SODA_MODEL`` (``core.llm.provider_for``).
Tests: with ``SODA_TEST_MODE=1``, ``SODA_SCRIPTED_PROVIDER=<json file>`` loads
``tests.fakes.ScriptedProvider`` (see :func:`load_scripted_provider`).
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import signal
import tempfile
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

from core.agents.events import EVENT_TEXT_MAX_CHARS, AgentEvent, compact
from core.agents.tool_loop import LoopConfig, LoopResult, ToolLoopAgent
from core.llm.types import Completion, LLMProvider, Message, ToolCall
from core.protocols import SODA_VERSION
from core.protocols.jsonrpc import (
    DEFER,
    INTERNAL_ERROR,
    INVALID_PARAMS,
    INVALID_REQUEST,
    METHOD_NOT_FOUND,
    ConnectionClosed,
    Incoming,
    JsonRpcError,
    Peer,
    RequestCancelled,
    RequestTimeout,
)
from core.protocols.mcp_client import McpToolset
from core.protocols.settings import audit_path_from_env, settings_from_env, setup_stdio_server
from core.tools.base import ToolContext
from core.tools.permission import PermissionGate, redact_args, redact_secrets
from core.tools.registry import ToolRegistry, default_registry
from core.tools.sandbox import SandboxRoots

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = 1
PERMISSION_TIMEOUT_S = 120.0
MAX_PERMISSION_TIMEOUT_S = 3600.0
MAX_SESSIONS = 64
MAX_PROMPT_BYTES = 1024 * 1024
MESSAGE_MAX_CHARS = 100_000
SHUTDOWN_JOIN_S = 5.0
ALLOW_OPTION_ID = "allow_once"
PERMISSION_OPTIONS = [
    {"optionId": ALLOW_OPTION_ID, "name": "Allow", "kind": "allow_once"},
    {"optionId": "reject_once", "name": "Deny", "kind": "reject_once"},
]
STOP_REASONS = {
    "end_turn": "end_turn",
    "max_rounds": "max_turn_requests",
    "context_exhausted": "max_tokens",
    "cancelled": "cancelled",
}
TOOL_KINDS = {"read_file": "read", "tree": "read", "rg": "search", "str_replace": "edit",
              "shell": "execute", "todo": "think"}
TITLE_ARGS = {"shell": "command", "read_file": "path", "str_replace": "path", "rg": "pattern", "tree": "path"}
TITLE_MAX_CHARS = 120

SYSTEM_PROMPT = """You are SODA, a coding agent. You work in the directory {cwd}.
Use the tools to inspect and change files there; paths are relative to it.
Shell commands run with no network and can write only inside that directory.
Some tool calls need the user's approval; a denied call is not an error to retry.
When you are done, answer briefly with what you did."""


def tool_kind(name: str) -> str:
    return TOOL_KINDS.get(name, "other")


def tool_title(name: str, args: Any) -> str:
    key = TITLE_ARGS.get(name)
    if key and isinstance(args, dict) and isinstance(args.get(key), str):
        detail = redact_secrets(" ".join(args[key].split()))
        title = f"{name}: {detail}"
        return title if len(title) <= TITLE_MAX_CHARS else title[:TITLE_MAX_CHARS - 1] + "…"
    return name


def stop_reason(result: LoopResult) -> str | None:
    """ACP stopReason, or None when the loop ended with an error."""
    return STOP_REASONS.get(result.stop_reason)


def prompt_text(blocks: Any) -> str:
    """The text of ``session/prompt``'s content blocks (text and resource links)."""
    if not isinstance(blocks, list) or not blocks:
        raise JsonRpcError(INVALID_PARAMS, "prompt must be a non-empty list of content blocks")
    parts: list[str] = []
    for b in blocks:
        if not isinstance(b, dict):
            raise JsonRpcError(INVALID_PARAMS, "content blocks must be objects")
        kind = b.get("type")
        if kind == "text" and isinstance(b.get("text"), str):
            parts.append(b["text"])
        elif kind == "resource_link" and isinstance(b.get("uri"), str):
            parts.append(f"[resource: {b['uri']}]")
        else:
            raise JsonRpcError(INVALID_PARAMS, f"unsupported content block type: {kind!r}")
    text = "\n".join(parts)
    if len(text.encode("utf-8")) > MAX_PROMPT_BYTES:
        raise JsonRpcError(INVALID_PARAMS, f"prompt too large (max {MAX_PROMPT_BYTES} bytes)")
    return text


def mcp_specs(raw: Any) -> list[dict]:
    """ACP ``mcpServers`` (stdio only, env as ``[{name, value}]``) → McpToolset specs."""
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise JsonRpcError(INVALID_PARAMS, "mcpServers must be a list")
    out = []
    for s in raw:
        if not isinstance(s, dict):
            raise JsonRpcError(INVALID_PARAMS, "mcpServers entries must be objects")
        if s.get("type") in ("http", "sse") or "url" in s:
            raise JsonRpcError(INVALID_PARAMS, "only stdio MCP servers are supported")
        env = s.get("env") or []
        if isinstance(env, list):
            env = {str(e.get("name")): str(e.get("value", "")) for e in env
                   if isinstance(e, dict) and e.get("name")}
        out.append({"name": s.get("name"), "command": s.get("command"), "args": s.get("args") or [],
                    "env": env})
    return out


@dataclass
class Session:
    id: str
    cwd: Path
    provider: LLMProvider
    registry: ToolRegistry
    ctx: ToolContext
    tmp_dir: Path
    mcp: McpToolset | None = None
    gate: PermissionGate | None = None
    history: list[Message] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event)
    running: bool = False
    thread: threading.Thread | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class AcpServer:
    def __init__(
        self,
        rfile: BinaryIO,
        wfile: BinaryIO,
        provider_factory: Callable[[], LLMProvider],
        *,
        profile: str = "workspace-write",
        sandbox: bool = True,
        permission_timeout_s: float = PERMISSION_TIMEOUT_S,
        audit_path: Path | None = None,
        loop_config: LoopConfig | None = None,
        roots: tuple[Path, ...] | None = None,
    ) -> None:
        self.provider_factory = provider_factory
        self.profile = profile
        self.sandbox = sandbox
        self.permission_timeout_s = permission_timeout_s
        self.audit_path = audit_path
        self.loop_config = loop_config or LoopConfig()
        # SODA_ACP_ROOTS, resolved once; None = any absolute directory
        self.roots = None if roots is None else tuple(Path(os.path.realpath(r)) for r in roots)
        self.sessions: dict[str, Session] = {}
        self._lock = threading.Lock()
        self.peer = Peer(rfile, wfile, on_request=self.handle, on_notification=self.on_notification,
                         name="soda-acp")

    # ── lifecycle ────────────────────────────────────────────────────────

    def run(self) -> int:
        """Serve until EOF. Returns 0 at EOF, 1 when the connection broke.
        Sessions, MCP servers and temp dirs are cleaned up in ``finally``,
        also on an exception or KeyboardInterrupt (which then propagates)."""
        reason = "error"
        try:
            self.peer.start()
            self.peer.wait_closed()
            reason = self.peer.close_reason
        finally:
            try:
                self.shutdown()
            finally:
                self.peer.close("shutdown")  # no-op after EOF; stops the writer otherwise
                self.peer.join_writer(SHUTDOWN_JOIN_S)
        return 0 if reason == "eof" else 1

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self.sessions.values())
            self.sessions.clear()
        for s in sessions:
            s.cancel.set()
        for s in sessions:
            try:
                if s.thread is not None:
                    s.thread.join(SHUTDOWN_JOIN_S)
                if s.mcp is not None:
                    s.mcp.close()
            except Exception:  # noqa: BLE001 — clean up the other sessions too
                logger.exception("[%s] shutdown failed", s.id)
            finally:
                shutil.rmtree(s.tmp_dir, ignore_errors=True)

    # ── inbound ──────────────────────────────────────────────────────────

    def handle(self, req: Incoming) -> Any:
        params = req.params if isinstance(req.params, dict) else {}
        if req.method == "initialize":
            return {
                "protocolVersion": PROTOCOL_VERSION,
                "agentCapabilities": {
                    "loadSession": False,
                    "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False},
                    "mcpCapabilities": {"http": False, "sse": False},
                },
                "authMethods": [],
                "agentInfo": {"name": "soda-agent", "version": SODA_VERSION},
            }
        if req.method == "session/new":
            return self._new_session(params)
        if req.method == "session/prompt":
            return self._prompt(req.id, params)
        raise JsonRpcError(METHOD_NOT_FOUND, f"method not found: {req.method}")

    def on_notification(self, method: str, params: Any) -> None:
        if method != "session/cancel":
            logger.debug("ignoring notification %s", method)
            return
        sid = params.get("sessionId") if isinstance(params, dict) else None
        session = self.sessions.get(sid) if isinstance(sid, str) else None
        if session is not None:
            logger.info("[%s] cancel", sid)
            session.cancel.set()

    def _new_session(self, params: dict) -> dict:
        cwd_raw = params.get("cwd")
        if not isinstance(cwd_raw, str) or not os.path.isabs(cwd_raw):
            raise JsonRpcError(INVALID_PARAMS, "cwd must be an absolute path")
        cwd = Path(cwd_raw)
        if not cwd.is_dir():
            raise JsonRpcError(INVALID_PARAMS, f"cwd is not an existing directory: {cwd_raw}")
        if self.roots is not None:
            real = cwd.resolve()
            if not any(real == r or real.is_relative_to(r) for r in self.roots):
                raise JsonRpcError(INVALID_PARAMS, f"cwd is outside SODA_ACP_ROOTS: {cwd_raw}")
        specs = mcp_specs(params.get("mcpServers"))
        with self._lock:
            if len(self.sessions) >= MAX_SESSIONS:
                raise JsonRpcError(INVALID_REQUEST, f"too many sessions (max {MAX_SESSIONS})")
        try:
            provider = self.provider_factory()
        except Exception as e:  # noqa: BLE001 — bad backend config is the client's to see
            raise JsonRpcError(INTERNAL_ERROR, redact_secrets(f"could not create the LLM provider: {e}")) from e

        registry = default_registry()
        if self.profile == "read-only":
            registry = registry.subset([n for n in registry.names() if registry.get(n).read_only])
        mcp: McpToolset | None = None
        if specs and self.profile != "read-only":
            try:
                mcp = McpToolset(specs)
            except ValueError as e:
                raise JsonRpcError(INVALID_PARAMS, str(e)) from e
            mcp.start()  # neutral cwd: servers run unsandboxed, never in the workspace
            mcp.register_into(registry)

        sid = f"ses_{secrets.token_hex(8)}"
        tmp_dir = Path(tempfile.mkdtemp(prefix="soda-acp-")).resolve()
        # resolved once for the session: a command that swaps a root for a
        # link cannot redirect later commands (core/tools/sandbox.py)
        roots = SandboxRoots.resolve(cwd.resolve(), (tmp_dir,)) if self.sandbox else None
        session = Session(sid, cwd.resolve(), provider, registry,
                          ToolContext(cwd=cwd.resolve(), sandbox=self.sandbox, tmp_dir=tmp_dir,
                                      sandbox_roots=roots),
                          tmp_dir, mcp)
        session.gate = PermissionGate(self.profile, interactive=True, audit_path=self.audit_path,
                                      asker=lambda call, reason, s=session: self._ask(s, call, reason))
        with self._lock:
            self.sessions[sid] = session
        logger.info("[%s] new session in %s (%d tools)", sid, session.cwd, len(registry))
        return {"sessionId": sid}

    def _prompt(self, req_id: Any, params: dict) -> Any:
        sid = params.get("sessionId")
        session = self.sessions.get(sid) if isinstance(sid, str) else None
        if session is None:
            raise JsonRpcError(INVALID_PARAMS, f"unknown session: {sid!r}")
        text = prompt_text(params.get("prompt"))
        with session.lock:
            if session.running:
                raise JsonRpcError(INVALID_REQUEST, "a prompt is already running in this session")
            session.running = True
            session.cancel = threading.Event()
            session.ctx.cancel = session.cancel
        session.thread = threading.Thread(target=self._run_prompt, args=(session, req_id, text),
                                          name=f"prompt-{sid}", daemon=True)
        session.thread.start()
        return DEFER

    # ── prompt turn ──────────────────────────────────────────────────────

    def _run_prompt(self, session: Session, req_id: Any, text: str) -> None:
        answer: dict | JsonRpcError | None = None
        try:
            agent = ToolLoopAgent(session.provider, session.registry, session.ctx, gate=session.gate,
                                  config=self.loop_config, cancel=session.cancel,
                                  on_event=lambda ev: self._on_event(session, ev), name=f"acp:{session.id}")
            result = agent.run(text, SYSTEM_PROMPT.format(cwd=session.cwd), history=session.history)
            session.history = [m for m in result.transcript if m.role != "system"]
            reason = stop_reason(result)
            if reason is None:
                answer = JsonRpcError(INTERNAL_ERROR,
                                      redact_secrets(f"agent error: {result.error or result.stop_reason}"))
            else:
                answer = {"stopReason": reason}
        except Exception as e:  # noqa: BLE001 — the client must always get an answer
            logger.exception("[%s] prompt failed", session.id)
            answer = JsonRpcError(INTERNAL_ERROR, redact_secrets(f"agent error: {e}"))
        finally:
            # free the session first: a client may send the next prompt as
            # soon as it reads the answer
            with session.lock:
                session.running = False
            if isinstance(answer, JsonRpcError):
                self.peer.respond_error(req_id, answer)
            elif answer is not None:
                self.peer.respond(req_id, answer)

    def _update(self, session: Session, update: dict) -> None:
        self.peer.notify("session/update", {"sessionId": session.id, "update": redact_args(update)})

    def _on_event(self, session: Session, ev: AgentEvent) -> None:
        d = ev.data
        if ev.kind == "message":
            text = d.get("text") or ""
            if text:
                self._update(session, {"sessionUpdate": "agent_message_chunk",
                                       "content": {"type": "text",
                                                   "text": compact(redact_secrets(text), MESSAGE_MAX_CHARS)}})
        elif ev.kind == "tool_call":
            name = str(d.get("name", ""))
            self._update(session, {"sessionUpdate": "tool_call", "toolCallId": d.get("id"),
                                   "title": tool_title(name, d.get("args")), "kind": tool_kind(name),
                                   "status": "pending", "rawInput": compact(redact_args(d.get("args")))})
        elif ev.kind == "tool_update":
            self._update(session, {
                "sessionUpdate": "tool_call_update", "toolCallId": d.get("id"),
                "status": "completed" if d.get("ok") else "failed",
                "content": [{"type": "content",
                             "content": {"type": "text",
                                         "text": compact(redact_secrets(str(d.get("text", ""))))}}],
            })
        else:
            logger.debug("[%s] %s %s", session.id, ev.kind, d)

    def _ask(self, session: Session, call: ToolCall, reason: str) -> bool:
        """The gate's asker: ``session/request_permission``. Fails closed."""
        if session.cancel.is_set():
            return False
        params = {
            "sessionId": session.id,
            "toolCall": {"toolCallId": call.id, "title": tool_title(call.name, call.args),
                         "kind": tool_kind(call.name), "status": "pending",
                         "rawInput": compact(redact_args(call.args), EVENT_TEXT_MAX_CHARS)},
            "options": PERMISSION_OPTIONS,
        }
        try:
            res = self.peer.request("session/request_permission", params,
                                    timeout=self.permission_timeout_s, cancel=session.cancel)
        except RequestCancelled:
            logger.info("[%s] permission for %s: cancelled", session.id, call.name)
            return False
        except RequestTimeout:
            logger.warning("[%s] permission for %s: no answer in %gs, denied",
                           session.id, call.name, self.permission_timeout_s)
            return False
        except (ConnectionClosed, JsonRpcError) as e:
            logger.warning("[%s] permission for %s failed (%s), denied", session.id, call.name, e)
            return False
        outcome = res.get("outcome") if isinstance(res, dict) else None
        return (isinstance(outcome, dict) and outcome.get("outcome") == "selected"
                and outcome.get("optionId") == ALLOW_OPTION_ID)


# ── providers ────────────────────────────────────────────────────────────

def load_scripted_provider(path: str | os.PathLike[str]) -> LLMProvider:
    """``tests.fakes.ScriptedProvider`` from a JSON list of completions:
    ``{"text", "tool_calls": [{"id", "name", "args"}], "finish", "delay"}``.
    ``delay`` (seconds) sleeps before that completion is returned."""
    from tests.fakes import ScriptedProvider  # test hook only

    items = json.loads(Path(path).read_text(encoding="utf-8"))
    completions = [Completion(str(i.get("text", "")),
                              [ToolCall(str(c["id"]), str(c["name"]), dict(c.get("args") or {}))
                               for c in i.get("tool_calls") or []],
                              str(i.get("finish") or ("tool_calls" if i.get("tool_calls") else "stop")))
                   for i in items]
    delays = [float(i.get("delay", 0)) for i in items]
    provider = ScriptedProvider(completions)
    real = provider.complete

    def complete(messages: list[Message], tools: list[dict], max_output_tokens: int = 4096) -> Completion:
        if delays:
            time.sleep(delays.pop(0))
        return real(messages, tools, max_output_tokens)

    provider.complete = complete  # type: ignore[method-assign]
    return provider


def provider_factory_from_env(env: Mapping[str, str]) -> Callable[[], LLMProvider]:
    if env.get("SODA_TEST_MODE") == "1" and env.get("SODA_SCRIPTED_PROVIDER"):
        path = env["SODA_SCRIPTED_PROVIDER"]
        return lambda: load_scripted_provider(path)
    from core.llm import DEFAULT_MODELS, provider_for

    backend = env.get("SODA_BACKEND") or "lm_studio"
    if backend not in DEFAULT_MODELS:
        raise ValueError(f"SODA_BACKEND={backend!r} is not one of {', '.join(DEFAULT_MODELS)}")
    model = env.get("SODA_MODEL") or None
    return lambda: provider_for(backend, model)


def permission_timeout_from_env(env: Mapping[str, str]) -> float:
    raw = env.get("SODA_ACP_PERMISSION_TIMEOUT")
    if not raw:
        return PERMISSION_TIMEOUT_S
    value = float(raw)
    if not 0 < value <= MAX_PERMISSION_TIMEOUT_S:
        raise ValueError(f"SODA_ACP_PERMISSION_TIMEOUT must be in (0, {MAX_PERMISSION_TIMEOUT_S:g}]")
    return value


def acp_roots_from_env(env: Mapping[str, str]) -> tuple[Path, ...] | None:
    """``SODA_ACP_ROOTS`` (colon-separated absolute dirs), or None when unset."""
    raw = env.get("SODA_ACP_ROOTS")
    if not raw:
        return None
    roots = []
    for part in raw.split(":"):
        if not part:
            continue
        if not os.path.isabs(part):
            raise ValueError(f"SODA_ACP_ROOTS entry {part!r} is not an absolute path")
        roots.append(Path(os.path.normpath(part)))
    if not roots:
        raise ValueError("SODA_ACP_ROOTS is set but lists no directory")
    return tuple(roots)


def _raise_interrupt(signum: int, frame: Any) -> None:
    raise KeyboardInterrupt(f"signal {signum}")


def main(env: Mapping[str, str] | None = None) -> int:
    import sys

    env = os.environ if env is None else env
    rfile, wfile = setup_stdio_server(env)
    try:
        profile, sandbox = settings_from_env(env)
        factory = provider_factory_from_env(env)
        timeout = permission_timeout_from_env(env)
        roots = acp_roots_from_env(env)
    except ValueError as e:
        sys.stderr.write(f"soda-acp: {e}\n")
        return 2
    logger.info("soda-acp: profile=%s sandbox=%s", profile, sandbox)
    server = AcpServer(rfile, wfile, factory, profile=profile, sandbox=sandbox,
                       permission_timeout_s=timeout, audit_path=audit_path_from_env(env), roots=roots)
    signal.signal(signal.SIGTERM, _raise_interrupt)  # clean up like Ctrl-C
    try:
        return server.run()
    except KeyboardInterrupt:
        logger.info("soda-acp: interrupted; sessions cleaned up")
        return 130
