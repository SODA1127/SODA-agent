"""soda-acp: real subprocess round trips over stdio, plus small unit checks."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from core.agents.tool_loop import LoopResult
from core.protocols.acp_server import mcp_specs, prompt_text, stop_reason, tool_kind, tool_title
from core.protocols.jsonrpc import JsonRpcError
from tests.protocols.wire import ROOT, SODA_ACP, SODA_MCP, LineClient, base_env, python_argv


def script(tmp_path: Path, items: list[dict], name: str = "script.json") -> Path:
    p = tmp_path / name
    p.write_text(json.dumps(items), encoding="utf-8")
    return p


def call(cid: str, name: str, **args) -> dict:
    return {"tool_calls": [{"id": cid, "name": name, "args": args}]}


def start(tmp_path: Path, items: list[dict], **env) -> LineClient:
    env.setdefault("SODA_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    c = LineClient(python_argv(SODA_ACP), tmp_path,
                   base_env(SODA_TEST_MODE="1", SODA_SCRIPTED_PROVIDER=str(script(tmp_path, items)), **env))
    return c


def handshake(c: LineClient, cwd: Path, **params) -> str:
    r = c.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})["result"]
    assert r["protocolVersion"] == 1
    r = c.request("session/new", {"cwd": str(cwd), "mcpServers": [], **params})
    return r["result"]["sessionId"]


def prompt(c: LineClient, sid: str, text: str, on_request=None) -> tuple[list[dict], dict]:
    """Send a prompt; collect session/update payloads until its answer.
    ``on_request(msg)`` handles agent→client requests (permission)."""
    c._next_id += 1
    rid = c._next_id
    c.send({"jsonrpc": "2.0", "id": rid, "method": "session/prompt",
            "params": {"sessionId": sid, "prompt": [{"type": "text", "text": text}]}})
    updates: list[dict] = []
    while True:
        msg = c.recv()
        assert msg is not None, c.stderr.decode(errors="replace")
        if msg.get("method") == "session/update":
            assert msg["params"]["sessionId"] == sid
            updates.append(msg["params"]["update"])
        elif msg.get("method") == "session/request_permission":
            assert on_request is not None, "unexpected permission request"
            on_request(msg)
        elif msg.get("id") == rid:
            return updates, msg


def kinds(updates: list[dict]) -> list[str]:
    return [u["sessionUpdate"] for u in updates]


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    w = tmp_path / "ws"
    w.mkdir()
    (w / "notes.txt").write_text("hello from notes\n", encoding="utf-8")
    return w


def test_handshake_and_session_new_validation(tmp_path: Path, ws: Path):
    c = start(tmp_path, [])
    try:
        r = c.request("initialize", {"protocolVersion": 1, "clientCapabilities": {}})["result"]
        assert r["agentCapabilities"] == {
            "loadSession": False,
            "promptCapabilities": {"image": False, "audio": False, "embeddedContext": False},
            "mcpCapabilities": {"http": False, "sse": False},
        }
        assert r["agentInfo"]["name"] == "soda-agent"
        for bad in ("relative/dir", str(tmp_path / "missing"), str(ws / "notes.txt")):
            assert c.request("session/new", {"cwd": bad, "mcpServers": []})["error"]["code"] == -32602
        assert c.request("session/new", {"cwd": str(ws), "mcpServers": [{"name": "x", "url": "http://h"}]}
                         )["error"]["code"] == -32602
        sid = c.request("session/new", {"cwd": str(ws), "mcpServers": []})["result"]["sessionId"]
        assert sid.startswith("ses_")
        assert c.request("session/load", {"sessionId": sid})["error"]["code"] == -32601
        r = c.request("session/prompt", {"sessionId": "ses_nope", "prompt": [{"type": "text", "text": "x"}]})
        assert r["error"]["code"] == -32602
    finally:
        assert c.close() == 0


def test_prompt_read_file_order_and_end_turn(tmp_path: Path, ws: Path):
    c = start(tmp_path, [call("c1", "read_file", path="notes.txt"),
                         {"text": "The file says hello. token=abc123secretvalue"}])
    try:
        sid = handshake(c, ws)
        updates, answer = prompt(c, sid, "read notes")
        assert answer["result"] == {"stopReason": "end_turn"}
        assert kinds(updates) == ["tool_call", "tool_call_update", "agent_message_chunk"]
        tc, tu, msg = updates
        assert tc["toolCallId"] == "c1" and tc["status"] == "pending"
        assert tc["kind"] == "read" and tc["title"] == "read_file: notes.txt"
        assert tc["rawInput"] == {"path": "notes.txt"}
        assert tu["toolCallId"] == "c1" and tu["status"] == "completed"
        assert "hello from notes" in tu["content"][0]["content"]["text"]
        assert tu["content"][0]["type"] == "content"
        assert msg["content"]["type"] == "text"
        assert "abc123secretvalue" not in msg["content"]["text"] and "redacted" in msg["content"]["text"]
    finally:
        c.close()


def _python_call(cid: str) -> dict:
    # an interpreter is ASK in workspace-write
    return call(cid, "shell", command="python3 -c 'print(6*7)'")


def _answer(c: LineClient, option: str):
    def on_request(msg):
        p = msg["params"]
        assert p["toolCall"]["toolCallId"] == "p1"
        assert p["toolCall"]["rawInput"]["command"].startswith("python3")
        assert [o["optionId"] for o in p["options"]] == ["allow_once", "reject_once"]
        c.send({"jsonrpc": "2.0", "id": msg["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": option}}})
    return on_request


def test_permission_allow(tmp_path: Path, ws: Path):
    c = start(tmp_path, [_python_call("p1"), {"text": "done"}])
    try:
        sid = handshake(c, ws)
        updates, answer = prompt(c, sid, "run it", on_request=_answer(c, "allow_once"))
        assert answer["result"]["stopReason"] == "end_turn"
        tu = [u for u in updates if u["sessionUpdate"] == "tool_call_update"][0]
        assert tu["status"] == "completed" and "42" in tu["content"][0]["content"]["text"]
    finally:
        c.close()


def test_permission_deny(tmp_path: Path, ws: Path):
    c = start(tmp_path, [_python_call("p1"), {"text": "ok, not run"}])
    try:
        sid = handshake(c, ws)
        updates, answer = prompt(c, sid, "run it", on_request=_answer(c, "reject_once"))
        assert answer["result"]["stopReason"] == "end_turn"
        tu = [u for u in updates if u["sessionUpdate"] == "tool_call_update"][0]
        assert tu["status"] == "failed" and "permission denied" in tu["content"][0]["content"]["text"]
    finally:
        c.close()


def test_permission_timeout_denies_and_late_answer_is_ignored(tmp_path: Path, ws: Path):
    c = start(tmp_path, [_python_call("p1"), {"text": "gave up"}], SODA_ACP_PERMISSION_TIMEOUT="0.3")
    try:
        sid = handshake(c, ws)
        held = []
        updates, answer = prompt(c, sid, "run it", on_request=held.append)
        assert answer["result"]["stopReason"] == "end_turn"
        tu = [u for u in updates if u["sessionUpdate"] == "tool_call_update"][0]
        assert tu["status"] == "failed"
        # a late answer and an unknown id are dropped; the server still works
        c.send({"jsonrpc": "2.0", "id": held[0]["id"],
                "result": {"outcome": {"outcome": "selected", "optionId": "allow_once"}}})
        c.send({"jsonrpc": "2.0", "id": "nobody", "result": {}})
        assert c.request("initialize", {"protocolVersion": 1})["result"]["protocolVersion"] == 1
    finally:
        c.close()


def test_cancel_during_permission_wait(tmp_path: Path, ws: Path):
    c = start(tmp_path, [_python_call("p1"), {"text": "unused"}])
    try:
        sid = handshake(c, ws)

        def on_request(msg):
            c.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})

        updates, answer = prompt(c, sid, "run it", on_request=on_request)
        assert answer["result"] == {"stopReason": "cancelled"}
        assert kinds(updates)[:2] == ["tool_call", "tool_call_update"]
    finally:
        c.close()


def test_cancel_during_llm_call_and_one_prompt_per_session(tmp_path: Path, ws: Path):
    c = start(tmp_path, [{"text": "slow answer", "delay": 0.8}, {"text": "second turn"}])
    try:
        sid = handshake(c, ws)
        c.send({"jsonrpc": "2.0", "id": 1, "method": "session/prompt",
                "params": {"sessionId": sid, "prompt": [{"type": "text", "text": "first"}]}})
        busy = c.request("session/prompt", {"sessionId": sid, "prompt": [{"type": "text", "text": "again"}]})
        assert busy["error"]["code"] == -32600
        c.send({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})
        while True:
            msg = c.recv()
            assert msg is not None
            if msg.get("id") == 1:
                assert msg["result"] == {"stopReason": "cancelled"}
                break
        # the session takes the next prompt
        updates, answer = prompt(c, sid, "next")
        assert answer["result"] == {"stopReason": "end_turn"}
        assert updates[-1]["content"]["text"] == "second turn"
    finally:
        c.close()


def test_session_mcp_servers_are_merged(tmp_path: Path, ws: Path):
    from tests.protocols.test_mcp_client import FAKE

    c = start(tmp_path, [call("m1", "f__echo", text="hello via mcp"), call("m2", "f__cwd"), {"text": "ok"}],
              SODA_PROFILE="full")
    try:
        sid = handshake(c, ws, mcpServers=[{"name": "f", "command": sys.executable, "args": ["-I", FAKE]}])
        updates, answer = prompt(c, sid, "use mcp")
        assert answer["result"]["stopReason"] == "end_turn"
        echo, cwd = [u for u in updates if u["sessionUpdate"] == "tool_call_update"]
        assert echo["status"] == "completed" and "hello via mcp" in echo["content"][0]["content"]["text"]
        # MCP servers run unsandboxed, so never in the session directory
        assert cwd["content"][0]["content"]["text"] == "/"
    finally:
        assert c.close() == 0


def test_oversized_frame_closes_connection(tmp_path: Path, ws: Path):
    c = start(tmp_path, [])
    try:
        handshake(c, ws)
        c.send_raw(b'{"jsonrpc":"2.0","id":5,"method":"initialize","params":"'
                   + b"x" * (4 * 1024 * 1024 + 1) + b'"}\n')
        assert c.proc.wait(timeout=10) == 1
    finally:
        c.close()


def test_bad_settings_exit_2(tmp_path: Path):
    import subprocess

    for env in ({"SODA_SANDBOX": "0"}, {"SODA_BACKEND": "nope"}, {"SODA_ACP_PERMISSION_TIMEOUT": "-1"}):
        p = subprocess.run(python_argv(SODA_ACP), cwd=tmp_path, env=base_env(**env), input=b"",
                           capture_output=True, timeout=10)
        assert p.returncode == 2 and p.stdout == b"", env


def test_scripted_provider_needs_test_mode(tmp_path: Path, ws: Path):
    """Without SODA_TEST_MODE=1 the script file is ignored (real backend config is used)."""
    from core.protocols.acp_server import provider_factory_from_env

    f = provider_factory_from_env({"SODA_SCRIPTED_PROVIDER": str(script(tmp_path, [])), "SODA_BACKEND": "lm_studio"})
    assert type(f()).__name__ == "OpenAICompatProvider"


def test_cli_alias(tmp_path: Path, ws: Path):
    c = LineClient([sys.executable, str(ROOT / "cli.py"), "acp"], tmp_path,
                   base_env(SODA_AUDIT_LOG=str(tmp_path / "a.jsonl")))
    try:
        assert c.request("initialize", {"protocolVersion": 1})["result"]["protocolVersion"] == 1
    finally:
        assert c.close() == 0
    assert os.access(SODA_ACP, os.X_OK)


# ── unit ─────────────────────────────────────────────────────────────────

def test_helpers():
    assert tool_kind("shell") == "execute" and tool_kind("x__y") == "other"
    assert tool_title("shell", {"command": "ls   -la\nfoo"}) == "shell: ls -la foo"
    assert len(tool_title("shell", {"command": "x" * 500})) == 120
    assert tool_title("todo", {"action": "add"}) == "todo"
    assert prompt_text([{"type": "text", "text": "a"}, {"type": "resource_link", "uri": "file:///x"}]) \
        == "a\n[resource: file:///x]"
    with pytest.raises(JsonRpcError):
        prompt_text([{"type": "image", "data": "..."}])
    with pytest.raises(JsonRpcError):
        prompt_text([])
    assert mcp_specs([{"name": "a", "command": "c", "args": ["1"], "env": [{"name": "K", "value": "v"}]}]) \
        == [{"name": "a", "command": "c", "args": ["1"], "env": {"K": "v"}}]
    mk = lambda s: LoopResult(s, "", 0, [], [])  # noqa: E731
    assert [stop_reason(mk(s)) for s in ("end_turn", "max_rounds", "cancelled", "context_exhausted", "error")] \
        == ["end_turn", "max_turn_requests", "cancelled", "max_tokens", None]


def test_session_sandbox_roots_are_resolved_once(tmp_path: Path, ws: Path):
    import io

    from core.protocols.acp_server import AcpServer
    from core.protocols.mcp_server import McpToolServer
    from core.tools.sandbox import SandboxRoots
    from tests.fakes import ScriptedProvider

    srv = AcpServer(io.BytesIO(), io.BytesIO(), lambda: ScriptedProvider([]), sandbox=True)
    try:
        sid = srv._new_session({"cwd": str(ws), "mcpServers": []})["sessionId"]
        s = srv.sessions[sid]
        assert isinstance(s.ctx.sandbox_roots, SandboxRoots)
        assert s.ctx.sandbox_roots.paths == (str(ws.resolve()), str(s.tmp_dir))
    finally:
        srv.shutdown()
    tmp = tmp_path / "t"
    tmp.mkdir()
    m = McpToolServer(ws, "workspace-write", True, audit_path=tmp_path / "a.jsonl", tmp_dir=tmp)
    assert m.ctx.sandbox_roots.paths == (str(ws.resolve()), str(tmp.resolve()))
