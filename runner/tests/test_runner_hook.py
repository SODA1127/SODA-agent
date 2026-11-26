"""Permission hook path: soda-hook (subprocess) → unix socket → PermissionBroker → decision."""

import asyncio
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from sodarun.hookserver import HookServer, PermissionBroker, format_input, parse_hook_request, peer_uid
from sodarun.remote import AuditLog

HOOK = Path(__file__).resolve().parents[1] / "soda-hook"
SID = "30e0516d-0000-4000-8000-000000000001"
INPUT = {
    "session_id": SID, "transcript_path": "/x.jsonl", "cwd": "/Users/me/git/alpha", "permission_mode": "default",
    "hook_event_name": "PermissionRequest", "tool_name": "Bash",
    "tool_input": {"command": "rm -rf node_modules && echo token=supersecretvalue123", "description": "clean"},
}


@pytest.fixture
def short_dir():
    # macOS caps unix socket paths at 104 bytes; pytest's tmp_path is too long.
    d = Path(tempfile.mkdtemp(prefix="sh", dir="/tmp"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


class Hub:
    """Collects frames the broker sends and lets a test answer asks."""

    def __init__(self):
        self.frames = []
        self.connected = True
        self.on_ask = None

    async def send(self, text):
        frame = json.loads(text)
        self.frames.append(frame)
        if frame["type"] == "permission_ask" and self.on_ask:
            self.on_ask(frame)


def make(short_dir, *, timeout=5.0, disabled=False):
    hub = Hub()
    disable = short_dir / "remote.disabled"
    if disabled:
        disable.write_text("")
    broker = PermissionBroker(send=hub.send, connected=lambda: hub.connected, disable_file=disable,
                              audit=AuditLog(short_dir / "audit.jsonl"), title_of=lambda sid: "하네스", timeout=timeout)
    server = HookServer(short_dir / "cfg" / "runner.sock", broker)
    return hub, broker, server


async def run_hook(sock: Path, payload=INPUT):
    proc = await asyncio.create_subprocess_exec(
        sys.executable, str(HOOK), "--socket", str(sock),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await asyncio.wait_for(proc.communicate(json.dumps(payload).encode()), 30)
    assert proc.returncode == 0
    return json.loads(out)["hookSpecificOutput"]


def behavior(out):
    assert out["hookEventName"] == "PermissionRequest"
    return out["decision"]["behavior"]


def test_allow_from_the_console(short_dir):
    hub, broker, server = make(short_dir)
    hub.on_ask = lambda f: asyncio.get_running_loop().call_soon(broker.decide, f["askId"], True)

    async def main():
        assert await server.start()
        try:
            return await run_hook(server.path)
        finally:
            await server.close()

    out = asyncio.run(main())
    assert behavior(out) == "allow"
    ask, closed = hub.frames
    assert ask["type"] == "permission_ask" and ask["sessionId"] == SID and ask["tool"] == "Bash"
    assert ask["title"] == "하네스" and ask["cwd"] == "/Users/me/git/alpha"
    assert "token=supersecretvalue123" in ask["input"]  # the sheet shows the full command
    assert closed == {"type": "permission_closed", "askId": ask["askId"], "by": "console"}
    audit = (short_dir / "audit.jsonl").read_text()
    assert "allowed" in audit and "supersecretvalue123" not in audit  # the log is redacted


def test_socket_modes(short_dir):
    _hub, _broker, server = make(short_dir)

    async def main():
        assert await server.start()
        try:
            assert stat.S_IMODE(os.stat(server.path).st_mode) == 0o600
            assert stat.S_IMODE(os.stat(server.path.parent).st_mode) == 0o700
            # A second server on the same path refuses to steal it.
            _h2, _b2, other = make(short_dir)
            assert not await other.start()
        finally:
            await server.close()

    asyncio.run(main())


@pytest.mark.parametrize("case", ["deny", "timeout", "disabled", "offline", "hub_lost"])
def test_everything_else_denies(short_dir, case):
    hub, broker, server = make(short_dir, timeout=0.5 if case == "timeout" else 5, disabled=case == "disabled")
    hub.connected = case != "offline"
    if case == "deny":
        hub.on_ask = lambda f: asyncio.get_running_loop().call_soon(broker.decide, f["askId"], False)
    if case == "hub_lost":
        hub.on_ask = lambda f: asyncio.get_running_loop().call_later(0.1, broker.hub_lost)

    async def main():
        assert await server.start()
        try:
            return await run_hook(server.path)
        finally:
            await server.close()

    out = asyncio.run(main())
    assert behavior(out) == "deny" and out["decision"]["message"]
    closed = [f for f in hub.frames if f["type"] == "permission_closed"]
    expected = {"deny": "console", "timeout": "timeout", "hub_lost": "runner_offline"}.get(case)
    if expected:
        assert closed[0]["by"] == expected
    else:
        assert hub.frames == []  # refused before asking


def test_no_runner_denies(short_dir):
    out = asyncio.run(run_hook(short_dir / "missing.sock"))
    assert behavior(out) == "deny" and "SODA" in out["decision"]["message"]


def test_bad_stdin_denies(short_dir):
    async def main():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, str(HOOK), "--socket", str(short_dir / "x.sock"),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        out, _ = await proc.communicate(b"not json")
        return json.loads(out)["hookSpecificOutput"]

    assert behavior(asyncio.run(main())) == "deny"


def test_decide_after_close_is_refused(short_dir):
    _hub, broker, _server = make(short_dir)
    assert broker.decide("a" * 24, True) is False


def test_peer_uid_on_a_socketpair():
    a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        assert peer_uid(a) == os.getuid()
    finally:
        a.close()
        b.close()


def test_parse_and_format():
    assert parse_hook_request(b'{"sessionId":"s","tool":"Bash","cwd":"/x","input":{"command":"ls"}}\n')["tool"] == "Bash"
    for bad in (b"", b"[]", b'{"sessionId":"","tool":"x"}', b"nope", b"x" * (1024 * 1024 + 2)):
        assert parse_hook_request(bad) is None
    assert format_input({"command": "ls -la"}) == "ls -la"
    assert format_input({"file_path": "/a", "content": "b"}).startswith("{\n")
    assert format_input({"x": "y" * 70000}).endswith("characters cut)")
