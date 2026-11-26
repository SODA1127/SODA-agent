"""End-to-end runner loop against a local WebSocket server (needs `websockets`; skipped without it)."""

import asyncio
import json
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve  # noqa: E402
from websockets.datastructures import Headers  # noqa: E402
from websockets.http11 import Response  # noqa: E402

from sodarun import client as client_mod  # noqa: E402
from sodarun.client import Runner  # noqa: E402
from sodarun.config import RunnerConfig  # noqa: E402
from sodarun.sessions import join_titles  # noqa: E402

SID = "11111111-aaaa-4bbb-8ccc-000000000001"
TOKEN = "k" * 40
TS = "2026-11-26T09:00:00.000Z"


def line(role, text):
    return json.dumps({"type": role, "timestamp": TS, "message": {"role": role, "content": text if role == "user" else [
        {"type": "text", "text": text}]}}) + "\n"


# Stamped now: a running task older than 6 h is left out of snapshots.
BG_AGENT = json.dumps({"type": "assistant", "timestamp": datetime.now(timezone.utc).isoformat(), "message": {"role": "assistant", "content": [
    {"type": "tool_use", "id": "toolu_bg1", "name": "Agent",
     "input": {"description": "Write tests", "prompt": "p", "run_in_background": True}}]}}) + "\n"


async def recv(ws):
    """Next frame, skipping the periodic projects scan (it races with everything else)."""
    while True:
        msg = json.loads(await asyncio.wait_for(ws.recv(), 5))
        if msg["type"] not in ("projects", "workspaces"):
            return msg


def test_hello_sessions_subscribe_tail_unsubscribe(tmp_path, monkeypatch):
    projects = tmp_path / "projects" / "-Users-me"
    projects.mkdir(parents=True)
    transcript = projects / f"{SID}.jsonl"
    transcript.write_text(line("user", "hi") + line("assistant", "hello") + '{"type":"system"}\n')

    items = [{"id": SID, "agent": "claude", "cwd": "/Users/me/x", "updated": TS, "pidExists": True}]

    async def fake_list(_cmux, timeout=10.0):
        return items

    async def no_workspaces(_cmux, timeout=10.0):
        return {}

    monkeypatch.setattr(client_mod, "resolve_cmux", lambda: "cmux")
    monkeypatch.setattr(client_mod, "list_sessions", fake_list)
    monkeypatch.setattr(client_mod, "list_workspaces", no_workspaces)
    sock_dir = Path(tempfile.mkdtemp(prefix="sr", dir="/tmp"))
    monkeypatch.setattr(client_mod, "TAIL_POLL_SECONDS", 0.05)
    monkeypatch.setenv("HOME", str(tmp_path))  # the catalog scans ~/.claude

    async def scenario():
        got: dict = {}
        done = asyncio.Event()

        def check_auth(conn, request):
            if request.headers.get("Authorization") != f"Bearer {TOKEN}":
                return Response(401, "Unauthorized", Headers(), b"")
            return None

        async def handler(ws):
            got["hello"] = await recv(ws)
            got["sessions"] = await recv(ws)
            await ws.send(json.dumps({"type": "subscribe", "sessionId": SID}))
            got["catalog"] = await recv(ws)
            got["backlog"] = await recv(ws)
            with open(transcript, "a") as f:
                f.write(line("assistant", "live") + BG_AGENT)
            got["live"] = await recv(ws)
            await ws.send(json.dumps({"type": "subscribe", "sessionId": "99999999-aaaa-4bbb-8ccc-000000000009"}))
            got["unknown"] = await recv(ws)
            await ws.send(json.dumps({"type": "unsubscribe", "sessionId": SID}))
            await asyncio.sleep(0.2)
            done.set()

        async with serve(handler, "127.0.0.1", 0, process_request=check_auth) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = RunnerConfig(f"ws://127.0.0.1:{port}/runner/connect", TOKEN, roots=(str(tmp_path / "roots"),),
                               socket=sock_dir / "runner.sock", state_dir=tmp_path / "state",
                               audit_log=tmp_path / "audit.jsonl", disable_file=tmp_path / "remote.disabled")
            runner = Runner(cfg, projects_dir=tmp_path / "projects")
            runner.sessions = join_titles(items, {})
            task = asyncio.create_task(runner.run_forever())
            await asyncio.wait_for(done.wait(), 10)
            assert runner.subs == {}
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return got

    try:
        got = asyncio.run(scenario())
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)
    assert got["hello"]["type"] == "hello"
    assert got["hello"]["remote"] == {"disabled": False, "roots": [str(tmp_path / "roots")]}
    assert got["sessions"] == {"type": "sessions", "items": join_titles(items, {})}
    cat = got["catalog"]
    assert cat["type"] == "catalog" and cat["sessionId"] == SID
    assert {e["source"] for e in cat["items"]} == {"builtin"} and any(e["name"] == "compact" for e in cat["items"])
    b = got["backlog"]
    assert b["type"] == "transcript" and b["backlog"] is True and b["cursor"] == 3 and "reset" not in b
    assert [(e["seq"], e["role"], e["text"]) for e in b["events"][:-1]] == [(1, "user", "hi"), (2, "assistant", "hello")]
    assert b["events"][-1] == {"seq": 3, "sub": 1000, "kind": "tasks", "items": []}  # every subscribe: a snapshot
    live = got["live"]
    assert "backlog" not in live and live["cursor"] == 5 and live["events"][0]["text"] == "live"
    tasks = live["events"][-1]
    assert tasks["kind"] == "tasks" and tasks["seq"] == 5
    assert [(t["id"], t["status"], t["description"]) for t in tasks["items"]] == [("toolu_bg1", "running", "Write tests")]
    assert got["unknown"] == {"type": "unavailable", "sessionId": "99999999-aaaa-4bbb-8ccc-000000000009",
                              "reason": "unknown_session"}


def test_commands_answer_with_command_result(tmp_path, monkeypatch):
    """create_session and permission_decision through the real loop (cmux replaced by a fake)."""
    root = tmp_path / "roots"
    (root / "alpha").mkdir(parents=True)

    async def fake_list(_cmux, timeout=10.0):
        return []

    async def no_workspaces(_cmux, timeout=10.0):
        return {}

    calls = []

    async def fake_run(argv, **kw):
        calls.append(argv)
        return 0, "OK workspace:5\n", ""

    monkeypatch.setattr(client_mod, "resolve_cmux", lambda: "/bin/cmux")
    monkeypatch.setattr(client_mod, "list_sessions", fake_list)
    monkeypatch.setattr(client_mod, "list_workspaces", no_workspaces)
    sock_dir = Path(tempfile.mkdtemp(prefix="sr", dir="/tmp"))

    async def scenario():
        got: dict = {}
        done = asyncio.Event()

        async def until(ws, kind):
            while True:
                m = await recv(ws)
                if m["type"] == kind:
                    return m

        async def handler(ws):
            got["hello"] = await recv(ws)
            await ws.send(json.dumps({"type": "create_session", "reqId": "req-0001", "projectPath": str(root / "alpha"),
                                      "prompt": "안녕", "name": "첫 세션"}))
            got["created"] = await until(ws, "command_result")
            await ws.send(json.dumps({"type": "permission_decision", "reqId": "req-0002", "askId": "a" * 24, "allow": True}))
            got["decision"] = await until(ws, "command_result")
            await ws.send(json.dumps({"type": "run_anything", "reqId": "req-0003", "cmd": "id"}))
            await ws.send(json.dumps({"type": "list_projects", "reqId": "req-0004"}))
            got["listed"] = await until(ws, "command_result")
            done.set()

        async with serve(handler, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            cfg = RunnerConfig(f"ws://127.0.0.1:{port}/runner/connect", TOKEN, roots=(str(root),),
                               socket=sock_dir / "runner.sock", state_dir=tmp_path / "state",
                               audit_log=tmp_path / "audit.jsonl", disable_file=tmp_path / "remote.disabled")
            runner = Runner(cfg)
            runner.control.runner = fake_run
            task = asyncio.create_task(runner.run_forever())
            await asyncio.wait_for(done.wait(), 10)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return got

    try:
        got = asyncio.run(scenario())
    finally:
        shutil.rmtree(sock_dir, ignore_errors=True)
    c = got["created"]
    assert c["reqId"] == "req-0001" and c["ok"] is True and c["data"]["title"] == "첫 세션"
    assert calls[0][1] == "new-workspace"
    assert got["decision"] == {"type": "command_result", "reqId": "req-0002", "ok": False, "error": "ask_closed"}
    assert got["listed"] == {"type": "command_result", "reqId": "req-0004", "ok": True}
    assert '"create_session"' in (tmp_path / "audit.jsonl").read_text()
