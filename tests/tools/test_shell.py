from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest

from core.tools import shell as shell_mod
from core.tools.base import ToolContext
from core.tools.shell import (
    DEFAULT_TIMEOUT_S,
    ENV_WHITELIST,
    MAX_CAPTURE_BYTES,
    MAX_COMMAND_BYTES,
    MAX_TIMEOUT_S,
    ShellTool,
)


@pytest.fixture
def ctx(tmp_path: Path) -> ToolContext:
    ws = tmp_path / "ws"
    ws.mkdir()
    return ToolContext(cwd=ws.resolve(), max_result_bytes=1 << 20)


def _alive(token: str) -> bool:
    return subprocess.run(["pgrep", "-f", token], capture_output=True).returncode == 0


def test_limits():
    assert DEFAULT_TIMEOUT_S == 120
    assert MAX_TIMEOUT_S == 600
    assert MAX_COMMAND_BYTES == 1_000_000
    assert MAX_CAPTURE_BYTES == 10 * 1024 * 1024
    assert ENV_WHITELIST == ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")
    t = ShellTool()
    assert t.name == "shell" and t.read_only is False
    assert t.input_schema["required"] == ["command"]


def test_echo_success(ctx: ToolContext):
    r = ShellTool().run({"command": "echo hello"}, ctx)
    assert r.ok
    assert r.text == "exit_code: 0\nhello\n"


def test_stderr_merged(ctx: ToolContext):
    r = ShellTool().run({"command": "echo out; echo err 1>&2"}, ctx)
    assert "out" in r.text and "err" in r.text


def test_nonzero_exit(ctx: ToolContext):
    r = ShellTool().run({"command": "echo boom; exit 3"}, ctx)
    assert not r.ok
    assert r.text.startswith("exit_code: 3\n")
    assert "boom" in r.text


def test_timeout_kills_grandchildren(ctx: ToolContext):
    tok_a, tok_b = "37.1231", "37.1232"
    start = time.monotonic()
    r = ShellTool().run({"command": f"echo partial; sleep {tok_a} & sleep {tok_b}; echo never", "timeout_s": 1}, ctx)
    elapsed = time.monotonic() - start
    assert not r.ok
    assert "timed out after 1s" in r.text
    assert "partial" in r.text
    assert "never" not in r.text
    assert elapsed < 3
    time.sleep(0.1)
    assert not _alive(f"sleep {tok_a}")
    assert not _alive(f"sleep {tok_b}")


def test_background_holding_pipe_is_killed(ctx: ToolContext):
    tok = "37.1233"
    start = time.monotonic()
    r = ShellTool().run({"command": f"echo started; sleep {tok} &", "timeout_s": 1}, ctx)
    assert time.monotonic() - start < 3
    assert "started" in r.text
    time.sleep(0.1)
    assert not _alive(f"sleep {tok}")


def test_detached_background_with_closed_output_returns_fast(ctx: ToolContext):
    tok = "37.1234"
    try:
        start = time.monotonic()
        r = ShellTool().run({"command": f"sleep {tok} >/dev/null 2>&1 & echo done", "timeout_s": 5}, ctx)
        assert time.monotonic() - start < 2
        assert r.ok
        assert "done" in r.text
    finally:
        subprocess.run(["pkill", "-f", f"sleep {tok}"])


def test_env_is_whitelisted(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-secret-value")
    monkeypatch.setenv("LANG", "en_US.UTF-8")
    r = ShellTool().run({"command": "env"}, ctx)
    assert r.ok
    assert "ANTHROPIC_API_KEY" not in r.text
    assert "sk-secret-value" not in r.text
    assert "LANG=en_US.UTF-8" in r.text
    assert "PATH=" in r.text


def test_cwd_is_workspace(ctx: ToolContext):
    r = ShellTool().run({"command": "pwd -P"}, ctx)
    assert r.ok
    assert r.text.splitlines()[1] == str(ctx.cwd)


def test_stdin_is_closed(ctx: ToolContext):
    start = time.monotonic()
    r = ShellTool().run({"command": "cat", "timeout_s": 5}, ctx)
    assert r.ok
    assert time.monotonic() - start < 2


def test_command_too_long(ctx: ToolContext):
    r = ShellTool().run({"command": "x" * (MAX_COMMAND_BYTES + 1)}, ctx)
    assert not r.ok
    assert "too long" in r.text


def test_empty_command(ctx: ToolContext):
    assert not ShellTool().run({"command": ""}, ctx).ok


def test_timeout_clamped(ctx: ToolContext):
    assert shell_mod._clamp_timeout(10_000) == MAX_TIMEOUT_S
    assert shell_mod._clamp_timeout(None) == DEFAULT_TIMEOUT_S
    assert shell_mod._clamp_timeout(0) == 1


def test_capture_cap(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(shell_mod, "MAX_CAPTURE_BYTES", 1000)
    r = ShellTool().run({"command": "head -c 5000 /dev/zero | tr '\\0' a; echo; echo tail"}, ctx)
    assert r.ok
    assert "output capture stopped at 1000 bytes" in r.text
    assert r.text.count("a") <= 1100


def test_keyboard_interrupt_kills_group(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    tok = "37.1235"
    real_wait = shell_mod._wait

    def interrupted(*a, **kw):
        time.sleep(0.2)
        raise KeyboardInterrupt

    monkeypatch.setattr(shell_mod, "_wait", interrupted)
    with pytest.raises(KeyboardInterrupt):
        ShellTool().run({"command": f"sleep {tok}"}, ctx)
    time.sleep(0.1)
    assert not _alive(f"sleep {tok}")
    assert real_wait is not None


def test_cancel_kills_running_command(ctx):
    import threading
    cancel = threading.Event()
    ctx.cancel = cancel
    threading.Timer(0.3, cancel.set).start()
    t0 = time.monotonic()
    r = ShellTool().run({"command": "sleep 30; echo never"}, ctx)
    assert time.monotonic() - t0 < 5
    assert not r.ok and r.text.startswith("cancelled") and "never" not in r.text


def test_cancel_already_set_does_not_start(ctx, tmp_path):
    import threading
    cancel = threading.Event()
    cancel.set()
    ctx.cancel = cancel
    r = ShellTool().run({"command": "touch started"}, ctx)
    assert not r.ok and r.text.startswith("cancelled")
    assert not (ctx.cwd / "started").exists()


def test_instance_max_timeout(ctx: ToolContext):
    """Human-written callers (workflow shell steps) may raise the cap."""
    assert shell_mod._clamp_timeout(10_000, 3600) == 3600
    assert shell_mod._clamp_timeout(2_000, 3600) == 2_000
    long = ShellTool(max_timeout_s=3600)
    assert long.max_timeout_s == 3600 and ShellTool().max_timeout_s == MAX_TIMEOUT_S
    seen = {}
    real = shell_mod._wait

    def spy(proc, capture, timeout_s, cancel=None):
        seen["t"] = timeout_s
        return real(proc, capture, timeout_s, cancel)

    shell_mod._wait = spy
    try:
        long.run({"command": "true", "timeout_s": 2000}, ctx)
        assert seen["t"] == 2000
        ShellTool().run({"command": "true", "timeout_s": 2000}, ctx)
        assert seen["t"] == MAX_TIMEOUT_S
    finally:
        shell_mod._wait = real


def test_ctx_env_added_after_whitelist(ctx: ToolContext, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SODA_LEAK", "no")
    ctx.env = {"SODA_EXTRA": "yes"}
    r = ShellTool().run({"command": "echo extra=$SODA_EXTRA leak=$SODA_LEAK"}, ctx)
    assert "extra=yes leak=" in r.text and "leak=no" not in r.text
