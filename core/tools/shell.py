"""shell tool: run a bash command in the workspace with a timeout.

The command runs in its own session (process group). On timeout, interrupt
or error the whole group gets SIGKILL, so grandchildren do not survive.
"""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from typing import IO

from core.tools.base import Tool, ToolContext, ToolResult

ENV_WHITELIST = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
MIN_TIMEOUT_S = 1
MAX_COMMAND_BYTES = 1_000_000
MAX_CAPTURE_BYTES = 10 * 1024 * 1024
REAP_GRACE_S = 2.0  # wait for the output pipe to close after SIGKILL
FALLBACK_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _clamp_timeout(value: object) -> float:
    if value is None:
        return DEFAULT_TIMEOUT_S
    return max(MIN_TIMEOUT_S, min(float(value), MAX_TIMEOUT_S))


def _child_env() -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_WHITELIST if k in os.environ}
    env.setdefault("PATH", FALLBACK_PATH)
    return env


class _Capture:
    """Drains a pipe in a thread. Keeps at most ``cap`` bytes, drops the rest.

    The thread owns the pipe and closes it at EOF. The caller never closes it,
    so a fd number cannot be reused while the thread still reads it.
    """

    def __init__(self, pipe: IO[bytes], cap: int) -> None:
        self.cap = cap
        self.buf = bytearray()
        self.dropped = 0
        self._pipe = pipe
        self.thread = threading.Thread(target=self._drain, daemon=True)
        self.thread.start()

    def _drain(self) -> None:
        fd = self._pipe.fileno()
        try:
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    return
                if not chunk:
                    return
                self._keep(chunk)
        finally:
            self._pipe.close()

    def _keep(self, chunk: bytes) -> None:
        room = self.cap - len(self.buf)
        if room > 0:
            self.buf += chunk[:room]
        if len(chunk) > room:
            self.dropped += len(chunk) - max(room, 0)


def _wait(proc: subprocess.Popen, capture: _Capture, timeout_s: float) -> bool:
    """Wait until the process exits and its output pipe closes.

    Returns False if the deadline passes first.
    """
    deadline = time.monotonic() + timeout_s
    try:
        proc.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        return False
    # A background child can keep the pipe open after bash exits.
    capture.thread.join(timeout=max(0.0, deadline - time.monotonic()))
    return not capture.thread.is_alive()


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass  # group already gone


def _reap(proc: subprocess.Popen, capture: _Capture) -> None:
    try:
        proc.wait(timeout=REAP_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    capture.thread.join(timeout=REAP_GRACE_S)


class ShellTool(Tool):
    name = "shell"
    description = (
        "Run a bash command in the workspace directory. stdout and stderr are merged. "
        f"timeout_s defaults to {DEFAULT_TIMEOUT_S} (max {MAX_TIMEOUT_S}); on timeout the "
        "whole process group is killed. Environment is limited to a small whitelist. "
        "stdin is closed, so do not run interactive commands."
    )
    input_schema = {
        "type": "object",
        "properties": {
            "command": {"type": "string", "description": "Bash command to run."},
            "timeout_s": {"type": "number", "minimum": MIN_TIMEOUT_S, "maximum": MAX_TIMEOUT_S,
                          "description": "Timeout in seconds."},
        },
        "required": ["command"],
    }
    read_only = False

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return ToolResult(False, "shell: 'command' is required")
        if len(command.encode("utf-8")) > MAX_COMMAND_BYTES:
            return ToolResult(False, f"shell: command too long (> {MAX_COMMAND_BYTES} bytes)")
        timeout_s = _clamp_timeout(args.get("timeout_s"))

        proc = subprocess.Popen(
            ["/bin/bash", "-c", command],
            cwd=ctx.cwd,
            env=_child_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        capture = _Capture(proc.stdout, MAX_CAPTURE_BYTES)
        try:
            finished = _wait(proc, capture, timeout_s)
            if not finished:
                _kill_group(proc)
                _reap(proc, capture)
        except BaseException:  # KeyboardInterrupt, cancellation, any error
            _kill_group(proc)
            _reap(proc, capture)
            raise

        output = bytes(capture.buf).decode("utf-8", errors="replace")
        if capture.dropped:
            output += (
                f"\n[output capture stopped at {capture.cap} bytes; "
                f"{capture.dropped} more bytes dropped]"
            )
        if not finished:
            shown = int(timeout_s) if timeout_s == int(timeout_s) else timeout_s
            return ToolResult(False, f"timed out after {shown}s\n{output}")
        code = proc.returncode
        return ToolResult(code == 0, f"exit_code: {code}\n{output}")
