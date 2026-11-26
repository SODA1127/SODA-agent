"""A line-based JSON-RPC test client for subprocess servers. Every read has a timeout."""
from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SODA_MCP = ROOT / "bin" / "soda-mcp"
SODA_ACP = ROOT / "bin" / "soda-acp"
READ_TIMEOUT_S = 5.0


def base_env(**extra: str) -> dict[str, str]:
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "TMPDIR") if k in os.environ}
    env.update(extra)
    return env


class LineClient:
    def __init__(self, argv: list[str], cwd: Path | str, env: dict[str, str]) -> None:
        self.proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                     start_new_session=True)
        self.lines: queue.Queue[bytes | None] = queue.Queue()
        self.stderr = bytearray()
        self._next_id = 100
        threading.Thread(target=self._pump, daemon=True).start()
        threading.Thread(target=self._pump_err, daemon=True).start()

    def _pump(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            self.lines.put(line)
        self.lines.put(None)

    def _pump_err(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.stderr += line

    def send(self, msg: dict) -> None:
        self.send_raw((json.dumps(msg) + "\n").encode())

    def send_raw(self, data: bytes) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def recv(self, timeout: float = READ_TIMEOUT_S) -> dict | None:
        """Next message, or None at EOF. Raises queue.Empty on timeout."""
        line = self.lines.get(timeout=timeout)
        if line is None:
            return None
        return json.loads(line)

    def request(self, method: str, params: Any = None, timeout: float = READ_TIMEOUT_S) -> dict:
        """Send a request; return its response. Other messages are kept in ``seen``."""
        self._next_id += 1
        rid = self._next_id
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        while True:
            got = self.recv(timeout)
            if got is None:
                raise EOFError(f"EOF before the answer to {method}; stderr:\n{self.stderr.decode(errors='replace')}")
            if got.get("id") == rid and "method" not in got:
                return got

    def close(self) -> int:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            return self.proc.wait(timeout=READ_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            return self.proc.wait(timeout=READ_TIMEOUT_S)


def python_argv(script: Path) -> list[str]:
    return [sys.executable, "-I", str(script)]
