"""Subprocess helpers shared by shell and rg: bounded output capture and
process-group kill."""
from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from typing import IO

REAP_GRACE_S = 2.0  # wait for the output pipe to close after SIGKILL


class Capture:
    """Drains a pipe in a thread. Keeps at most ``cap`` bytes, drops the rest.

    Memory stays bounded while the process runs, not only after it ends.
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

    def text(self) -> str:
        out = bytes(self.buf).decode("utf-8", errors="replace")
        if self.dropped:
            out += f"\n[output capture stopped at {self.cap} bytes; {self.dropped} more bytes dropped]"
        return out


CANCEL_POLL_S = 0.1


def wait_for_exit(proc: subprocess.Popen, captures: list[Capture], timeout_s: float,
                  cancel: threading.Event | None = None) -> bool:
    """Wait until the process exits and its output pipes close.

    Returns False if the deadline passes first or ``cancel`` is set.
    """
    deadline = time.monotonic() + timeout_s
    while True:
        if cancel is not None and cancel.is_set():
            return False
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        try:
            proc.wait(timeout=min(left, CANCEL_POLL_S) if cancel is not None else left)
            break
        except subprocess.TimeoutExpired:
            continue
    # A background child can keep a pipe open after the main process exits.
    for cap in captures:
        cap.thread.join(timeout=max(0.0, deadline - time.monotonic()))
    return not any(cap.thread.is_alive() for cap in captures)


def kill_group(proc: subprocess.Popen) -> None:
    """SIGKILL the process group started with ``start_new_session=True``.

    Limit: a grandchild that calls setsid() itself leaves this group and
    escapes the kill. That is inherent to process groups; later sandboxing
    (cgroups / container) must handle it.
    """
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass  # group already gone


def reap(proc: subprocess.Popen, captures: list[Capture]) -> None:
    try:
        proc.wait(timeout=REAP_GRACE_S)
    except subprocess.TimeoutExpired:
        pass
    for cap in captures:
        cap.thread.join(timeout=REAP_GRACE_S)
