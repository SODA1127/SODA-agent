"""End-to-end runner loop against a local WebSocket server (needs `websockets`; skipped without it)."""

import asyncio
import json

import pytest

pytest.importorskip("websockets")

from websockets.asyncio.server import serve  # noqa: E402
from websockets.datastructures import Headers  # noqa: E402
from websockets.http11 import Response  # noqa: E402

from sodarun import client as client_mod  # noqa: E402
from sodarun.client import Runner  # noqa: E402
from sodarun.config import RunnerConfig  # noqa: E402

SID = "11111111-aaaa-4bbb-8ccc-000000000001"
TOKEN = "k" * 40
TS = "2026-11-26T09:00:00.000Z"


def line(role, text):
    return json.dumps({"type": role, "timestamp": TS, "message": {"role": role, "content": text if role == "user" else [
        {"type": "text", "text": text}]}}) + "\n"


async def recv(ws):
    return json.loads(await asyncio.wait_for(ws.recv(), 5))


def test_hello_sessions_subscribe_tail_unsubscribe(tmp_path, monkeypatch):
    projects = tmp_path / "projects" / "-Users-me"
    projects.mkdir(parents=True)
    transcript = projects / f"{SID}.jsonl"
    transcript.write_text(line("user", "hi") + line("assistant", "hello") + '{"type":"system"}\n')

    items = [{"id": SID, "agent": "claude", "cwd": "/Users/me/x", "updated": TS, "pidExists": True}]

    async def fake_list(_cmux, timeout=10.0):
        return items

    monkeypatch.setattr(client_mod, "resolve_cmux", lambda: "cmux")
    monkeypatch.setattr(client_mod, "list_sessions", fake_list)
    monkeypatch.setattr(client_mod, "TAIL_POLL_SECONDS", 0.05)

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
            got["backlog"] = await recv(ws)
            with open(transcript, "a") as f:
                f.write(line("assistant", "live"))
            got["live"] = await recv(ws)
            await ws.send(json.dumps({"type": "subscribe", "sessionId": "99999999-aaaa-4bbb-8ccc-000000000009"}))
            got["unknown"] = await recv(ws)
            await ws.send(json.dumps({"type": "unsubscribe", "sessionId": SID}))
            await asyncio.sleep(0.2)
            done.set()

        async with serve(handler, "127.0.0.1", 0, process_request=check_auth) as server:
            port = server.sockets[0].getsockname()[1]
            runner = Runner(RunnerConfig(f"ws://127.0.0.1:{port}/runner/connect", TOKEN), projects_dir=tmp_path / "projects")
            runner.sessions = items
            task = asyncio.create_task(runner.run_forever())
            await asyncio.wait_for(done.wait(), 10)
            assert runner.subs == {}
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return got

    got = asyncio.run(scenario())
    assert got["hello"]["type"] == "hello"
    assert got["sessions"] == {"type": "sessions", "items": items}
    b = got["backlog"]
    assert b["type"] == "transcript" and b["backlog"] is True and b["cursor"] == 3 and "reset" not in b
    assert [(e["seq"], e["role"], e["text"]) for e in b["events"]] == [(1, "user", "hi"), (2, "assistant", "hello")]
    live = got["live"]
    assert "backlog" not in live and live["cursor"] == 4 and live["events"][0]["text"] == "live"
    assert got["unknown"] == {"type": "unavailable", "sessionId": "99999999-aaaa-4bbb-8ccc-000000000009",
                              "reason": "unknown_session"}
