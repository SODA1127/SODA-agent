"""soda-mcp: real subprocess round trips over stdio."""
from __future__ import annotations

import os
import subprocess
import sys

import pytest

from core.protocols.mcp_server import negotiate_version
from core.protocols.settings import settings_from_env
from tests.protocols.wire import ROOT, SODA_MCP, LineClient, base_env, python_argv


def _client(tmp_path, **env) -> LineClient:
    env.setdefault("SODA_AUDIT_LOG", str(tmp_path / "audit.jsonl"))
    return LineClient(python_argv(SODA_MCP), tmp_path, base_env(**env))


def _init(c: LineClient) -> dict:
    r = c.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "test", "version": "0"}})
    c.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    return r


@pytest.fixture
def ws(tmp_path):
    (tmp_path / "hello.txt").write_text("hi there\nsecond\n", encoding="utf-8")
    return tmp_path


def test_handshake_list_and_read_file(ws):
    c = _client(ws)
    try:
        r = _init(c)["result"]
        assert r["protocolVersion"] == "2025-06-18"
        assert r["serverInfo"]["name"] == "soda-mcp"
        assert "tools" in r["capabilities"]

        tools = c.request("tools/list", {})["result"]["tools"]
        names = {t["name"] for t in tools}
        assert names == {"shell", "read_file", "str_replace", "rg", "tree", "todo"}
        for t in tools:
            assert t["inputSchema"]["type"] == "object"
            assert len(t["description"].encode()) <= 1024

        out = c.request("tools/call", {"name": "read_file", "arguments": {"path": "hello.txt"}})["result"]
        assert out["isError"] is False
        assert out["content"][0]["type"] == "text"
        assert "hi there" in out["content"][0]["text"]
    finally:
        assert c.close() == 0


def test_workspace_write_gate_denies_dangerous_and_ask(ws):
    c = _client(ws)
    try:
        _init(c)
        out = c.request("tools/call", {"name": "shell", "arguments": {"command": "rm -rf /"}})["result"]
        assert out["isError"] is True and "permission denied" in out["content"][0]["text"]
        # ASK in an unattended server is DENY
        out = c.request("tools/call", {"name": "shell", "arguments": {"command": "curl https://example.com"}})["result"]
        assert out["isError"] is True and "unattended" in out["content"][0]["text"]
        # an allowlisted command runs
        out = c.request("tools/call", {"name": "shell", "arguments": {"command": "ls"}})["result"]
        assert out["isError"] is False and "hello.txt" in out["content"][0]["text"]
        audit = (ws / "audit.jsonl").read_text()
        assert '"tool": "shell"' in audit
    finally:
        c.close()


def test_read_only_profile_lists_only_read_tools(ws):
    c = _client(ws, SODA_PROFILE="read-only")
    try:
        _init(c)
        names = {t["name"] for t in c.request("tools/list")["result"]["tools"]}
        assert names == {"read_file", "rg", "tree", "todo"}
        r = c.request("tools/call", {"name": "shell", "arguments": {"command": "ls"}})
        assert r["error"]["code"] == -32602
    finally:
        c.close()


def test_bad_params_and_unknown_method(ws):
    c = _client(ws)
    try:
        _init(c)
        assert c.request("server/discover", {})["error"]["code"] == -32601
        assert c.request("tools/call", {"name": "read_file", "arguments": "x"})["error"]["code"] == -32602
        assert c.request("ping")["result"] == {}
    finally:
        c.close()


def test_sandbox_off_needs_full(ws):
    proc = subprocess.run(python_argv(SODA_MCP), cwd=ws, env=base_env(SODA_SANDBOX="0"),
                          input=b"", capture_output=True, timeout=10)
    assert proc.returncode == 2
    assert b"SODA_SANDBOX=0" in proc.stderr
    assert proc.stdout == b""


def test_oversized_frame_exits(ws):
    c = _client(ws)
    try:
        _init(c)
        c.send_raw(b'{"jsonrpc":"2.0","id":9,"method":"ping","params":"' + b"x" * (4 * 1024 * 1024 + 10) + b'"}\n')
        assert c.proc.wait(timeout=10) == 1
    finally:
        c.close()


def test_stdout_only_carries_frames(ws):
    c = _client(ws, SODA_LOG_LEVEL="DEBUG")
    try:
        _init(c)
        c.request("tools/call", {"name": "tree", "arguments": {}})
        c.close()
        while c.recv(timeout=5) is not None:  # recv json-parses every line
            pass
        assert b"tools/call" in c.stderr or c.stderr  # logs went to stderr
    finally:
        c.close()


def test_negotiate_version():
    assert negotiate_version("2025-03-26") == "2025-03-26"
    assert negotiate_version("1999-01-01") == "2025-06-18"
    assert negotiate_version(None) == "2025-06-18"


def test_settings_from_env():
    assert settings_from_env({}) == ("workspace-write", True)
    assert settings_from_env({"SODA_PROFILE": "full", "SODA_SANDBOX": "0"}) == ("full", False)
    with pytest.raises(ValueError):
        settings_from_env({"SODA_PROFILE": "root"})
    with pytest.raises(ValueError):
        settings_from_env({"SODA_SANDBOX": "0"})


def test_bin_wrapper_is_executable():
    assert os.access(SODA_MCP, os.X_OK)
    first = SODA_MCP.read_text().splitlines()[0]
    assert first.startswith("#!") and "-I" in first


def test_cli_alias_runs_server(ws):
    c = LineClient([sys.executable, str(ROOT / "cli.py"), "mcp"], ws,
                   base_env(SODA_AUDIT_LOG=str(ws / "a.jsonl")))
    try:
        assert _init(c)["result"]["serverInfo"]["name"] == "soda-mcp"
    finally:
        assert c.close() == 0


def test_official_sdk_client_interop(ws):
    """The official ``mcp`` SDK client can list and call soda-mcp's tools."""
    pytest.importorskip("mcp")
    anyio = pytest.importorskip("anyio")
    from mcp import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    params = StdioServerParameters(command=sys.executable, args=["-I", str(SODA_MCP)], cwd=str(ws),
                                   env=base_env(SODA_AUDIT_LOG=str(ws / "a.jsonl")))

    async def main():
        with anyio.fail_after(15):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    out = await session.call_tool("read_file", {"path": "hello.txt"})
                    return [t.name for t in listed.tools], out

    names, out = anyio.run(main)
    assert "read_file" in names
    is_error = getattr(out, "is_error", None)  # mcp 2.x
    if is_error is None:
        is_error = out.isError  # mcp 1.x
    assert is_error is False
    assert "hi there" in out.content[0].text


def test_deep_nesting_answers_parse_error_and_stays_alive(ws):
    """Chosen behaviour: -32700 with id null, and the server keeps serving."""
    c = _client(ws)
    try:
        _init(c)
        c.send_raw(b"[" * 200_000 + b"\n")
        msg = c.recv(timeout=10)
        assert msg["error"]["code"] == -32700 and msg["id"] is None
        assert c.request("ping", {}, timeout=10)["result"] == {}
        assert c.close() == 0
    finally:
        c.close()
