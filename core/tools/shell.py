"""shell tool: run a bash command in the workspace with a timeout.

The command runs in its own session (process group). On timeout, interrupt
or error the whole group gets SIGKILL, so grandchildren do not survive.
Limit: a grandchild that calls setsid() starts its own session and escapes
killpg. That is inherent to process groups.

With ``ctx.sandbox`` the command runs under ``sandbox-exec`` (see
core/tools/sandbox.py): no network, writes only in the workspace and
``ctx.tmp_dir`` (the sprint's own temp dir, also set as TMPDIR/TMP/TEMP).
"""
from __future__ import annotations

import os
import subprocess

from core.tools.base import Tool, ToolContext, ToolResult
from core.tools.process import Capture, kill_group, reap, wait_for_exit
from core.tools.sandbox import SandboxRootChanged, SandboxRoots, wrap_argv

ENV_WHITELIST = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")
DEFAULT_TIMEOUT_S = 120
MAX_TIMEOUT_S = 600
MIN_TIMEOUT_S = 1
MAX_COMMAND_BYTES = 1_000_000
MAX_CAPTURE_BYTES = 10 * 1024 * 1024
FALLBACK_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def _clamp_timeout(value: object, max_s: float = MAX_TIMEOUT_S) -> float:
    if value is None:
        return min(DEFAULT_TIMEOUT_S, max_s)
    return max(MIN_TIMEOUT_S, min(float(value), max_s))


def _child_env(tmp_dir: object = None, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in ENV_WHITELIST if k in os.environ}
    env.setdefault("PATH", FALLBACK_PATH)
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    if tmp_dir is not None:
        for k in ("TMPDIR", "TMP", "TEMP"):
            env[k] = str(tmp_dir)
    return env


def _wait(proc: subprocess.Popen, capture: Capture, timeout_s: float, cancel=None) -> bool:
    return wait_for_exit(proc, [capture], timeout_s, cancel)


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

    def __init__(self, max_timeout_s: float = MAX_TIMEOUT_S) -> None:
        # The agent's tool keeps the 600 s cap. Only human-written callers
        # (workflow shell steps) pass a larger one.
        self.max_timeout_s = max_timeout_s

    def _run(self, args: dict, ctx: ToolContext) -> ToolResult:
        command = args.get("command")
        if not isinstance(command, str) or not command.strip():
            return ToolResult(False, "shell: 'command' is required")
        if len(command.encode("utf-8")) > MAX_COMMAND_BYTES:
            return ToolResult(False, f"shell: command too long (> {MAX_COMMAND_BYTES} bytes)")
        timeout_s = _clamp_timeout(args.get("timeout_s"), self.max_timeout_s)
        if ctx.cancel is not None and ctx.cancel.is_set():
            return ToolResult(False, "cancelled: the command was not started")

        argv = ["/bin/bash", "-c", command]
        if ctx.sandbox:
            if ctx.sandbox_roots is None:
                extra = (ctx.tmp_dir, *ctx.sandbox_extra_writes) if ctx.tmp_dir else ctx.sandbox_extra_writes
                ctx.sandbox_roots = SandboxRoots.resolve(ctx.cwd, extra)
            try:
                ctx.sandbox_roots.check()
            except SandboxRootChanged as e:
                return ToolResult(False, f"sandbox: {e}; the command was not run")
            argv = wrap_argv(argv, ctx.sandbox_roots)
        proc = subprocess.Popen(
            argv,
            cwd=ctx.cwd,
            env=_child_env(ctx.tmp_dir, ctx.env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        capture = Capture(proc.stdout, MAX_CAPTURE_BYTES)
        try:
            finished = _wait(proc, capture, timeout_s, ctx.cancel)
            if not finished:
                kill_group(proc)
                reap(proc, [capture])
        except BaseException:  # KeyboardInterrupt, cancellation, any error
            kill_group(proc)
            reap(proc, [capture])
            raise

        output = capture.text()
        if not finished and ctx.cancel is not None and ctx.cancel.is_set():
            return ToolResult(False, f"cancelled: the process group was killed\n{output}")
        if not finished:
            shown = int(timeout_s) if timeout_s == int(timeout_s) else timeout_s
            return ToolResult(False, f"timed out after {shown}s\n{output}")
        code = proc.returncode
        return ToolResult(code == 0, f"exit_code: {code}\n{output}")
