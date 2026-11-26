"""McpToolset: spawn MCP servers, merge their tools, survive timeouts."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest

from core.agents.tool_loop import ToolLoopAgent
from core.llm.types import Completion, ToolCall
from core.protocols.mcp_client import MAX_SERVERS, MAX_TOOLS, McpToolset, RemoteTool
from core.tools.base import ToolContext
from core.tools.permission import PermissionGate
from core.tools.registry import FALLBACK_SCHEMA, default_registry
from tests.fakes import ScriptedProvider
from tests.protocols.wire import SODA_MCP

FAKE = str(Path(__file__).with_name("fake_mcp_server.py"))


def fake(name: str = "fake", *flags: str, env: dict | None = None) -> dict:
    return {"name": name, "command": sys.executable, "args": ["-I", FAKE, *flags], "env": env or {}}


def soda(tmp_path: Path) -> dict:
    return {"name": "soda", "command": sys.executable, "args": ["-I", str(SODA_MCP)],
            "env": {"SODA_AUDIT_LOG": str(tmp_path / "audit.jsonl")}}


def ctx(tmp_path: Path) -> ToolContext:
    return ToolContext(cwd=tmp_path.resolve())


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # a zombie child of ours still "exists"; reap check via waitpid is not ours to do
    return True


def wait_dead(pid: int, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not pid_alive(pid):
            return True
        time.sleep(0.05)
    return False


def test_roundtrip_with_soda_mcp(tmp_path: Path):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    with McpToolset([soda(tmp_path)]) as ts:
        ts.start(tmp_path)
        names = [t.name for t in ts.tools()]
        assert "soda__read_file" in names and "soda__shell" in names
        tool = next(t for t in ts.tools() if t.name == "soda__read_file")
        assert isinstance(tool, RemoteTool) and tool.read_only is False
        r = tool.run({"path": "a.txt"}, ctx(tmp_path))
        assert r.ok and "alpha" in r.text


def test_tool_loop_uses_remote_tool_through_gate(tmp_path: Path):
    (tmp_path / "a.txt").write_text("alpha\n", encoding="utf-8")
    with McpToolset([soda(tmp_path)]) as ts:
        ts.start(tmp_path)
        reg = default_registry()
        ts.register_into(reg)
        call = ToolCall("c1", "soda__read_file", {"path": "a.txt"})
        for profile, expect in (("full", "alpha"), ("workspace-write", "permission denied")):
            provider = ScriptedProvider([Completion("", [call], "tool_calls"), Completion("ok", [], "stop")])
            gate = PermissionGate(profile, overrides_path=None, audit_path=None)
            res = ToolLoopAgent(provider, reg, ctx(tmp_path), gate=gate).run("read", "sys")
            tool_msg = [m for m in res.transcript if m.role == "tool"][0]
            assert expect in tool_msg.text, profile
        # the provider sees the remote schema
        assert any(s["function"]["name"] == "soda__read_file" for s in provider.tools_seen[0])


def test_env_is_whitelist_plus_explicit(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SODA_TEST_SECRET", "hunter2")
    with McpToolset([fake("f", env={"FOO": "bar"})]) as ts:
        ts.start(tmp_path)
        r = ts.call("f", "env", {}, timeout=5)
        env = json.loads(r.text)
        assert env["FOO"] == "bar"
        assert "SODA_TEST_SECRET" not in env
        assert "PATH" in env
        assert set(env) <= {"PATH", "HOME", "TERM", "LANG", "LC_ALL", "TMPDIR", "FOO",
                            "__CF_USER_TEXT_ENCODING", "LC_CTYPE"}


def test_is_error_and_rpc_error(tmp_path: Path):
    with McpToolset([fake()]) as ts:
        ts.start(tmp_path)
        r = ts.call("fake", "fail", {}, timeout=5)
        assert not r.ok and "it failed" in r.text
        r = ts.call("fake", "nope", {}, timeout=5)
        assert not r.ok and "unknown tool nope" in r.text


def test_timeout_kills_group_and_restarts_lazily(tmp_path: Path):
    starts = tmp_path / "starts.txt"
    with McpToolset([fake("f", "--start-count", str(starts))], backoff_base_s=0.0) as ts:
        ts.start(tmp_path)
        child = int(ts.call("f", "spawn", {}, timeout=5).text)
        first_pid = int(starts.read_text().split()[0])
        r = ts.call("f", "sleep", {"seconds": 30}, timeout=0.3)
        assert not r.ok and "timed out" in r.text
        assert ts.is_dead("f")
        assert wait_dead(first_pid) and wait_dead(child)  # whole group killed
        r = ts.call("f", "echo", {"text": "back"}, timeout=5)
        assert r.ok and r.text == "back"
        assert len(starts.read_text().split()) == 2


def test_backoff_and_give_up(tmp_path: Path):
    with McpToolset([fake("f")], backoff_base_s=60.0) as ts:
        ts.start(tmp_path)
        ts.call("f", "exit", {}, timeout=5)  # server dies without answering
        assert ts.is_dead("f")
        r = ts.call("f", "echo", {"text": "x"}, timeout=5)
        assert not r.ok and "restart" in r.text  # still inside the backoff window
    with McpToolset([fake("f")], backoff_base_s=0.0, max_restarts=1) as ts:
        ts.start(tmp_path)
        ts.call("f", "exit", {}, timeout=5)
        assert ts.call("f", "echo", {"text": "1"}, timeout=5).ok  # restart 1
        ts.call("f", "exit", {}, timeout=5)
        r = ts.call("f", "echo", {"text": "2"}, timeout=5)
        assert not r.ok and "gave up" in r.text


def test_server_that_fails_to_start_has_no_tools(tmp_path: Path):
    with McpToolset([fake("bad", "--die-on-start"), fake("good")]) as ts:
        ts.start(tmp_path)
        names = {t.name for t in ts.tools()}
        assert "good__echo" in names
        assert not any(n.startswith("bad__") for n in names)


def test_caps_and_names(tmp_path: Path):
    with pytest.raises(ValueError):
        McpToolset([fake(f"s{i}") for i in range(MAX_SERVERS + 1)])
    with pytest.raises(ValueError):
        McpToolset([fake("a"), fake("a")])
    with pytest.raises(ValueError):
        McpToolset([{"name": "bad name", "command": "x"}])
    with McpToolset([fake("f", "--tools", "200", "--bad-names", "--big")]) as ts:
        ts.start(tmp_path)
        tools = ts.tools()
        assert len(tools) == MAX_TOOLS
        names = {t.name for t in tools}
        assert not any(" " in n or n.count("__") > 1 or len(n) > 64 for n in names)
    with McpToolset([fake("f", "--big")]) as ts:
        ts.start(tmp_path)
        big = next(t for t in ts.tools() if t.name == "f__big")
        assert len(big.description.encode()) <= 1024
        assert big.input_schema == FALLBACK_SCHEMA


def test_close_kills_grandchildren(tmp_path: Path):
    ts = McpToolset([fake("f")])
    ts.start(tmp_path)
    child = int(ts.call("f", "spawn", {}, timeout=5).text)
    assert pid_alive(child)
    ts.close()
    assert wait_dead(child)
    r = ts.call("f", "echo", {"text": "x"}, timeout=5)
    assert not r.ok and "closed" in r.text


def test_cancel_returns_quickly(tmp_path: Path):
    import threading

    with McpToolset([fake("f")]) as ts:
        ts.start(tmp_path)
        c = ToolContext(cwd=tmp_path.resolve(), cancel=threading.Event())
        threading.Timer(0.2, c.cancel.set).start()
        tool = next(t for t in ts.tools() if t.name == "f__sleep")
        t0 = time.monotonic()
        r = tool.run({"seconds": 30}, c)
        assert not r.ok and "cancelled" in r.text
        assert time.monotonic() - t0 < 3


# ── I3: neutral cwd, command resolved once ───────────────────────────────

def test_default_cwd_is_neutral(tmp_path: Path):
    with McpToolset([fake("f")]) as ts:
        ts.start()
        assert ts.call("f", "cwd", {}, timeout=5).text == "/"


def _launcher(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    p = d / "fakesrv"
    p.write_text(f'#!/bin/sh\nexec "{sys.executable}" -I "{FAKE}" "$@"\n')
    p.chmod(0o755)
    return p


def test_command_is_resolved_to_an_absolute_path_at_start(tmp_path: Path, monkeypatch):
    first = _launcher(tmp_path / "bin1")
    monkeypatch.setenv("PATH", f"{first.parent}:{os.environ['PATH']}")
    with McpToolset([{"name": "f", "command": "fakesrv"}], backoff_base_s=0.0) as ts:
        ts.start()
        assert ts.command_path("f") == str(first)
        # a later PATH change (or a planted binary) does not change what restarts
        second = _launcher(tmp_path / "bin0")
        monkeypatch.setenv("PATH", f"{second.parent}:{os.environ['PATH']}")
        ts.call("f", "exit", {}, timeout=5)
        assert ts.call("f", "echo", {"text": "again"}, timeout=5).text == "again"
        assert ts.command_path("f") == str(first)


def test_relative_command_and_relative_path_entries_are_refused(tmp_path: Path, monkeypatch):
    _launcher(tmp_path / "rel")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"rel:{os.environ['PATH']}")
    with McpToolset([{"name": "a", "command": "./rel/fakesrv"}, {"name": "b", "command": "fakesrv"}]) as ts:
        assert ts.start() == []
        assert ts.is_dead("a") and ts.is_dead("b")
